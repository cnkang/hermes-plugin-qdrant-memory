# MQ handoff v1

[Protocol](protocol.md) and [pilot](pilot.py) frozen together at
`90017be0c228da68e91f1a8bcc9ae8007991f68a` before generation. The generation
and grading helpers are the unchanged [final-answer pilot](../../../scripts/evaluate_final_answers.py).
The three journals contain only constructed text, local model identifiers,
answers, usage and timings. Each generation received a fresh message list.

## Reproduce

Use a local Ollama instance with the model digests recorded on the first line
of each journal. The original run used Ollama 0.40.22, Python 3.12.14,
qdrant-client 1.20.1 and the public 0.7.3 wheel (SHA-256
`ae41d7f7be6058f262e727e205914a81df4531a1a926226c79fd134a150e46ed`).
All 47 installed Runtime Python sources matched the downloaded wheel.
The C checkout was based on `66f4c674b8498def7bf765f6b53b80e6b86dcb44`.
Run from this repository root at the report revision with GNU timeout.
Keep the checkout off the public lane's Python path.

```sh
set -eu
root=$PWD
work=$(mktemp -d)
cp -R docs/validation/mq-handoff-v1 "$work/pilot"
mkdir "$work/scripts"
cp scripts/evaluate_final_answers.py "$work/scripts/"
cd "$work"
uv venv --python 3.12 env
uv pip install --python env/bin/python hermes-plugin-qdrant-memory==0.7.3 qdrant-client==1.20.1
for lane in A B C; do
  src="$work"
  if [ "$lane" = C ]; then src="$root"; fi
  PYTHONPATH="$src" timeout 600 env/bin/python pilot/pilot.py "$lane" > "$lane.jsonl"
done
cp A.jsonl B.jsonl C.jsonl pilot/
PYTHONPATH="$root" env/bin/python pilot/summarize.py
```

To rescore the saved journals without generation, run
`PYTHONPATH=. python docs/validation/mq-handoff-v1/summarize.py`
from the repository root with Runtime dependencies installed.

## Results

| Lane | Exact / scheduled | Answerable | Abstentions | Input / output tokens | Retrieval p50 / p95 ms | End-to-end p50 / p95 ms |
| --- | --- | --- | --- | --- | --- | --- |
| [A, no records](A.jsonl) | 2/12 | 0/10 | 2/2 | 1228 / 177 | N/A | 427.32 / 4081.85 |
| [B, 0.7.3](B.jsonl) | 12/12 | 10/10 | 2/2 | 2488 / 196 | 1645.09 / 2135.89 | 4500.19 / 5027.35 |
| [C, development](C.jsonl) | 12/12 | 10/10 | 2/2 | 2488 / 196 | 1649.47 / 1914.16 | 4524.03 / 5001.88 |

All 36 local generations completed without retries or metered API charges.
No lane emitted an unsupported assertion or stale code. Both memory lanes
returned the same ordered contexts, including both records for the two-part
task. Each replay skipped the duplicate with the original ID. Both final
corpora matched exactly, with zero unexpected explicit admissions and zero
foreign results delivered. Automatic admission was outside this pilot.

The descriptive signal passed. Memory improved constrained decisions over
abstaining throughout, at about twice the prompt tokens and substantially
higher median latency. Timing includes model loading and local contention.
There is no observed benefit of development over the wheel and no basis for
a default change. This test cannot establish independent host task success,
credential revocation, model generality or long-running project performance.
