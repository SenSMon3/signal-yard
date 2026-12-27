# Check a worker race

Use Python 3.11+ from the repository root. The harness runs against a
scripted model on loopback. The HTTPS test also uses the OpenSSL CLI.

~~~sh
python -m unittest discover -s tests -p test_races.py -v
python -m unittest discover -s tests -v
python -m lab.crossing
~~~

For a stale answer, show the order of the user messages, claims, checkpoints
and replies. Include lease deadlines and which message reached the outbox.
Use a controlled clock and a second SQLite connection for lock contention.
Test the path where a new question arrives before the first worker finishes.

Changes to a recorded scenario should include its [browser replay](docs/runs.js).
Run `python -m lab.render` and inspect `git diff -- docs/runs.js`. The tests use
small fixtures. Do not attach a private workspace or live model transcripts.

## Reproduce the night shift

```sh
python -m lab.shift
python -m lab.skill_eval
python -m lab.contenders
```

The first command checks 20 SQLite runs against the browser data. The second
scores an existing recording offline. The third starts real worker processes.
Compare counts across machines, not wall times. If a result changes, inspect
the cause before running `python -m lab.shift --write`. Do not overwrite the
original model recording. [Save a new one](docs/skill-eval.md) for comparisons.

The offline browser tests serve the checked-in files directly. From
`tests/browser`, run `npm ci --ignore-scripts` and `npm test` with Node 24
and Chrome installed. For Python style checks this release uses Ruff 0.17.8.

```sh
ruff check signal_yard lab tests
ruff format --check signal_yard lab tests
```

## Verify an archive

From a clean virtual environment, install `build`, run `python -m build` and
install the resulting wheel in a different environment. Outside the checkout,
run `signal-yard skills link-expiry` and `signal-yard drill --json`. The source
archive includes the fixtures, replay data and tests needed to rerun this page.
