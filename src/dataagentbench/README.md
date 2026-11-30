# DataAgentBench → Harbor adapter

## Overview

This adapter runs [DataAgentBench](https://github.com/ucbepic/DataAgentBench) (DAB; [paper](https://arxiv.org/abs/2603.20576)) on its original databases: PostgreSQL, MongoDB, SQLite and DuckDB. Each of DAB's 104 queries (17 datasets, pinned at `ac11ab6`) becomes one Harbor task, `<dataset>-<N>`.

| DAB original | Harbor adapter | Summary |
|---|---|---|
| `query_bookreview/query1/query.json` | `bookreview-1/instruction.md` → `QUERY:` | The question, unchanged |
| `query_bookreview/db_description.txt` | `instruction.md` → `DATABASE DESCRIPTION:` | Database and table descriptions, unchanged |
| `query_bookreview/db_description_withhint.txt` | `instruction.md` → `HINTS:` | Data-quality hints, unchanged (desc-hints setting only) |
| `query_bookreview/db_config.yaml` | `instruction.md` → `DATABASE ACCESS:`, `environment/docker-compose.yaml` | Connection lines at the top of the prompt, plus one Compose service per server database |
| `query_bookreview/query_dataset/books_info.sql` | `images/Dockerfile.postgres` → `dataagentbench/bookreview-books-database` | The `pg_dump`, loaded when the image is built, with a read-only `dab_reader` role |
| `query_<ds>/query_dataset/<dump_folder>/` | `images/Dockerfile.mongo` → `dataagentbench/<ds>-<db>` | The `mongodump`, restored when the image is built; `--auth` with a read-only user |
| `query_bookreview/query_dataset/review_query.db` | volume `dataagentbench-bookreview-files-<commit>` → `/data/bookreview/…` (`:ro`) | SQLite and DuckDB files, mounted read-only |
| `download.sh`, plus your own PostgreSQL and MongoDB servers | `uv run dataagentbench-images` | Downloads the data, checks it against DAB's checksums, and builds the images and volumes locally |
| `common_scaffold/prompts/prompt_builder.py` (system prompt) | — | *Not migrated:* agents use their own system prompts |
| `common_scaffold/tools/*` (`list_db`, `query_db`, `execute_python`, `return_answer`) | `environment/Dockerfile` | Replaced by database CLIs and Python libraries in the agent container |
| `common_scaffold/DataAgent.py`, `run_agent.py` | `harbor run -a claude-code` or `-a codex` | *Not migrated:* Harbor's agents replace DAB's ReAct agent |
| — | `instruction.md` → `OUTPUT:` | *Added:* write `/app/answer.txt`, in place of `return_answer` |
| `query_bookreview/query1/validate.py`, `ground_truth.csv` | `tests/` | DAB's validator, unchanged, in a separate verifier container |
| — | `solution/` | *Added:* an oracle that answers with `ground_truth.csv` |
| `failure_analysis/*` | — | *Still to port* to `harbor analyze` |

## What is DataAgentBench?

DataAgentBench, from UC Berkeley's EPIC Lab and Hasura PromptQL, tests data agents on realistic enterprise data. Each query spans several databases on different engines. The data is deliberately messy: keys that only join fuzzily, fields stored as stringified JSON, and values buried in free text. An agent answers in plain text, and a per-query `validate.py` checks the answer against `ground_truth.csv`. The paper reports pass@1 over 5 trials per query.

## Adapter Features

- **Original databases, read-only.** PostgreSQL 17.7 and MongoDB 8.2.1 (the versions DAB used) run as task-local Compose services, built from DAB's dumps. SQLite and DuckDB files are mounted read-only. DAB's tools open every database read-only; here it's enforced on the database side:
  - **PostgreSQL:** the `dab_reader` role has `SELECT` only and `default_transaction_read_only=on`, and the superuser is refused from other containers.
  - **MongoDB:** `mongod --auth`, with a single `readAnyDatabase` user.
- **`DATABASE ACCESS` instead of DAB's tools.** DAB's tools hide connection details behind `query_db`. Harbor agents connect themselves, so the adapter turns each `db_config.yaml` entry into one line at the top of the prompt: host or file, CLI command, and Python call.
- **DAB's prompt, unchanged.** `QUERY`, `DATABASE DESCRIPTION` and `HINTS` keep DAB's text and order; only `DATABASE ACCESS` and `OUTPUT` are added.
- **The paper's three prompt settings**, chosen with `--setting`:

  | Setting | Prompt | DAB CLI |
  |---|---|---|
  | `desc-hints` (default) | access, query, description, hints | `run_agent.py --use_hints` |
  | `desc-only` | access, query, description | `run_agent.py` |
  | `question-only` | access, query | not in DAB's code (the paper's "w/o desc+hints") |

  Settings other than the default add a suffix to the task name, such as `bookreview-1-desc-only`.
- **Agents.** Harbor's `claude-code` and `codex` agents match the paper's Claude Code and Codex runs, which queried through database CLIs and Python scripts. The agent image provides `psql`, `sqlite3`, `duckdb` 1.1.3, `mongosh` 2.3.8, `psycopg2`, `pymongo`, `duckdb`, `pandas` and `pyarrow`. No custom agents were added.
- **Same scoring as DAB.** A separate verifier container gets only `/app/answer.txt` and runs the query's own `validate.py`. Two rewards are recorded:
  - `reward`: DAB's score.
  - `stated_answer`: the same validator on just the first paragraph, because DAB's validators also accept a correct value mentioned anywhere in the text.

## Generated Task Structure

```
datasets/dataagentbench/
└── bookreview-1/                   # <dataset>-<N>[-<setting>]
    ├── task.toml                   # name ucbepic/dataagentbench__bookreview-1; DAB authors; [metadata] dataset, query, setting, engines, images
    ├── instruction.md              # DATABASE ACCESS, QUERY, DATABASE DESCRIPTION, HINTS, OUTPUT
    ├── environment/
    │   ├── Dockerfile              # agent container: database CLIs and Python clients
    │   └── docker-compose.yaml     # database services (local images) and the read-only files volume
    ├── solution/
    │   ├── solve.sh                # oracle: copies answer.txt to /app/answer.txt
    │   └── answer.txt              # the query's ground_truth.csv
    └── tests/
        ├── Dockerfile              # verifier container
        ├── test.sh                 # runs run_validate.py
        ├── run_validate.py         # writes /logs/verifier/reward.json (reward, stated_answer)
        ├── validate.py             # DAB's validator, unchanged
        ├── ground_truth.csv
        └── common_scaffold/…       # DAB helpers the validator imports, when it imports any
```

## Run Evaluation / Harness

Build the database images and volumes once, on the machine that runs the tasks, then generate the tasks and run them:

```bash
cd src/dataagentbench
uv run dataagentbench-images --datasets bookreview yelp       # downloads to /opt/dab-data; builds images and volumes
uv run dataagentbench --task-ids bookreview-1 yelp-1          # writes datasets/dataagentbench/
harbor run -p datasets/dataagentbench -a oracle               # oracle check
harbor run -p datasets/dataagentbench -a claude-code -m anthropic/claude-sonnet-4-6 -k 5
harbor run -c src/dataagentbench/run_dataagentbench.yaml      # reference config
```

## Usage: Create Task Directories

```bash
cd src/dataagentbench
uv run dataagentbench --output-dir ../../datasets/dataagentbench             # all 104 queries
uv run dataagentbench --task-ids bookreview-1 yelp-2 --overwrite
uv run dataagentbench --setting desc-only --output-dir ../../datasets/dataagentbench-desc-only
uv run dataagentbench --limit 10
```

Task generation downloads only DAB's query files, from GitHub at the pinned commit. Set `GH_TOKEN` to avoid GitHub's API rate limit. The data is downloaded only by `dataagentbench-images`.

## Comparison with Original Benchmark (Parity)

**Oracle:** 104/104 tasks score 1.0 with `harbor run -a oracle` (Harbor 0.25.0, on an EC2 x86-64 worker with all 17 datasets built). One task needed the oracle fix described under Notes & Caveats.

Parity hasn't been run yet. The planned comparison is against the paper's main experiment (desc + hints, 5 trials per query):

| Agent | Model | Metric | Number of Runs | Dataset Size | Original Performance | Harbor Performance |
|---|---|---|---|---|---|---|
| claude-code | anthropic/claude-sonnet-4-6 | pass@1 | 5 | 104 | 48% (paper) | — |
| codex | openai/gpt-5.5 | pass@1 | 5 | 104 | 57% (paper) | — |

The paper doesn't publish per-run scores, so the original side needs re-running before standard errors can be compared. To reproduce:

```bash
# Original (DAB): the paper's Claude Code and Codex harnesses are not in the DAB repo; its
# built-in ReAct agent runs as
python run_agent.py --dataset bookreview --query_id 1 --llm <model> --iterations 100 --use_hints
# Harbor
harbor run -p datasets/dataagentbench -a claude-code -m anthropic/claude-sonnet-4-6 -k 5
```

## Notes & Caveats

- **Benchmark bug in DAB, and how the oracle handles it.** For `civic_unstructured` query 6, the `ground_truth.csv` is `2023,88615000`. Its own `validate.py` extracts numbers with `\b[\d,]+`, which reads that as the single number `202388615000`, so DAB's reference answer fails DAB's validator. The validator isn't changed. Instead, the oracle writes each CSV row with its fields joined by `", "` (`2023, 88615000`). That passes all 104 validators. Agents are scored by the unchanged validators.
- **Prompt.**
  - DAB's system prompt isn't used, because it describes DAB's own tools.
  - The user prompt adds `DATABASE ACCESS` at the top and `OUTPUT` at the end. In DAB the agent only sees logical database names, since the tools hold the connection details.
  - The paper's "w/o desc+hints" setting isn't in DAB's code, because `run_agent.py` always loads the description. `question-only` keeps `DATABASE ACCESS`, since the agent can't otherwise find the databases.
- **Context compaction.** Access details in the user prompt could be summarised away on long runs. Alternatives would be a system prompt (only `claude-code` supports appending one), `AGENTS.md`/`CLAUDE.md`, or a task skill (`skills_dir`).
- **Network.** The paper disables network access during runs, but tasks use `network_mode = "public"` so agents can reach their model APIs. Agents could therefore look up public sources, such as the agnews labels on Hugging Face.
- **Limits.** DAB stops after 100 iterations, with a 600 s timeout per tool call. Here the agent gets 3600 s in total.
- **Local Docker only.** The database images (`pull_policy: never`) and the external files volume are built on the worker by `dataagentbench-images`, so cloud sandboxes aren't supported yet.
- **Images need rebuilding after Dockerfile changes.** The image and volume names include the DAB commit, so after changing `images/Dockerfile.*`, rebuild with `--force`.
- **Failure-mode analysis.** DAB's `failure_analysis/` (an LLM judge for FM1–FM4) is ported to a `harbor analyze` rubric in a separate adapter, but not yet to this one.

## Installation / Prerequisites

- Docker with Compose, on a Linux x86-64 worker. The agent Dockerfile also has arm64 downloads, but they're untested.
- [uv](https://docs.astral.sh/uv/) and Harbor (`uv tool install harbor`).
- Disk space for the datasets you build: from a few MB (bookreview) to several GB (imdb, PATENTS).
- Write access to `/opt/dab-data`, or pass `--data-root`.

## Troubleshooting

- **`pull access denied` for `dataagentbench/...`:** the database images haven't been built on this machine. Run `uv run dataagentbench-images --datasets <dataset>`.
- **`external volume ... not found`:** same cause: build the dataset with `dataagentbench-images`.
- **`HTTP Error 403` while generating:** you've hit GitHub's API rate limit. Set `GH_TOKEN`.
- **A file doesn't match DAB's checksum:** the download is retried from the mirror, then from GitHub LFS. A persistent mismatch means the upstream file has changed.

## Citation

```bibtex
@article{ma2026can,
  title={Can AI Agents Answer Your Data Questions? A Benchmark for Data Agents},
  author={Ma, Ruiying and Shankar, Shreya and Chen, Ruiqi and Lin, Yiming and Zeighami, Sepanta and Ghosh, Rajoshi and Gupta, Abhinav and Gupta, Anushrut and Gopal, Tanmai and Parameswaran, Aditya G},
  journal={arXiv preprint arXiv:2603.20576},
  year={2026}
}
```

## Authors & Contributions

Adapter by Tahir Fayyaz (tahirfayyaz@gmail.com). DataAgentBench is by Ruiying Ma, Shreya Shankar, Ruiqi Chen, Yiming Lin, Sepanta Zeighami, Rajoshi Ghosh, Abhinav Gupta, Anushrut Gupta, Tanmai Gopal and Aditya G. Parameswaran.
