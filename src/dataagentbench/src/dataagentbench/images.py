"""Download DAB datasets and build their read-only database images, on the machine that runs the tasks.

For each dataset, the data files come from DAB's pinned sources into DATA_ROOT. Each PostgreSQL
and MongoDB database becomes one image with the data restored at build time
(images/Dockerfile.postgres, images/Dockerfile.mongo), so trials start in seconds. The SQLite
and DuckDB files go into one named volume per dataset (images/Dockerfile.files), which each task
mounts read-only at /data/<dataset>. Images and volumes stay local.

    uv run dataagentbench-images --datasets bookreview yelp
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .adapter import DATA_ROOT, files_volume, image_tag
from .upstream import UPSTREAM_COMMIT, db_clients, fetch_dataset

IMAGES = Path(__file__).resolve().parents[2] / "images"


def _link_tree(src: Path, dest: Path) -> None:
    """Hard links (no copies) of a dump file or folder, so the build context holds only it."""
    if src.is_dir():
        shutil.copytree(src, dest, copy_function=os.link)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.link(src, dest)


def build(dataset: str, root: Path, force: bool) -> list[str]:
    built = []
    for db_name, cfg in db_clients(root).items():
        if cfg["db_type"] not in ("postgres", "mongo"):
            continue
        tag = image_tag(dataset, db_name)
        if not force and subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0:
            print(f"{tag}: exists (use --force to rebuild)")
            built.append(tag)
            continue
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            ctx = Path(tmp)
            if cfg["db_type"] == "postgres":
                _link_tree(root / cfg["sql_file"], ctx / "dump.sql")
                args = ["-f", str(IMAGES / "Dockerfile.postgres"), "--build-arg", f"DB_NAME={cfg['db_name']}"]
            else:  # mongorestore --dir expects <dir>/<database>/<collection>.bson
                _link_tree(root / cfg["dump_folder"], ctx / "dump")
                args = ["-f", str(IMAGES / "Dockerfile.mongo")]
                ctx = ctx / "dump"
            start = time.time()
            subprocess.run(["docker", "build", "--progress=plain", *args, "-t", tag, str(ctx)], check=True)
        size = subprocess.run(["docker", "image", "inspect", "-f", "{{.Size}}", tag], capture_output=True, text=True).stdout.strip()
        print(f"{tag}: built in {time.time() - start:.0f}s, {int(size or 0) / 1e9:.2f} GB")
        built.append(tag)
    return built


def fill_files_volume(dataset: str, root: Path, force: bool) -> str | None:
    """Put the dataset's SQLite and DuckDB files into its named volume (at their db_path)."""
    files = [cfg["db_path"] for cfg in db_clients(root).values() if cfg["db_type"] in ("sqlite", "duckdb")]
    if not files:
        return None
    volume = files_volume(dataset)
    exists = subprocess.run(["docker", "volume", "inspect", volume], capture_output=True).returncode == 0
    if exists and not force:
        print(f"{volume}: exists (use --force to refill)")
        return volume
    if exists:
        subprocess.run(["docker", "volume", "rm", volume], check=True, capture_output=True)
    tag = f"dataagentbench/{volume}:{UPSTREAM_COMMIT[:12]}"
    start = time.time()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        for rel in files:
            _link_tree(root / rel, Path(tmp) / rel)
        subprocess.run(["docker", "build", "--progress=plain", "-f", str(IMAGES / "Dockerfile.files"),
                        "--build-arg", f"DATASET={dataset}", "-t", tag, tmp], check=True)
    # Mounting an empty named volume over /data/<dataset> copies the image's files into it.
    subprocess.run(["docker", "volume", "create", volume], check=True, capture_output=True)
    subprocess.run(["docker", "run", "--rm", "-v", f"{volume}:/data/{dataset}", tag, "true"], check=True)
    subprocess.run(["docker", "image", "rm", tag], check=True, capture_output=True)
    print(f"{volume}: {len(files)} file(s) in {time.time() - start:.0f}s")
    return volume


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--datasets", nargs="+", required=True, help="DAB dataset names, e.g. bookreview yelp PATENTS")
    parser.add_argument("--data-root", type=Path, default=Path(DATA_ROOT))
    parser.add_argument("--force", action="store_true", help="rebuild images that exist")
    args = parser.parse_args()
    for dataset in args.datasets:
        start = time.time()
        root = fetch_dataset(dataset, args.data_root, with_data=True)
        size = sum(f.stat().st_size for f in (root / "query_dataset").rglob("*") if f.is_file())
        print(f"== {dataset}: {size / 1e6:,.1f} MB in {root} ({time.time() - start:.0f}s)")
        build(dataset, root, args.force)
        fill_files_volume(dataset, root, args.force)


if __name__ == "__main__":
    main()
