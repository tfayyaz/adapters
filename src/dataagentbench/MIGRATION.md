# DataAgentBench → Harbor: migration notes

Harbor adapter for [DataAgentBench](https://github.com/ucbepic/DataAgentBench) (DAB; [paper](https://arxiv.org/abs/2603.20576)) on its original databases: PostgreSQL, MongoDB, SQLite and DuckDB. Upstream is pinned at `ac11ab6`.

The adapter's [README](README.md) follows the required sections for this repo. This file records what was migrated from DAB and what was not.

## Overview: DAB files → Harbor files

The example paths use `bookreview`, query 1. Each DAB query becomes one Harbor task, `<dataset>-<N>`.

| DAB original | Harbor adapter | Summary |
|---|---|---|
| `query_bookreview/query1/query.json` | `bookreview-1/instruction.md` → `QUERY:` | The question, unchanged |
| `query_bookreview/db_description.txt` | `instruction.md` → `DATABASE DESCRIPTION:` | Database and table descriptions, unchanged |
| `query_bookreview/db_description_withhint.txt` | `instruction.md` → `HINTS:` | Data-quality hints, unchanged. Included only in the desc + hints setting. |
| `query_bookreview/db_config.yaml` | `instruction.md` → `DATABASE ACCESS:`<br>`environment/docker-compose.yaml` | The logical-name → engine/file map. Becomes the connection lines at the top of the prompt, plus one Compose service per server database. |
| `query_bookreview/query_dataset/books_info.sql` | `images/Dockerfile.postgres` → image `dataagentbench/bookreview-books-database` | PostgreSQL `pg_dump`, loaded once when the image is built. Read-only `dab_reader` role. |
| `query_<ds>/query_dataset/<dump_folder>/` *(e.g. yelp)* | `images/Dockerfile.mongo` → image `dataagentbench/<ds>-<db>` | MongoDB `mongodump`, restored when the image is built. Runs with `--auth` and a read-only user. |
| `query_bookreview/query_dataset/review_query.db` | `images/Dockerfile.files` → volume `dataagentbench-bookreview-files-<commit>`, mounted `:ro` at `/data/bookreview/` | SQLite and DuckDB files, in a read-only named volume |
| `download.sh`, plus your own PostgreSQL and MongoDB servers | `dataagentbench-images` (`images.py`) | Downloads the pinned data, checks it against DAB's checksums, and builds the database images and the files volume on the machine that runs the tasks |
| `common_scaffold/prompts/prompt_builder.py` (system prompt) | — | *Not migrated.* Harbor agents use their own system prompts. |
| `common_scaffold/tools/*` (`list_db`, `query_db`, `execute_python`, `return_answer`) | `environment/Dockerfile` | Replaced by database CLIs (`psql`, `sqlite3`, `duckdb`, `mongosh`) and Python libraries (`psycopg2`, `pymongo`, `duckdb`, `pandas`, `pyarrow`) in the agent container |
| `common_scaffold/DataAgent.py`, `run_agent.py` | `harbor run -a claude-code` or `-a codex` | *Not migrated.* Harbor's built-in agents replace DAB's ReAct agent. |
| — | `instruction.md` → `OUTPUT:` | *Added.* Write the answer to `/app/answer.txt`; this replaces `return_answer`. |
| `query_bookreview/query1/validate.py`, `ground_truth.csv`, `common_scaffold/validate/*` | `tests/validate.py`, `tests/ground_truth.csv`, `tests/run_validate.py`, `tests/test.sh`, `tests/Dockerfile` | DAB's validator, unchanged, in a separate verifier container. Writes `reward` and `stated_answer`. Any `common_scaffold` helpers it imports are copied into `tests/`. |
| — | `solution/solve.sh`, `solution/answer.txt` | *Added.* An oracle that answers with `ground_truth.csv`. |
| — | `task.toml` | *Added.* Metadata (dataset, query, setting, engines, pinned commit), DAB's authors, timeouts and verifier mode |
| `failure_analysis/*` (LLM judge, FM1–FM4) | — | Failure-mode analysis, moved to `harbor analyze` in the lakehouse adapter. *Still to port to this one.* |

## 1. Agents

| DAB | Migrated? |
|---|---|
| DAB's ReAct agent (`common_scaffold/DataAgent.py`, used for Gemini-3.1-Pro in the paper) | **No.** This adapter focuses on public agent harnesses. |
| Claude Code (Claude-Sonnet-4.6) and Codex (GPT-5.5) | **No**, because Harbor's built-in `claude-code` and `codex` agents are used instead. Their code isn't in the DAB repo either. The paper says they queried through database CLIs (`duckdb`, `sqlite3`, `psql`, `mongosh`) or through Python scripts using `duckdb`, `sqlite3`, `psycopg2` or `pymongo`, and ran other Python from bash. |

## 2. Environment

DAB runs on the host: you install PostgreSQL and MongoDB yourself, load the dumps, and the ReAct agent's Python tool runs in a Docker sandbox. In Harbor, each task is a Docker Compose environment:
- `main` is the agent container.
- One service per PostgreSQL or MongoDB database.
- A separate verifier container.

Each trial starts from fresh copies of the databases, so changes don't carry over between trials.

### 2.i Databases
- **Source:** DAB's own files, unchanged. They're downloaded from DAB's Hugging Face mirror (`ruiyingm/DataAgentBench-data`, pinned revision), with GitHub as a fallback.
- **Build step:** run `dataagentbench-images` once on the machine that runs the tasks. It downloads each dataset to `/opt/dab-data`, checks every file against DAB's own `dataset_manifest.tsv`, and builds one local image per server database, with the data restored at build time:
  - `images/Dockerfile.postgres`: PostgreSQL 17.7, restored from the `pg_dump`
  - `images/Dockerfile.mongo`: MongoDB 8.2.1, restored with `mongorestore`

  These are the versions DAB used. The images are tagged `dataagentbench/<dataset>-<db>:<commit>` and are never pushed (`pull_policy: never`), so trials start in seconds.
- **SQLite and DuckDB:** the files go into one named volume per dataset (`dataagentbench-<dataset>-files-<commit>`, filled with `images/Dockerfile.files`), mounted read-only at `/data/<dataset>/`. A volume is used rather than a bind mount of `/opt/dab-data`, because `harbor lint` rejects bind mounts from outside the task directory (`compose-external-bind-mount`). Copying the files into every task isn't practical: imdb is about 4 GB across 10 tasks, and PATENTS is about 5.5 GB.

**What DAB ships for each engine** (from each dataset's `db_config.yaml`):

| Engine | `db_config.yaml` key | File | How it's loaded |
|---|---|---|---|
| PostgreSQL | `sql_file` | A plain-text `pg_dump` (`.sql`) | Replayed with `psql -f` into a database named `db_name` |
| MongoDB | `dump_folder` | A `mongodump` folder of `.bson` files | `mongorestore` |
| SQLite | `db_path` | The database file (`.db`) | Opened directly |
| DuckDB | `db_path` | The database file (`.duckdb`) | Opened directly |

**Example: `sql_file: query_dataset/books_info.sql`** (bookreview, 649 KB). It's a plain-text SQL script written by `pg_dump` 17.5, not a binary backup:
1. Session settings (`SET client_encoding = 'UTF8'`, an empty `search_path`, …).
2. The schema: `CREATE TABLE public.books_info (title text, subtitle text, author text, rating_number bigint, features text, description text, price double precision, store text, categories text, details text, book_id text)` and `ALTER TABLE … OWNER TO postgres`.
3. The data: one `COPY public.books_info (…) FROM stdin;` block of 200 tab-separated rows (`\N` means NULL), ending in `\.`. The `author`, `features`, `description` and `categories` values are JSON-like strings, which is what the hints warn about. IDs look like `bookid_200`.

The dump has no `CREATE DATABASE`, so the loader creates the database (`bookreview_db`) and then runs the script inside it:
- **DAB:** `QueryDBTool` does this on the agent's local server at the start of each run, through `postgres_utils.load_db`, and drops the database again in `clean_up()`.
- **Harbor:** `Dockerfile.postgres` does it once, at image build time (`createdb` and `psql -f`). It then adds the read-only `dab_reader` role described below.

**Read-only, as in DAB.** DAB's tools open every database read-only. Harbor enforces the same on the database side, so the agent can't get around it:

| Engine | DAB (`common_scaffold/tools/db_utils`) | Harbor |
|---|---|---|
| PostgreSQL | queries run with `default_transaction_read_only=on` | The agent connects as `dab_reader`, which has `default_transaction_read_only=on` and `SELECT`-only grants: no `INSERT`, `UPDATE`, `CREATE` or temporary tables, even after `SET default_transaction_read_only=off`. `pg_hba.conf` accepts only `dab_reader` from other containers, so the `postgres` superuser can't be used. |
| MongoDB | `query_db` only runs `find` | `mongod --auth`. The only user, `dab_reader`, has the `readAnyDatabase` role, so inserts and drops fail and anonymous access is refused. |
| SQLite | `sqlite3.connect("file:…?mode=ro", uri=True)` | The files volume is mounted read-only (`:ro`), and the prompt suggests `sqlite3 -readonly` and `mode=ro`. |
| DuckDB | `duckdb.connect(…, read_only=True)` | The files volume is mounted read-only (`:ro`), and the prompt suggests `duckdb -readonly` and `read_only=True`. |

Tested on small test databases, from a separate container acting as the agent:
- **PostgreSQL:** reads work; writes, DDL and temporary tables are refused; connecting as `postgres` is refused.
- **MongoDB:** reads work; `insertOne` and `drop` are refused; unauthenticated queries are refused; the healthcheck `ping` still works.

### 2.ii Tools and libraries
- **Not used:** DAB's `list_db`, `query_db`, `execute_python` and `return_answer` tools.
- **Installed in the agent image** (`environment/Dockerfile`):
  - Base: Python 3.12, as in DAB's `environment.yaml`
  - CLIs: `psql` (postgresql-client), `sqlite3`, `duckdb` 1.3.1, `mongosh` 2.3.8
  - Python, at DAB's `environment.yaml` versions: `psycopg2-binary` 2.9.9, `pymongo` 4.13.2, `duckdb` 1.3.1, `pandas` 2.3.0, `pyarrow` 22.0.0
- **Answer file:** the agent uses its own shell and Python, and writes `/app/answer.txt` in place of calling `return_answer`.

## 3. Instructions

### 3.1 System prompt
**Not migrated.** Harbor agents use their own default system prompts. DAB's ReAct system prompt (tool list, `__RESULT__` print format, "always use tool calls") is specific to its own agent.

### 3.2 User prompt

Harbor puts a `DATABASE ACCESS` section at the top, keeps DAB's sections in DAB's order with DAB's text, and adds an `OUTPUT` section at the end:

| DAB (`prompt_builder.init_messages`) | Harbor (`task-template/instruction.md`) |
|---|---|
| `QUERY:`<br>`{query.json}`<br><br>`DATABASE DESCRIPTION:`<br>`{db_description.txt}`<br><br>`{db_description_withhint.txt}` *(with `--use_hints`)* | **Added** `DATABASE ACCESS:` the host or file path, CLI command and Python call for each logical database<br><br>`QUERY:`<br>`{query.json}`<br><br>`DATABASE DESCRIPTION:`<br>`{db_description.txt}`<br><br>`{db_description_withhint.txt}` *(desc + hints setting)*<br><br>**Added** `OUTPUT:` write the final answer to `/app/answer.txt` |

**How DAB connects the agent to the databases.** The agent never sees connection details or credentials:
- **Logical names only:** the prompt gives each database's logical name (e.g. `books_database`) and its engine (e.g. "stored in a PostgreSQL database"). The agent passes that name to `query_db` or `list_db`.
- **Name lookup:** the tools look the name up in the dataset's `db_config.yaml`, which gives the engine and the source: `sql_file` (PostgreSQL), `dump_folder` (MongoDB) or `db_path` (SQLite and DuckDB).
- **Loading:** when the agent starts, `QueryDBTool` loads each PostgreSQL dump (`psql -f`) and MongoDB dump (`mongorestore`) into the local server. It drops them again in `clean_up()`.
- **Credentials:** they come from environment variables or `.env`, through `db_config.py`, and the agent can't see them. The defaults are `PG_HOST=127.0.0.1`, `PG_PORT=5432`, `PG_USER=postgres` with an empty `PG_PASSWORD`, and `MONGO_URI=mongodb://localhost:27017/`.
- **Read-only:** PostgreSQL queries run with `default_transaction_read_only=on`, SQLite opens with `mode=ro`, and DuckDB with `read_only=True`.

**In Harbor: `db_config` becomes `DATABASE ACCESS`.** There are no DAB tools, so the agent connects itself. The adapter (`connections()` in `adapter.py`) turns each entry of `db_config.yaml` into one line of the prompt, filling in what DAB's `db_config.py` supplied from its environment:

| `db_config.yaml` entry | DAB `db_config.py` supplies | Harbor `DATABASE ACCESS` line |
|---|---|---|
| `books_database: {db_type: postgres, db_name: bookreview_db, sql_file: …}` | `PG_HOST=127.0.0.1`, `PG_PORT=5432`, `PG_USER=postgres`, `PG_PASSWORD=""` | `- books_database (PostgreSQL): database bookreview_db on host books-database, user dab_reader, no password (read-only). Terminal: psql -h books-database -U dab_reader -d bookreview_db. Python: psycopg2.connect(host="books-database", user="dab_reader", dbname="bookreview_db")` |
| `<name>: {db_type: mongo, db_name: <db>, dump_folder: …}` | `MONGO_URI=mongodb://localhost:27017/` | `- <name> (MongoDB): database <db> at mongodb://dab_reader:dab_reader@<host>:27017/<db>?authSource=admin (read-only). Terminal: mongosh "<uri>". Python: pymongo.MongoClient("<uri>")["<db>"]` |
| `review_database: {db_type: sqlite, db_path: query_dataset/review_query.db}` | — (a file path) | `- review_database (SQLite): file /data/bookreview/query_dataset/review_query.db (read-only). Terminal: sqlite3 -readonly <path>. Python: sqlite3.connect("file:<path>?mode=ro", uri=True)` |
| `<name>: {db_type: duckdb, db_path: …}` | — (a file path) | `- <name> (DuckDB): file /data/<dataset>/<db_path> (read-only). Terminal: duckdb -readonly <path>. Python: duckdb.connect("<path>", read_only=True)` |

- **Hosts:** each host is the Compose service for that database, named after its logical name (`books_database` → `books-database`).
- **Credentials:** the `dab_reader` credentials are local to the task, and only reach a database that exists for the length of the trial. The `postgres` superuser isn't reachable from the agent.

**The paper's three settings:**

| Setting | DAB CLI | This adapter |
|---|---|---|
| desc + hints | `--use_hints` | ✅ `--setting desc-hints` (the default) |
| w/o hints (desc only) | default, no flag | ✅ `--setting desc-only` |
| w/o desc+hints (question only) | ❌ not in DAB's code: `run_agent.py` always loads `db_description.txt` | ✅ `--setting question-only` (`DATABASE ACCESS` is kept, because it's the only way the agent can find the databases) |

Settings other than the default add a suffix to the task name and directory (e.g. `bookreview-1-desc-only`), so all three can be registered side by side.

## 4. Run the benchmark

Run from `src/dataagentbench/`.

| DAB | Harbor |
|---|---|
| Set up PostgreSQL and MongoDB, then `bash download.sh` | `uv run dataagentbench-images --datasets bookreview yelp` |
| — | `uv run dataagentbench --task-ids bookreview-1 yelp-2` (all 104 queries without `--task-ids`) |
| `python run_agent.py --dataset bookreview --query_id 1 --llm <model> --iterations 100 --use_hints` | `harbor run -p datasets/dataagentbench -a claude-code -m <model> -k 5` (or `-a codex`) |
| `python run_agent.py … ` (no `--use_hints`) | `uv run dataagentbench --setting desc-only` |
| — (not in DAB's code) | `uv run dataagentbench --setting question-only` |

**Differences from DAB:**
- **Network access:** the paper disables network access during runs, but `task.toml` sets `network_mode = "public"` so agents can reach their model APIs. A Harbor allowlist (`allowed_hosts`) for just the model API would be closer to DAB.
- **Limits:** there's no `--iterations` limit; the agent gets a 3600 s time limit instead.
- **Trials:** DAB's 5 runs per query map to `-k 5`.

## 5. Verifier
- **Same scoring as DAB:** a separate verifier container (`environment_mode = "separate"`) copies in only `/app/answer.txt` and runs the query's own upstream `validate.py`. No database access is needed.
- **Rewards** written to `/logs/verifier/reward.json`:
  - `reward`: the validator on the whole answer, as DAB scores it.
  - `stated_answer`: the validator on just the first paragraph. DAB's validators look for the expected value anywhere in the text, so this catches answers that only mention the right value as an alternative.
- **Oracle:** `solution/solve.sh` writes the query's `ground_truth.csv` as the answer, with each row's fields joined by `", "`. On EC2 with Harbor 0.25.0 and all 17 datasets built, all **104/104** tasks score 1.0.
  - **DAB bug:** with the CSV written as it is, 103/104 pass. `civic_unstructured` query 6's ground truth `2023,88615000` fails its own validator, whose number regex `\b[\d,]+` reads it as `202388615000`. Joining fields with `", "` fixes the oracle without touching the validator.
- **Checks:** upstream `scripts/validate_adapter.py` gives 0 errors and 15 warnings, all parity placeholders. `harbor lint` (0.25.0) finds nothing in all 104 tasks.

## 6. Failure mode analysis
DAB's `failure_analysis/` (an LLM judge applying failure modes FM1–FM4) is migrated to `harbor analyze`:
- a rubric (`rubric.toml`) holding FM1–FM4 plus `no_answer` and `reference_or_grading_issue`
- a prompt (`prompt.md`)
- `failures.py`, which selects failed trials and counts the failure modes

```bash
harbor analyze <failed-trials-dir> -r failure_analysis/rubric.toml -p failure_analysis/prompt.md -a claude-code -m <model>
```

It's still to be ported from the Databricks lakehouse version and tested on runs against the original databases.

## Considerations

### Where to put database access, CLIs and libraries

The agent needs more than DAB's prompt gives it: how to reach each database, plus which CLIs and Python libraries are installed. There are four places this could go. I checked each against Harbor `main` @ `804b572`.

| Option | How | Pros | Cons / to confirm |
|---|---|---|---|
| **1. User prompt** (`instruction.md`) ✅ *current* | A `DATABASE ACCESS` section at the top, before DAB's `QUERY` | Works with every Harbor agent, with no runtime setup. The access details are generated per task from `db_config.yaml`. | It's part of the conversation, so if the agent compacts its context on a long run, the details could be summarised away. It also adds text DAB's user prompt doesn't have. |
| **2. Agent system prompt** | Append at run time, e.g. `harbor run -a claude-code --ak append_system_prompt="…"` | Stays in place after compaction. Keeps `instruction.md` the same as DAB's user prompt. | Each agent handles this differently. `claude-code` has `append_system_prompt` (`--append-system-prompt`). I didn't find an equivalent for `codex` or most other agents. The per-task text would also have to be passed in at run time, since it's not part of the task. |
| **3. `AGENTS.md` / `CLAUDE.md`** | The Dockerfile writes the file into the agent's working directory (`/app`) | It's part of the task. Agents re-read these files, so they survive compaction. | Harbor doesn't manage these files; whether one is read is up to the agent. Claude Code reads `CLAUDE.md` and Codex reads `AGENTS.md`, so the task would need both. Other agents would need checking. |
| **4. Skills** | `environment/skills/<name>/SKILL.md` and `skills_dir = "/skills"` in `task.toml` | Built into Harbor (see Harbor's task docs on skills). 26 of Harbor's installed agents, including `claude-code` and `codex`, register task skills. It's part of the task, and could also hold query examples for each engine. | The agent decides whether to load a skill, so it might never read it. Agents without skills support won't see it. And it's another addition with no equivalent in DAB. |

**Leaning:** keep option 1 for parity and broad agent support, and test option 4 as a variant. Adding option 3 as well would make the details survive compaction for Claude Code and Codex. Whichever is chosen, the three settings in 3.2 apply only to DAB's description and hints. The access details are kept in every setting.
