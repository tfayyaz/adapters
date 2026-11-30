"""CLI: generate DataAgentBench tasks on the original databases."""

from __future__ import annotations

import argparse
from pathlib import Path

from .adapter import SETTINGS, DataAgentBenchAdapter

# <repo>/src/dataagentbench/src/dataagentbench/main.py -> <repo>/datasets/dataagentbench
DEFAULT_OUTPUT = Path(__file__).resolve().parents[4] / "datasets" / "dataagentbench"


def main() -> None:
    parser = argparse.ArgumentParser(description="DataAgentBench on its original databases -> Harbor tasks")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT, help="where task directories are written")
    parser.add_argument("--task-ids", nargs="+", help="<dataset>-<N> with DAB's dataset names, e.g. bookreview-1 yelp-2; default: all")
    parser.add_argument("--limit", type=int, help="generate at most this many tasks")
    parser.add_argument("--overwrite", action="store_true", help="replace task directories that exist")
    parser.add_argument("--setting", choices=SETTINGS, default="desc-hints",
                        help="the paper's prompt setting: desc-hints (default), desc-only (w/o hints), question-only (w/o desc+hints)")
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/dataagentbench"), help="download cache for DAB's query files")
    parser.add_argument("--split", choices=("full", "parity"), default="full",
                        help="parity: the 30-task parity subset (query 1 of every dataset, plus query 2 of the 13 largest)")
    args = parser.parse_args()
    DataAgentBenchAdapter(
        output_dir=args.output_dir,
        limit=args.limit,
        overwrite=args.overwrite,
        task_ids=args.task_ids,
        setting=args.setting,
        cache_dir=args.cache_dir,
        split=args.split,
    ).run()


if __name__ == "__main__":
    main()
