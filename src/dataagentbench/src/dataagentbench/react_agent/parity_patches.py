"""Changes to DAB's ReAct agent that apply on BOTH sides of a parity run.

Import this module before ``common_scaffold`` is imported, then call ``apply()``. DAB's files
stay byte-for-byte as at the pinned commit; only these two things are swapped at runtime:

1. Model client. DAB picks a provider from the deployment name (``gpt`` -> Azure OpenAI,
   ``claude`` -> api.anthropic.com, ...). With ``OPENAI_BASE_URL`` set, every deployment
   uses an OpenAI-compatible client on that URL instead (e.g. Databricks Model Serving's
   ``/serving-endpoints``), with ``OPENAI_API_KEY``. The model name still selects DAB's
   provider-specific system prompt line. ``DAB_REASONING_EFFORT``, if set, is passed as
   ``reasoning_effort`` on every chat completion. Message content that comes back as a list
   of parts (Model Serving's Claude replies: reasoning, then text) is reduced to its text,
   the string DAB expects.
2. execute_python. DAB runs code with autogen's DockerCommandLineCodeExecutor in a
   ``python-data:3.12`` container (pandas + pyarrow) with its network disconnected. Task
   containers have no Docker, so code runs as a local subprocess with the same contract:
   the code is written to ``tmp_code_<sha256>.py`` in the work dir and run as
   ``timeout 60 <python> <file>`` from it, stdout and stderr together, exit code 124 adding
   "\\n Timeout" (autogen 0.7.5's defaults). ``DAB_EXEC_PYTHON`` is the interpreter: a venv
   with only pandas and pyarrow, like DAB's exec image. Unlike DAB, the subprocess is not cut
   off from the network.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

AUTOGEN_TIMEOUT = 60  # DockerCommandLineCodeExecutor's default; DAB doesn't override it


@dataclass
class _Result:
    exit_code: int
    output: str
    code_file: str | None


class LocalExecutor:
    """The subset of autogen's DockerCommandLineCodeExecutor that DAB's ExecTool uses."""

    def __init__(self, image: str | None = None, work_dir: Path | str = ".", **_: object):
        self.work_dir = Path(work_dir)
        self.python = os.environ.get("DAB_EXEC_PYTHON", "python")

    async def start(self) -> None:
        self.work_dir.mkdir(parents=True, exist_ok=True)

    async def stop(self) -> None:
        return None

    async def execute_code_blocks(self, code_blocks, cancellation_token=None) -> _Result:
        outputs, files, exit_code = [], [], 0
        for block in code_blocks:
            lang = block.language.lower()
            filename = f"tmp_code_{sha256(block.code.encode()).hexdigest()}.{lang}"
            path = self.work_dir / filename
            path.write_text(block.code, encoding="utf-8")
            files.append(path)
            cmd = [self.python if lang in ("python", "py") else "sh", filename]
            proc = subprocess.run(["timeout", str(AUTOGEN_TIMEOUT), *cmd], cwd=self.work_dir,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            output = proc.stdout.decode("utf-8", errors="replace")
            exit_code = proc.returncode
            if exit_code == 124:
                output += "\n Timeout"
            outputs.append(output)
            if exit_code != 0:
                break
        return _Result(exit_code=exit_code, output="".join(outputs), code_file=str(files[0]) if files else None)


def _client_factory(*_args, **_kwargs):
    from openai import OpenAI

    client = OpenAI(base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"])
    create = client.chat.completions.create
    effort = os.environ.get("DAB_REASONING_EFFORT")

    def create_for_dab(*args, **kwargs):
        if effort:
            kwargs.setdefault("reasoning_effort", effort)
        response = create(*args, **kwargs)
        # Model Serving returns Claude's content as a list of parts (reasoning, then text);
        # DAB expects a string, as OpenAI and Anthropic's OpenAI-compatible API return.
        for choice in response.choices:
            if isinstance(choice.message.content, list):
                choice.message.content = "\n".join(
                    part.get("text", "") for part in choice.message.content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
        return response

    client.chat.completions.create = create_for_dab
    return client


def apply() -> None:
    import common_scaffold.DataAgent as data_agent
    import common_scaffold.tools.ExecTool as exec_tool

    exec_tool._NetworkIsolatedDockerExecutor = LocalExecutor
    if os.environ.get("OPENAI_BASE_URL"):
        data_agent.AzureOpenAI = _client_factory
        data_agent.OpenAI = _client_factory
