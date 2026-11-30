"""Score /app/answer.txt with the query's upstream DataAgentBench validate.py.

Writes two rewards to /logs/verifier/reward.json:
- ``reward``: the validator on the whole answer, as DataAgentBench scores it.
- ``stated_answer``: the validator on the stated answer only: the first paragraph, plus the
  next one when the first ends with ":" (a list). DAB's validators look for the expected
  value anywhere in the text, so an answer that names another result but mentions the
  gold one as an alternative passes ``reward``; it fails ``stated_answer``.
"""

import importlib.util
import json
import re
from pathlib import Path

ANSWER = Path("/app/answer.txt")
REWARDS = Path("/logs/verifier/reward.json")

spec = importlib.util.spec_from_file_location("validate", Path(__file__).with_name("validate.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def stated_answer(text: str) -> str:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    if not paragraphs:
        return ""
    head = paragraphs[0]
    if head.rstrip("*_ ").endswith(":") and len(paragraphs) > 1:
        head += "\n" + paragraphs[1]
    head = re.sub(r"^\s*#+\s*", "", head)  # a markdown heading
    return re.sub(r"^\W*answer\W*:?\s*", "", head, flags=re.I)


def check(text: str) -> tuple[bool, str]:
    try:
        return module.validate(text)
    except Exception as exc:  # noqa: BLE001 - a crashing validator scores 0
        return False, f"validate.py raised {exc!r}"


answer = ANSWER.read_text() if ANSWER.exists() else ""
passed, reason = check(answer)
stated = stated_answer(answer)
stated_passed, stated_reason = check(stated) if stated else (False, "no answer")
print(f"answer chars: {len(answer)}; passed: {passed}; {reason}")
print(f"stated answer: {stated[:300]!r}; passed: {stated_passed}; {stated_reason}")
REWARDS.write_text(json.dumps({"reward": int(passed), "stated_answer": int(stated_passed)}))
