"""Run DAB's ReAct agent (common_scaffold.DataAgent, unchanged) on one Harbor task.

Runs inside the task container with DAB's code at the pinned commit on sys.path. Does what
DAB's run_agent.py does, from the task's instruction.md instead of DAB's query directory:

- DAB's user prompt is QUERY + DATABASE DESCRIPTION (+ hints). instruction.md holds exactly
  that text between the adapter's two additions, DATABASE ACCESS (top) and OUTPUT (end), so
  the agent gets DAB's prompt, not instruction.md.
- db_config.yaml is rebuilt from the DATABASE ACCESS lines. DAB uses one PostgreSQL server
  and one MongoDB server for every database; here each database is its own Compose service,
  so the host (and the read-only dab_reader login) is set per database. The databases are
  restored in their images, so DAB's load and drop steps are skipped.
- The final answer (return_answer, or the last message without a tool call) is written to
  /app/answer.txt for the verifier, which runs the query's validate.py on it.

    python runner.py --model <deployment> --instruction <file> --logs-dir <dir>
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

import parity_patches

READER = "dab_reader"
ACCESS = {
    "postgres": re.compile(r"^- (\S+) \(PostgreSQL\): database `([^`]+)` on host `([^`]+)`"),
    "mongo": re.compile(r"^- (\S+) \(MongoDB\): database `([^`]+)` at `([^`]+)`"),
    "file": re.compile(r"^- (\S+) \((SQLite|DuckDB)\): file `([^`]+)`"),
}


def split_instruction(text: str) -> tuple[str, str, str]:
    """(DATABASE ACCESS lines, query, DAB's db_description) from the adapter's instruction.md."""
    access, rest = text.split("\nQUERY:\n", 1)
    query, sep, rest = rest.partition("\n\nDATABASE DESCRIPTION:\n")
    if not sep:
        raise SystemExit("instruction.md has no DATABASE DESCRIPTION (the question-only setting isn't DAB's)")
    description = rest[: rest.rindex("\n\nOUTPUT:\n")]
    return access, query.strip(), description.strip()


NOT_LOADED_SQL, NOT_LOADED_DUMP = "not_loaded.sql", "not_loaded_dump"


def db_config(access: str) -> tuple[dict, dict, dict]:
    """DAB's db_clients, plus {db_name: PostgreSQL host} and {db_name: MongoDB URI}.
    QueryDBTool reads sql_file / dump_folder before calling load_db (skipped here), so they
    point at empty placeholders next to db_config.yaml."""
    clients, pg_hosts, mongo_uris = {}, {}, {}
    for line in access.splitlines():
        if m := ACCESS["postgres"].match(line):
            clients[m[1]] = {"db_type": "postgres", "db_name": m[2], "sql_file": NOT_LOADED_SQL}
            pg_hosts[m[2]] = m[3]
        elif m := ACCESS["mongo"].match(line):
            clients[m[1]] = {"db_type": "mongo", "db_name": m[2], "dump_folder": NOT_LOADED_DUMP}
            mongo_uris[m[2]] = m[3]
        elif m := ACCESS["file"].match(line):
            clients[m[1]] = {"db_type": m[2].lower(), "db_path": m[3]}
    if not clients:
        raise SystemExit("no databases found under DATABASE ACCESS")
    return clients, pg_hosts, mongo_uris


def connect_per_database(pg_hosts: dict, mongo_uris: dict) -> None:
    """Point DAB's db_utils at each database's own service; skip loading and dropping."""
    from common_scaffold.tools.db_utils import db_config as cfg
    from common_scaffold.tools.db_utils import mongo_utils, postgres_utils

    def with_postgres(fn):
        def run(db_name, *args, **kwargs):
            cfg.PG_HOST, cfg.PG_PORT, cfg.PG_USER, cfg.PG_PASSWORD = pg_hosts[db_name], 5432, READER, ""
            return fn(db_name, *args, **kwargs)
        return staticmethod(run)

    def with_mongo(fn):
        def run(db_name, *args, **kwargs):
            cfg.MONGO_URI = mongo_uris[db_name]
            return fn(db_name, *args, **kwargs)
        return staticmethod(run)

    for tool in (postgres_utils.PostgresQueryDBTool, postgres_utils.PostgresListDBTool):
        tool.exec = with_postgres(tool.exec)
    for tool in (mongo_utils.MongoQueryDBTool, mongo_utils.MongoListDBTool):
        tool.exec = with_mongo(tool.exec)
    for module in (postgres_utils, mongo_utils):
        module.load_db = lambda *a, **k: None
        module.clean_up = lambda *a, **k: None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, help="deployment name, as DAB's --llm")
    parser.add_argument("--instruction", type=Path, required=True)
    parser.add_argument("--logs-dir", type=Path, required=True)
    parser.add_argument("--answer", type=Path, default=Path("/app/answer.txt"))
    parser.add_argument("--iterations", type=int, default=100)  # run_agent.py's default
    parser.add_argument("--dab-root", type=Path, default=Path("/opt/dab-react/dab"))
    args = parser.parse_args()

    # run_agent.py imports logging_config (colorlog at WARNING); the same level, plain format.
    logging.basicConfig(format="[%(levelname)s] %(asctime)s - %(name)s - %(message)s", level=logging.WARNING)
    sys.path.insert(0, str(args.dab_root))
    parity_patches.apply()
    from common_scaffold.DataAgent import DataAgent

    access, query, description = split_instruction(args.instruction.read_text())
    clients, pg_hosts, mongo_uris = db_config(access)
    connect_per_database(pg_hosts, mongo_uris)

    import yaml

    query_dir = args.logs_dir / "query"
    query_dir.mkdir(parents=True, exist_ok=True)
    (query_dir / "query.json").write_text(json.dumps(query))
    config_path = args.logs_dir / "db_config.yaml"
    config_path.write_text(yaml.safe_dump({"db_clients": clients}, sort_keys=False))
    (args.logs_dir / NOT_LOADED_SQL).touch()
    (args.logs_dir / NOT_LOADED_DUMP).mkdir(exist_ok=True)

    # As run_agent.py, with its arguments: exec_python_timeout=600 and --iterations.
    agent = DataAgent(
        query_dir=query_dir,
        db_description=description,
        db_config_path=str(config_path),
        deployment_name=args.model,
        exec_python_timeout=600,
        max_iterations=args.iterations,
        root_name="run",
    )
    result = None
    try:
        result = agent.run()
    except Exception as exc:
        print(f"Error during agent run: {exc}")
        for tool in agent.tools.values():
            tool.clean_up()
    print(f"terminate_reason: {agent.terminate_reason}; llm_calls: {agent.llm_call_count}")
    args.answer.write_text(result if isinstance(result, str) else "")


if __name__ == "__main__":
    main()
