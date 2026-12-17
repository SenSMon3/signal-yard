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
