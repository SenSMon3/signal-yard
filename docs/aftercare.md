# Screening returns for Triage Desk

[简体中文](aftercare.zh-CN.md) · [Install the two services together](https://github.com/SenSMon3/triage-desk) · [Try a store order](https://sensmon3.github.io/triage-desk/returns/?lang=en&view=shop) · [Watch the installed app](https://sensmon3.github.io/demos/?lang=en&film=shop)

A buyer asks to return a bag on day 14. The shop allows 14 days. Signal Yard checks the date, cites the policy and suggests a reply. If the buyer says the zipper broke, the same order goes to a person for a fault check.

Only staff can read the assessment and the suggested reply. Staff decide whether to accept the return. Regular orders use a manual receipt after payment. In the [Vendure sandbox](https://github.com/SenSMon3/triage-desk/blob/main/deploy/README.md#vendure-sandbox), the desk checks the return label, requires inspection and looks up the test payment. Signal Yard receives neither the shop login nor the buyer code.

The sandbox runs this worker with its local rules. It ignores model environment variables. The [browser walkthrough](https://sensmon3.github.io/triage-desk/returns/?lang=en&view=shop) uses an exported copy of those rules and sample orders. No worker runs on GitHub Pages.

## Run a separate worker

The Triage Desk distribution already starts a worker. Use the following steps only when running the two processes separately. Start the desk with returns enabled and give this process its `AFTERCARE_WORKER_TOKEN` through the environment. Keep the staff key on the desk.

Use Python 3.11 or later. From a checkout, run the following commands after setting the worker key.

~~~sh
python -m pip install .
export AFTERCARE_DESK_URL=http://127.0.0.1:8313
export AFTERCARE_DATA_DIR="$HOME/.yard-returns"
export AFTERCARE_POLICY="$PWD/signal_yard/handbook/returns.md"
python -m signal_yard.aftercare --check
python -m signal_yard.aftercare --once
~~~

`--check` opens the local SQLite file and tests the policy parser offline. It cannot tell whether the desk will accept the key. `--once` claims at most one job. Run `python -m signal_yard.aftercare` to keep polling. The default idle interval is one second. Set `--poll 3` for three seconds.

Use an HTTPS origin for a remote desk. HTTP is limited to loopback. Omit `/api`, query strings and credentials from the URL. The client posts directly and does not follow redirects.

## Set the return window

The [shipped example](../signal_yard/handbook/returns.md) is also the default when `AFTERCARE_POLICY` is unset. For a real installation, keep a separate UTF-8 file on a stable path. For example, a 30-day policy looks like this.

~~~text
# Returns

Returns accepted within 30 days of delivery.
~~~

Change just the number, from 1 through 3650. The [isolated reader](../signal_yard/_worker.py) accepts this one sentence, an optional `# Returns` heading and blank lines. Use a regular `.md` or `.txt` file without links. A second rule, an unsupported format or an unreadable file fails the check. The worker reports the failure to the desk, which limits retries and leaves unresolved cases for staff.

Triage Desk freezes the number of calendar days since delivery when the buyer applies. An overnight backlog cannot push a timely request past its deadline. The worker reads the policy at screening time. Keep the applicable policy stable while processing outstanding cases.

| Request | Worker response |
| --- | --- |
| Returnable item, ordinary change of mind, submitted on the last day | Recommend approval, pending staff review |
| Outside the window or excluded from ordinary returns | Ask staff to check exceptions |
| Damage, wrong shipment, unclear request or conflicting note | Ask staff to investigate |
| “Marked as delivered but it's not here.” | Check the outbound tracking number and proof of delivery before arranging a return |
| “I never got my refund.” | Check the original payment and the provider's refund record before issuing another refund |

The last two examples trigger local checks even when the buyer picks *Changed my mind*. A delivery date still determines the policy window. It can't tell staff who accepted the parcel or whether a refund has reached the buyer's account.

`eligible` describes timing alone. A defective item on day three can have `eligible: true` and `decision: MANUAL_REVIEW`.

## Optional note classification

The default path runs locally. It uses the selected reason and a short list of English and Chinese warning signs. To let a provider classify remaining notes, set **both** `AFTERCARE_MODEL_URL` (the full Chat Completions endpoint) and `AFTERCARE_MODEL` (model name). If the provider requires a key, use a separate `AFTERCARE_MODEL_KEY`.

This sends the buyer’s free-text note to the configured provider. Notes can contain personal information. The request includes instructions and four fixed examples. The worker does not add order identifiers, item details, policy files or desk credentials. Leave these settings unset if the note must stay on the desk host.

The [classifier](../signal_yard/_return_intake.py) accepts one label and a short quote found in the note. A matching quote can still support the wrong label. A model flag can move a routine request to review. It cannot override the order record, clear an exception, change the deadline or write a reply. Invalid or unavailable completions fall back to local rules. `source` tracks which path supplied the label.

In a local test with Qwen2.5 0.5B, the note “The plug started smoking seconds after I plugged it in.” came back as a wrong shipment. The [regression test](../tests/test_aftercare.py) now checks that words such as *smoking* or *冒烟* take precedence over the selected reason and bypass the model. These checks cover a short list of phrases. Staff should still read the original message and any further replies.

## Recover after an interruption

| Worker output | What happened |
| --- | --- |
| `idle` | No job is available. |
| `completed` | The desk acknowledged the assessment. Staff can now review it. |
| `stale` | The desk rejected the lease. Check for cancellation, manual takeover or reassignment. |
| `failed` | The desk received a failure report. Run `--check` and inspect the worker directory. |

A [scoped claim](../signal_yard/runtime.py) limits each local worker to the desk job it holds. After a crash, the desk can reissue a job once the lease expires. The worker can resume its checkpoint or reuse its completed assessment with the new lease. If the acknowledgement goes missing, it resends the same payload once. A conflicting lease ends the attempt.

Keep `aftercare.sqlite` on a private local volume. It stores fingerprints, routing flags, policy excerpts, drafts and tool history. Raw notes and lease values are excluded from these records. The file grows with use. To rotate it, drain the desk’s pending jobs, stop all workers, archive the worker data directory and start with an empty one. Keep the desk’s order and case database in place. Moving the policy to a different directory requires a fresh worker database because each workspace is bound to its original path.

[Regression tests](../tests/test_aftercare.py) cover a worker that stops after checkpointing, a dropped acknowledgement and a buyer who cancels and reapplies.
