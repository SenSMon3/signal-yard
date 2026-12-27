# Swap two skills. Eighteen answers change.

[简体中文](skill-eval.zh-CN.md) · [24 questions and 72 picks](../examples/skill-eval.json) · [Scoring code](../lab/skill_eval.py)

> My password expires on Friday. Where do I change it?

Qwen picked `link-expiry`, which deals with exported files. Put `retry-budget` first
in the list and it picked that instead. The right answer was `null`.

The same model got this one right in English and Chinese, in all three runs.

> The model gateway returned 429 with Retry-After: 8. Can this request finish in 12 seconds?

Here the right **skill** is `retry-budget`. Whether a retry is safe or can finish
in time takes more evidence. The [selector](../signal_yard/selector.py) can
suggest a name. It cannot activate a skill, replay the failed request
or schedule a retry.

## Where it went wrong

I wrote 12 English and 12 Chinese questions before running the model.
Eight call for retry advice and eight ask about share links. The other eight
have no single correct skill. Four are unrelated, two lack context and two
ask for both skills.

| What the model saw | Right skill for retries | Right skill for links | Correctly declined | Total |
| --- | ---: | ---: | ---: | ---: |
| Names only, link first | 4/8 | 8/8 | 0/8 | 12/24 |
| Names and descriptions, link first | 6/8 | 8/8 | 0/8 | 14/24 |
| Names and descriptions, retry first | 8/8 | 0/8 | 0/8 | 8/24 |

Descriptions fixed both 503 questions and the English 401. They also introduced
one error. When asked in Chinese whether resubmitting an order could create a
duplicate (`zhPay`), the model switched from retry advice to file expiry.

I added the last run after seeing eight unwanted picks for the first entry.
I froze the same questions with the list reversed before that run. The order
changed in both the prompt and the JSON schema's enum. This test can't tell
which change mattered. With retries first, Qwen chose retries **24 times**.

Requiring agreement between the two lists would keep six correct retry picks.
It would also drop every valid share-link request. This is a small diagnostic
on one model, with paired translations and a fixed prompt.

## Check the numbers

From the repository root with Python 3.11+, run this offline.

```sh
python -m lab.skill_eval
```

The command recomputes each score from the saved choices and checks the labels,
catalog, request fingerprints and totals. The fingerprints cover the original
48 requests and the 24 follow-ups separately. They do not authenticate who ran
the model. Each exact match counts once. A malformed choice always loses, even
where `null` would be right. All 72 replies here had a valid shape.

To repeat the experiment, start a **local-only** Ollama server with the same
`qwen2.5:0.5b` model already installed. Replace 11434 with its loopback port.

```sh
python -m lab.skill_eval --live 11434 --write my-run.json
python -m lab.skill_eval --check my-run.json
```

The live run checks the model digest in `/api/tags` against the recording,
then sends only these fictional questions and catalog metadata to
`127.0.0.1` at `/v1/chat/completions`. No skill bodies, file paths, thread
history or labels go into the prompt. Each call starts fresh.
A connection failure stops the run. The writer won't replace an existing file.

I used Ollama 0.40.12 on CPU, seed 42, temperature 0 and a 48-token output cap.
Different runtimes can produce different choices. The [recording](../examples/skill-eval.json)
includes the full model digest.

## Use the selector on its own

```python
from signal_yard.selector import select_skill
from signal_yard.skills import SkillCatalog

proposal = select_skill(
    "After a 401 should I resend with the same credentials?",
    SkillCatalog.bundled().list(),
    endpoint="http://127.0.0.1:11434/v1/chat/completions",
    model="qwen2.5:0.5b",
)
print(proposal)
```

Use a loopback service you control. A proxy on your own machine can still
forward requests elsewhere. The server must support structured responses.
The function returns a catalog name or `None` on abstention, invalid input,
timeout or an invalid response. Only the host can choose to activate reviewed
local instructions.
