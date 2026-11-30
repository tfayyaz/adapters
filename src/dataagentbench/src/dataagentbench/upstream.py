"""DataAgentBench (DAB) at the pinned commit: query files, data files and task IDs.

Query files (query.json, validate.py, ground_truth.csv, db_config.yaml, the descriptions) come
from the GitHub repo. Data files (query_dataset/) come from DAB's Hugging Face mirror, with
GitHub (Git LFS) as fallback, and are checked against DAB's own dataset_manifest.tsv, the
checksums its download.sh verifies.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path

import yaml

UPSTREAM_REPO = "ucbepic/DataAgentBench"
UPSTREAM_COMMIT = "ac11ab6854dec9e1add75720850b0c891e2ff6b5"
# DAB's Hugging Face mirror of query_dataset/ files. It lacks some files (the yelp and cve
# MongoDB dumps, cve's DuckDB file), which come from the GitHub repo (Git LFS for large ones).
MIRROR_REPO = "ruiyingm/DataAgentBench-data"
MIRROR_REVISION = "c078ee2e4d3f82c03d439b19cc027debbe97ed0b"
DATA_MIRROR = f"https://huggingface.co/datasets/{MIRROR_REPO}/resolve/{MIRROR_REVISION}"
ENGINE_NAMES = {"postgres": "PostgreSQL", "sqlite": "SQLite", "duckdb": "DuckDB", "mongo": "MongoDB"}

RAW = f"https://raw.githubusercontent.com/{UPSTREAM_REPO}/{UPSTREAM_COMMIT}"
LFS = f"https://media.githubusercontent.com/media/{UPSTREAM_REPO}/{UPSTREAM_COMMIT}"


_TREE: list[str] | None = None


def repo_files(cache: Path | None = None) -> list[str]:
    """Every file path in DAB at the pinned commit. One GitHub API call (unauthenticated calls
    are limited to 60 an hour), kept in memory and, with ``cache``, on disk: the commit is pinned,
    so the list never changes."""
    global _TREE
    if _TREE is None:
        saved = cache / UPSTREAM_COMMIT[:12] / "tree.json" if cache else None
        if saved and saved.exists():
            _TREE = json.loads(saved.read_text())
        else:
            request = urllib.request.Request(
                f"https://api.github.com/repos/{UPSTREAM_REPO}/git/trees/{UPSTREAM_COMMIT}?recursive=1")
            if token := os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"):
                request.add_header("Authorization", f"Bearer {token}")
            with urllib.request.urlopen(request, timeout=60) as response:
                tree = json.load(response)
            if tree.get("truncated"):
                raise RuntimeError("GitHub returned a truncated tree for the DAB repo")
            _TREE = [e["path"] for e in tree["tree"] if e["type"] == "blob"]
            if saved:
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_text(json.dumps(_TREE))
    return _TREE


def task_id(dataset: str, number: int) -> str:
    """Registry-safe, stable task ID: <dataset>-<query number>, lower case with hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", f"{dataset}-{number}".lower()).strip("-")


def all_queries(cache: Path | None = None) -> list[tuple[str, int]]:
    """Every (dataset, query number) at the pinned commit, sorted."""
    found = set()
    for path in repo_files(cache):
        if m := re.fullmatch(r"query_([^/]+)/query(\d+)/query\.json", path):
            found.add((m.group(1), int(m.group(2))))
    return sorted(found, key=lambda q: (q[0].lower(), q[1]))


_MANIFEST: dict[str, tuple[str, int]] | None = None


def manifest() -> dict[str, tuple[str, int]]:
    """DAB's dataset_manifest.tsv: {query_<dataset>/query_dataset/...: (sha256, size)}."""
    global _MANIFEST
    if _MANIFEST is None:
        with urllib.request.urlopen(f"{RAW}/dataset_manifest.tsv", timeout=60) as response:
            rows = [line.split("\t") for line in response.read().decode().splitlines() if line.strip()]
        _MANIFEST = {r[0]: (r[1], int(r[2])) for r in rows if len(r) >= 3}
    return _MANIFEST


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _verified(dest: Path, expected: tuple[str, int]) -> bool:
    """Whether dest matches DAB's checksum; the result is kept next to it (<file>.sha256)."""
    marker = dest.with_name(dest.name + ".sha256")
    if marker.exists() and marker.read_text().strip() == expected[0] and dest.stat().st_size == expected[1]:
        return True
    ok = dest.stat().st_size == expected[1] and _sha256(dest) == expected[0]
    if ok:
        marker.write_text(expected[0] + "\n")
    return ok


def download(urls: list[str], dest: Path, expected: tuple[str, int] | None = None) -> Path:
    """The first URL that answers (and, with ``expected``, matches DAB's SHA-256 and size),
    streamed to disk; files already downloaded are kept if they match."""
    if dest.exists() and dest.stat().st_size > 0:
        if expected is None or _verified(dest, expected):
            return dest
        print(f"{dest.name}: does not match DAB's checksum; downloading again")
        dest.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    for url in urls:
        try:
            response = urllib.request.urlopen(url, timeout=600)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        digest, size = hashlib.sha256(), 0
        with response, tmp.open("wb") as out:
            while chunk := response.read(1 << 20):
                if size == 0 and chunk.startswith(b"version https://git-lfs"):
                    break  # an LFS pointer, not the file
                digest.update(chunk)
                out.write(chunk)
                size += len(chunk)
        if size == 0:
            tmp.unlink(missing_ok=True)
            continue
        if expected and (digest.hexdigest(), size) != expected:
            print(f"{dest.name}: {url} does not match DAB's checksum (size {size}, expected {expected[1]})")
            tmp.unlink(missing_ok=True)
            continue
        tmp.replace(dest)
        if expected:
            dest.with_name(dest.name + ".sha256").write_text(expected[0] + "\n")
        return dest
    raise FileNotFoundError(f"{dest.name}: not found{' with a matching checksum' if expected else ''} at {urls}")


def _mirror_files(dataset: str) -> list[str]:
    """Paths under query_<dataset>/ (as query_dataset/...) on the Hugging Face mirror."""
    url = f"https://huggingface.co/api/datasets/{MIRROR_REPO}/tree/{MIRROR_REVISION}/query_{dataset}?recursive=true"
    with urllib.request.urlopen(url, timeout=60) as response:
        entries = json.load(response)
    prefix = f"query_{dataset}/"
    return [e["path"][len(prefix):] for e in entries if e.get("type") == "file" and e["path"].startswith(prefix + "query_dataset/")]


def fetch_dataset(dataset: str, cache: Path, *, with_data: bool) -> Path:
    """Download one DAB dataset's query files (and, with ``with_data``, its data) into
    <cache>/<commit[:12]>/query_<dataset>/ and return that directory."""
    root = cache / UPSTREAM_COMMIT[:12] / f"query_{dataset}"
    prefix = f"query_{dataset}/"
    files = [p[len(prefix):] for p in repo_files(cache) if p.startswith(prefix)]
    if not files:
        raise SystemExit(f"{dataset}: no such DAB dataset at {UPSTREAM_COMMIT[:12]}")
    if with_data:
        # Some data files are only on the mirror, not in the GitHub tree (PATENTS' 5 GB
        # patent_publication.db), so list the mirror's files for this dataset too.
        files += [f for f in _mirror_files(dataset) if f not in files]
    for path in files:
        if path.startswith("query_dataset/"):
            if with_data:
                expected = manifest().get(f"query_{dataset}/{path}")
                if expected is None:
                    print(f"query_{dataset}/{path}: not in DAB's dataset_manifest.tsv; not checksummed")
                download([f"{DATA_MIRROR}/query_{dataset}/{path}", f"{LFS}/query_{dataset}/{path}",
                          f"{RAW}/query_{dataset}/{path}"], root / path, expected)
        else:
            download([f"{RAW}/query_{dataset}/{path}"], root / path)
    return root


def db_clients(root: Path) -> dict[str, dict]:
    """The dataset's db_config.yaml: {logical name: {db_type, db_name | db_path, sql_file | dump_folder}}."""
    return yaml.safe_load((root / "db_config.yaml").read_text())["db_clients"]


def vendor_scaffold(tests: Path, cache: Path) -> None:
    """Copy the DAB helper modules a validator imports (``from common_scaffold.validate.levenshtein
    import levenshtein``) into tests/, from the pinned commit; run_validate.py runs from there."""
    source = (tests / "validate.py").read_text()
    modules = sorted(set(re.findall(r"^\s*from\s+(common_scaffold(?:\.\w+)+)\s+import", source, re.M)))
    for module in modules:
        parts = module.split(".")
        for depth in range(1, len(parts)):
            package = tests.joinpath(*parts[:depth])
            package.mkdir(exist_ok=True)
            (package / "__init__.py").touch()
        rel = module.replace(".", "/") + ".py"
        cached = download([f"{RAW}/{rel}"], cache / UPSTREAM_COMMIT[:12] / rel)
        shutil.copy(cached, tests.joinpath(*parts[:-1]) / f"{parts[-1]}.py")
