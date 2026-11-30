"""DAB's own ReAct agent (common_scaffold.DataAgent) as a Harbor agent, for parity runs.

install() puts DAB's agent code at the pinned commit in /opt/dab-react/dab (fetched file by
file, unchanged), DAB's Python dependencies (environment.yaml versions) in one venv, and an
execute_python venv with only pandas and pyarrow, like DAB's python-data:3.12 exec image.
run() runs runner.py, which gives the agent DAB's own system and user prompts and tools; see
runner.py and parity_patches.py for what differs from DAB's run_agent.py.

    harbor run -p datasets/dataagentbench --agent-import-path dataagentbench.react_agent:DataAgentBenchReAct \\
        -m <deployment> --ae OPENAI_BASE_URL=<openai-compatible url> --ae OPENAI_API_KEY=<key>

Without OPENAI_BASE_URL, DAB's own provider selection applies (AZURE_API_*, ANTHROPIC_API_KEY,
GEMINI_API_KEY, TOGETHER_API_KEY, passed with --ae).
"""

from __future__ import annotations

import json
import shlex
import tempfile
from pathlib import Path

from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from ..upstream import RAW, UPSTREAM_COMMIT

HERE = Path(__file__).parent
ROOT = "/opt/dab-react"
# The DAB files DataAgent imports (common_scaffold has no __init__.py: namespace packages).
DAB_FILES = [
    f"common_scaffold/{p}"
    for p in (
        "DataAgent.py", "prompts/prompt_builder.py", "tools/BaseTool.py", "tools/ExecTool.py",
        "tools/ListDBTool.py", "tools/QueryDBTool.py", "tools/ReturnAnswerTool.py",
        "tools/db_utils/db_config.py", "tools/db_utils/duckdb_utils.py", "tools/db_utils/mongo_utils.py",
        "tools/db_utils/postgres_utils.py", "tools/db_utils/sqlite_utils.py",
        "tools/exec_utils/parse_result.py", "validate/validate.py", "validate/levenshtein.py",
    )
]
# DAB's environment.yaml pins. psycopg2-binary stands in for psycopg2 (same version, no
# compiler needed); autogen and docker are only imported by ExecTool, whose executor is swapped.
AGENT_PACKAGES = [
    "openai==2.9.0", "python-dotenv==1.1.1", "pyyaml==6.0.2", "sqlalchemy==2.0.41",
    "psycopg2-binary==2.9.9", "pymongo==4.13.2", "duckdb==1.3.1", "pandas==2.3.0", "numpy==2.2.6",
    "pyarrow==22.0.0", "autogen-core==0.7.5", "autogen-ext[docker]==0.7.5",
]
EXEC_PACKAGES = ["pandas==2.3.0", "pyarrow==22.0.0"]


class DataAgentBenchReAct(BaseInstalledAgent):
    def __init__(self, *args, iterations: int = 100, **kwargs):
        super().__init__(*args, **kwargs)
        self._iterations = int(iterations)

    @staticmethod
    def name() -> str:
        return "dataagentbench-react"

    def version(self) -> str | None:
        return UPSTREAM_COMMIT[:12]

    async def install(self, environment: BaseEnvironment) -> None:
        fetch = " && ".join(
            f"curl -fsSL --create-dirs -o {ROOT}/dab/{f} {RAW}/{f}" for f in DAB_FILES
        )
        await self.exec_as_root(
            environment,
            command=(
                f"set -eu; mkdir -p {ROOT} && {fetch} && "
                f"python3 -m venv {ROOT}/venv && {ROOT}/venv/bin/pip install -q {' '.join(map(shlex.quote, AGENT_PACKAGES))} && "
                f"python3 -m venv {ROOT}/exec && {ROOT}/exec/bin/pip install -q {' '.join(EXEC_PACKAGES)}"
            ),
        )
        for name in ("runner.py", "parity_patches.py"):
            await environment.upload_file(HERE / name, f"{ROOT}/{name}")

    @with_prompt_template
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        if not self.model_name:
            raise ValueError("dataagentbench-react needs a model (-m <deployment name>)")
        logs = self.environment_logs_dir / "dab"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instruction.md"
            path.write_text(instruction)
            await environment.exec(command=f"mkdir -p {logs}", user="root")
            await environment.upload_file(path, f"{logs}/instruction.md")
        await self.exec_as_agent(
            environment,
            command=(
                f"cd {ROOT} && {ROOT}/venv/bin/python runner.py --model {shlex.quote(self.model_name)} "
                f"--instruction {logs}/instruction.md --logs-dir {logs} --iterations {self._iterations} "
                f"2>&1 | tee {logs}/runner.txt"
            ),
            env={"DAB_EXEC_PYTHON": f"{ROOT}/exec/bin/python"},
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Token counts from DAB's own llm_calls.jsonl."""
        log = self.logs_dir / "dab" / "query" / "logs" / "data_agent" / "run" / "llm_calls.jsonl"
        if not log.exists():
            return
        n_in = n_out = 0
        for line in log.read_text().splitlines():
            usage = ((json.loads(line).get("response") or {}).get("usage")) or {}
            n_in += usage.get("prompt_tokens") or 0
            n_out += usage.get("completion_tokens") or 0
        context.n_input_tokens, context.n_output_tokens = n_in, n_out
