#!/bin/bash
# Score /app/answer.txt with the query's upstream validate.py. run_validate.py writes
# /logs/verifier/reward.json: {"reward": 0|1, "stated_answer": 0|1}.
set -uo pipefail

mkdir -p /logs/verifier
python3 /tests/run_validate.py
if [ ! -f /logs/verifier/reward.json ]; then
  echo '{"reward": 0, "stated_answer": 0}' > /logs/verifier/reward.json
fi
if [ -f /app/answer.txt ]; then
  cp /app/answer.txt /logs/verifier/answer.txt || true
fi
