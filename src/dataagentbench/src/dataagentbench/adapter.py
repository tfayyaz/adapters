"""Generate Harbor tasks for DataAgentBench (DAB) on its original databases.

Each task gets the dataset's databases as DAB ships them: PostgreSQL and MongoDB as Compose
services next to the task container (one locally built, read-only image per database: see
images.py), and SQLite and DuckDB files mounted read-only under /data/<dataset>.

instruction.md is DAB's user prompt (QUERY, DATABASE DESCRIPTION, HINTS) in DAB's order and
words, with two additions: DATABASE ACCESS at the top (how to reach each logical database,
generated from db_config.yaml, since Harbor agents have no query_db tool) and OUTPUT at the
end (write /app/answer.txt, in place of DAB's return_answer). The separate verifier runs the
query's upstream validate.py on that answer.

Settings (--setting) are the paper's three prompt settings:
- desc-hints (default): DATABASE DESCRIPTION and HINTS.
- desc-only: DATABASE DESCRIPTION only ("w/o hints").
- question-only: neither ("w/o desc+hints"); DATABASE ACCESS is kept, as it is the only way
  the agent can find the databases.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
from pathlib import Path

import yaml

from .upstream import ENGINE_NAMES, UPSTREAM_COMMIT, all_queries, db_clients, fetch_dataset, task_id, vendor_scaffold

TEMPLATE = Path(__file__).parent / "task-template"
DATA_ROOT = "/opt/dab-data"  # where images.py keeps the downloaded data on the worker
SETTINGS = ("desc-hints", "desc-only", "question-only")
READER = "dab_reader"  # the read-only user baked into the PostgreSQL and MongoDB images
HEALTH = {
    "postgres": ["CMD-SHELL", "pg_isready -q -h 127.0.0.1"],
    "mongo": ["CMD-SHELL", "mongosh --quiet --eval \"db.adminCommand('ping').ok\" | grep -q 1"],
}


def service_name(db_name: str) -> str:
    """The Compose service (and host name) for one of a dataset's server databases."""
    return re.sub(r"[^a-z0-9]+", "-", db_name.lower()).strip("-")


def image_tag(dataset: str, db_name: str) -> str:
    """The locally built image holding one restored database; never pushed."""
    return f"dataagentbench/{service_name(dataset)}-{service_name(db_name)}:{UPSTREAM_COMMIT[:12]}"


def files_volume(dataset: str) -> str:
    """The named volume holding the dataset's SQLite and DuckDB files (filled by images.py),
    mounted read-only at /data/<dataset>."""
    return f"dataagentbench-{service_name(dataset)}-files-{UPSTREAM_COMMIT[:12]}"


def connections(dataset: str, root: Path) -> tuple[str, dict]:
    """The DATABASE ACCESS lines, and the Compose services and mounts they need."""
    lines, services, depends, has_files = [], {}, {}, False
    for db, cfg in db_clients(root).items():
        kind = cfg["db_type"]
        if kind == "postgres":
            host, name = service_name(db), cfg["db_name"]
            lines.append(
                f"- {db} (PostgreSQL): database `{name}` on host `{host}`, user `{READER}`, no password (read-only). "
                f"Terminal: `psql -h {host} -U {READER} -d {name}`. "
                f"Python: `psycopg2.connect(host=\"{host}\", user=\"{READER}\", dbname=\"{name}\")`."
            )
        elif kind == "mongo":
            host, name = service_name(db), cfg["db_name"]
            uri = f"mongodb://{READER}:{READER}@{host}:27017/{name}?authSource=admin"
            lines.append(
                f"- {db} (MongoDB): database `{name}` at `{uri}` (read-only). "
                f"Terminal: `mongosh \"{uri}\"`. Python: `pymongo.MongoClient(\"{uri}\")[\"{name}\"]`."
            )
        elif kind in ("sqlite", "duckdb"):
            path = f"/data/{dataset}/{cfg['db_path']}"
            if kind == "sqlite":
                tool, module = f"sqlite3 -readonly {path}", f"sqlite3.connect(\"file:{path}?mode=ro\", uri=True)"
            else:
                tool, module = f"duckdb -readonly {path}", f"duckdb.connect(\"{path}\", read_only=True)"
            lines.append(f"- {db} ({ENGINE_NAMES[kind]}): file `{path}` (read-only). Terminal: `{tool}`. Python: `{module}`.")
            has_files = True
            continue
        else:
            raise SystemExit(f"{dataset}: unsupported db_type {kind}")
        services[host] = {
            "image": image_tag(dataset, db),
            "pull_policy": "never",
            "healthcheck": {"test": HEALTH[kind], "interval": "3s", "timeout": "3s", "retries": 60, "start_period": "10s"},
        }
        depends[host] = {"condition": "service_healthy"}
    main: dict = {}
    compose: dict = {"services": {"main": main, **services}}
    if has_files:
        main["volumes"] = [f"{files_volume(dataset)}:/data/{dataset}:ro"]
        compose["volumes"] = {files_volume(dataset): {"external": True}}
    if depends:
        main["depends_on"] = depends
    return "\n".join(lines), compose


def oracle_answer(ground_truth: str) -> str:
    """ground_truth.csv as the oracle's answer, one row per line with fields joined by ", ".
    The verbatim CSV fails one of DAB's own validators: civic_unstructured query 6's
    ground_truth is `2023,88615000`, which its validator's number regex (\\b[\\d,]+) reads as a
    single number, 202388615000. With ", " every validator at the pinned commit passes."""
    rows = list(csv.reader(io.StringIO(ground_truth.strip())))
    return "\n".join(", ".join(row) for row in rows) + "\n"


def parity_subset(queries: list[tuple[str, int]], size: int = 30) -> list[tuple[str, int]]:
    """The parity split: query 1 of every dataset (17), then query 2 of the datasets with the
    most queries (ties by name) up to ``size``. Covers every dataset and all four engines."""
    counts: dict[str, int] = {}
    for dataset, _ in queries:
        counts[dataset] = counts.get(dataset, 0) + 1
    picked = [(d, 1) for d in counts]
    for dataset in sorted(counts, key=lambda d: (-counts[d], d.lower())):
        if len(picked) >= size:
            break
        if counts[dataset] >= 2:
            picked.append((dataset, 2))
    return sorted(picked, key=lambda q: (q[0].lower(), q[1]))


def description_section(root: Path, setting: str) -> str:
    """DAB's DATABASE DESCRIPTION and HINTS for the setting, verbatim, ending in a blank line."""
    if setting == "question-only":
        return ""
    text = "DATABASE DESCRIPTION:\n" + (root / "db_description.txt").read_text().strip() + "\n\n"
    hints = root / "db_description_withhint.txt"
    if setting == "desc-hints" and hints.exists():
        text += hints.read_text().strip() + "\n\n"
    return text


class DataAgentBenchAdapter:
    def __init__(
        self,
        output_dir: Path,
        limit: int | None = None,
        overwrite: bool = False,
        task_ids: list[str] | None = None,
        setting: str = "desc-hints",
        cache_dir: Path | None = None,
        split: str = "full",
    ):
        if setting not in SETTINGS:
            raise SystemExit(f"--setting must be one of {', '.join(SETTINGS)}")
        self.split = split
        self.output_dir = Path(output_dir)
        self.limit = limit
        self.overwrite = overwrite
        self.task_ids = task_ids
        self.setting = setting
        self.cache_dir = cache_dir or Path(".cache/dataagentbench")

    def selected(self) -> list[tuple[str, int]]:
        """(dataset, query number) for each --task-ids entry (<dataset>-<N>), or every query."""
        if self.task_ids:
            queries = []
            for tid in self.task_ids:
                dataset, _, number = tid.replace("/query", "-").rpartition("-")
                queries.append((dataset, int(number)))
        else:
            queries = all_queries(self.cache_dir)
            if self.split == "parity":
                queries = parity_subset(queries)
        return queries[: self.limit] if self.limit else queries

    def task_name(self, dataset: str, number: int) -> str:
        """The task directory and [task].name suffix; settings other than the default are suffixed."""
        base = task_id(dataset, number)
        return base if self.setting == "desc-hints" else f"{base}-{self.setting}"

    def run(self) -> None:
        for dataset, number in self.selected():
            root = fetch_dataset(dataset, self.cache_dir, with_data=False)  # the query files only
            task_dir = self.output_dir / self.task_name(dataset, number)
            if task_dir.exists():
                if not self.overwrite:
                    print(f"skip {task_dir} (exists; use --overwrite)")
                    continue
                shutil.rmtree(task_dir)
            self.make_task(root, dataset, number, task_dir)
            print(task_dir)

    def make_task(self, root: Path, dataset: str, number: int, task_dir: Path) -> None:
        query_dir = root / f"query{number}"
        question = json.loads((query_dir / "query.json").read_text())
        if isinstance(question, dict):
            question = question.get("query", "")
        shutil.copytree(TEMPLATE, task_dir, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("validate.py", "ground_truth.csv"):
            shutil.copy(query_dir / name, task_dir / "tests" / name)
        vendor_scaffold(task_dir / "tests", self.cache_dir)
        (task_dir / "solution" / "answer.txt").write_text(oracle_answer((query_dir / "ground_truth.csv").read_text()))
        lines, compose = connections(dataset, root)
        (task_dir / "environment" / "docker-compose.yaml").write_text(
            "# Merged on top of Harbor's compose config: Harbor configures `main`. The database images are\n"
            "# built on the worker by `dataagentbench-images` and never pulled.\n"
            + yaml.safe_dump(compose, sort_keys=False)
        )
        clients = db_clients(root)
        values = {
            "TASK_NAME": self.task_name(dataset, number),
            "DATASET": dataset,
            "QUERY": str(number),
            "SETTING": self.setting,
            "ENGINES": ", ".join(sorted({ENGINE_NAMES[c["db_type"]] for c in clients.values()})),
            "IMAGES": ", ".join(image_tag(dataset, db) for db, c in clients.items() if c["db_type"] in ("postgres", "mongo")),
            "UPSTREAM_COMMIT": UPSTREAM_COMMIT,
            "CONNECTIONS": lines,
            "DESCRIPTION": description_section(root, self.setting),
            "QUESTION": question.strip(),  # last, so its text is never re-substituted
        }
        for name in ("instruction.md", "task.toml"):
            path = task_dir / name
            text = path.read_text()
            for key, value in values.items():
                text = text.replace("{{" + key + "}}", value)
            path.write_text(text)
        for script in ("tests/test.sh", "solution/solve.sh"):
            (task_dir / script).chmod(0o755)
