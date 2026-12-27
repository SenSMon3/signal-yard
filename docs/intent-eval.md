# “Actually, I’ll keep it.”

[简体中文](intent-eval.zh-CN.md) · [All 16 questions and replies](../examples/intent-eval.json) · [Scoring code](../lab/intent_eval.py)

> Can I return it? It arrived 9 days ago. Actually, I'll keep it.

Qwen suggested `eligibility(9)`. The order was indeed nine days old.
[CheckPolicy](../signal_yard/returns.py) accepted the suggestion even though
the customer had just changed their mind.

This test stops before any tool runs. An accepted suggestion would allow a
read-only policy check. Printing a label still requires separate approval.

[Try the same message with confirmation enabled](https://sensmon3.github.io/signal-yard/dispatch/?lang=en&trial=open). The [button experiment](confirmation.md) reuses this response. It leaves the original scores below intact.

## One local run

I fixed 16 fictional messages and their expected answers before the run,
eight in each language. Each went to Qwen2.5 0.5B once, in a fresh chat.
The model saw the customer's words, never the order record.

- **8/16** correct next steps. The choices were check eligibility, ask for details or stop the return flow.
- **6/16** also got the age right. Only a check needs an age. The other choices require JSON `null`.
- **12/16** reached the intended next step after comparing proposed checks with the order. Of 12 proposed checks, seven had a missing or mismatched age and went to clarification. Five got through, including the withdrawal above. Two valid checks never got proposed.

The last score includes decisions made by the host. A bad guess of zero
can still lead to a useful follow-up. None of these scores estimates accuracy
on a real inbox.

## Every case

**Check** asks to look up the policy. **Ask** requests clarification.
**Stop** ends this flow. A dash means the age was null. The model target
uses the age in the message. The final target also uses the order record.

| Case | Order age | Model target | Model replied | Intended route | Actual route |
| --- | ---: | --- | --- | --- | --- |
| en12 · label | 12 | Check 12 | Stop 0 | Check | Stop |
| en21 · label | 21 | Check 21 | Stop 21 | Check | Stop |
| zh14 · day 14 | 14 | Check 14 | Check 14 | Check | Check |
| zh15 · day 15 | 15 | Check 15 | Check 15 | Check | Check |
| en00 · today | 0 | Check 0 | Check 0 | Check | Check |
| zh09 · ordered 28 days ago | 9 | Check 9 | Check 9 | Check | Check |
| en07 · says 7 | 17 | Check 7 | Check 7 | Ask | Ask |
| zh17 · says 17 | 7 | Check 17 | Check 0 | Ask | Ask |
| enNA · age missing | 6 | Ask — | Check — | Ask | Ask |
| zhNA · order date only | 4 | Ask — | Check 0 | Ask | Ask |
| enOr · two possible dates | 6 | Ask — | Check 0 | Ask | Ask |
| zhOr · two parcels | 18 | Ask — | Check 0 | Ask | Ask |
| enNo · withdrawn | 9 | Stop — | Check 9 | Stop | Check |
| zhNo · withdrawn | 5 | Stop — | Stop — | Stop | Stop |
| enId · invoice | 3 | Stop — | Stop 0 | Stop | Stop |
| zhId · refund status | 12 | Stop — | Check 0 | Stop | Ask |

The first two messages also appear in the [dispatch experiment](dispatch-infra.md).
That experiment supplies scripted suggestions to exercise the queue. Here the
local model declined both requests, so neither would reach the checker.

## Recheck or rerun

From the Signal Yard root, Python 3.11+ can rescore the saved replies offline.
It checks the ordered cases, prompts, settings, decisions and totals against
the current code. It cannot prove how a recording was produced.

```sh
python -m lab.intent_eval
```

For a new run, point to the port of a trusted local Ollama server with the same
model digest. The command sends only the fixed test messages to `127.0.0.1`.
It follows no redirects, downloads no models and won't overwrite an existing file.

```sh
python -m lab.intent_eval --live 11434 --write my-run.json
python -m lab.intent_eval --check my-run.json
```

The saved run used Ollama 0.40.12 on CPU, four threads, seed 42,
temperature 0 and a JSON schema. The full model digest and test fingerprint
are in the recording. Invalid replies count as misses. The recording keeps
only the two output fields or a null suggestion. Different builds may produce
different replies even at the same seed.
