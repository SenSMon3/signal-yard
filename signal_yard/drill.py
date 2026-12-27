"""One worker, two tickets and an HTTP 429. No wall-clock sleep or remote API."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from .model import ChatPolicy
from .router import Router
from .runtime import Harness
from .skills import SkillCatalog
from .store import Store
from .tracing import Trace

A, B = "A17", "B04"
FIXTURE = Path(__file__).with_name("fixture")


@contextmanager
def _provider(first: int, delay: int, repeat: bool, revision: str):
    """Serve a deterministic Chat Completions script on an OS-assigned local port."""
    statuses = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions" or self.headers.get("Authorization"):
                self.send_error(400)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 64 * 1024:
                    raise ValueError
                payload = json.loads(self.rfile.read(size))
                context = json.loads(payload["messages"][-1]["content"])
                skill = context["skill"]
                if (
                    skill["name"] != "link-expiry"
                    or skill["revision"] != revision
                    or not skill["instructions"]
                ):
                    raise ValueError
            except (KeyError, ValueError, IndexError, TypeError):
                self.send_error(400)
                return
            status = first if not statuses or repeat else 200
            statuses.append(status)
            action = {"tool": "deadline", "args": {}}
            data = (
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": json.dumps(action)},
                            "finish_reason": "stop",
                        }
                    ]
                }
                if status == 200
                else {"error": "fixture"}
            )
            body = json.dumps(data).encode("utf8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if status != 200:
                # Even the 401 sends this header. A client must still stop.
                self.send_header("Retry-After", str(delay))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", statuses
        finally:
            server.shutdown()
            thread.join(timeout=4)


def run(
    budget: int = 12,
    after: int = 8,
    status: int = 429,
    event: str = "restart",
    *,
    lang: str = "en",
    trace: Trace | None = None,
) -> dict:
    """Drive real SQLite and loopback HTTP with one injected business clock.

    The two jobs have different trusted hosts. B is local. A may call a model.
    Claim order is checked before each run so a regression cannot swap policies.
    """
    if any(type(value) is not int or not 1 <= value <= 3600 for value in (after, budget)):
        raise ValueError("Use whole seconds between 1 and 3600")
    if type(status) is not int or status not in (429, 503, 401):
        raise ValueError("Choose 429, 503 or 401")
    if event not in ("restart", "cancel", "late", "repeat") or lang not in ("en", "zh"):
        raise ValueError("Unknown drill option")
    if trace is None:
        return _drive(budget, after, status, event, lang, None)
    with trace.span("harness.drill", retry_window_s=budget) as metrics:
        result = _drive(budget, after, status, event, lang, trace)
        metrics.update(calls=len(result["calls"]), answers=len(result["answers"]))
        return result


def _drive(budget: int, after: int, status: int, event: str, lang: str, trace: Trace | None):
    clock = 0

    def now():
        return clock

    catalog = SkillCatalog.bundled()
    skill = catalog.activate("link-expiry")
    question = (
        "文件还剩 6 小时，分享链接能用多久？"
        if lang == "zh"
        else "When does a link expire if the file has only 6 hours left?"
    )
    with (
        TemporaryDirectory(prefix="yard-drill-") as folder,
        _provider(status, after, event == "repeat", skill.revision) as (endpoint, calls),
    ):
        database = Path(folder) / "yard.db"
        intake = Router(Store(database), clock=now)
        intake.submit("open", A, question, actor="jo", event_id="open-a")

        def gateway():
            # Recreate all worker state on takeover, including the model client.
            selected = SkillCatalog.bundled().activate(skill.name, revision=skill.revision)
            policy = ChatPolicy(
                endpoint, "recorded", timeout=4, honor_retry_after=True, skill=selected, trace=trace
            )
            return Harness(
                Store(database),
                FIXTURE,
                policy=policy,
                clock=now,
                ttl=30,
                max_attempts=1,
                retry_window=budget,
                max_retries=1,
                trace=trace,
            )

        def work(harness, worker, ticket):
            session = harness.claim(worker)
            if session is None or session.lease.thread != ticket:
                raise ValueError("Unexpected claim order in the rate-limit drill")
            return session.run()

        first = work(gateway(), "east", A)
        # Release the only slot. This second task never calls the gateway.
        clock = min(1, after / 2)
        intake.submit(
            "open", B, "How many attempts do webhooks get?", actor="li", event_id="open-b"
        )
        local = Harness(Store(database), FIXTURE, clock=now, trace=trace)
        if work(local, "east", B).state != "done" or local.claim("early") is not None:
            raise ValueError("Expected one local answer and no early retry")

        if first.state == "deferred":
            if event == "cancel":
                clock = min(3, after * 0.75)
                intake.submit("cancel", A, "", actor="jo", event_id="cancel-a")
            clock = budget if event == "late" else after
            replacement = gateway()
            if event in ("cancel", "late"):
                if replacement.claim("west") is not None:
                    raise ValueError("A cancelled or expired ticket was picked up")
            else:
                work(replacement, "west", A)

        store = Store(database)
        states = {row["thread"]: row["state"] for row in store.threads()}
        outbox = store.outbox()
        answers = [row for row in outbox if row["state"] == "done"]
        local_entry = next((row for row in answers if row["thread"] == B), None)
        if local_entry is None:
            raise ValueError("The local lookup did not reach the outbox")
        entry = next((row for row in outbox if row["thread"] == A), None)
        events = store.events()
        deferrals = [e["details"] for e in events if e["kind"] == "deferred"]
        receipt = store.retry_status(A)
        return {
            "budget": budget,
            "after": after,
            "status": status,
            "event": event,
            "first": first.state,
            "state": states[A],
            "calls": list(calls),
            "skill": skill.name,
            "revision": skill.revision,
            "wake": deferrals[0]["retry_at"] if deferrals else None,
            "deadline": receipt["deadline"],
            "reason": entry["details"].get("reason") if entry else None,
            "answer": entry["text"] if states[A] == "done" else None,
            "answers": [row["thread"] for row in answers],
            "local_citations": local_entry["details"]["citations"],
            "citations": entry["details"].get("citations", []) if entry else [],
            "events": [
                [e["at"], e["thread"], e["kind"], e["token"]]
                for e in events
                if e["kind"] != "renew"
            ],
        }


def describe(row: dict, lang: str) -> str:
    def t(en, zh):
        return zh if lang == "zh" else en

    first = (
        t("Budget", "总时限")
        + f" {row['budget']}s   HTTP {row['status']}   Retry-After {row['after']}s"
    )
    words = {
        "open": "收到",
        "claim": "领取",
        "deferred": "已放回队列",
        "failed": "停止",
        "done": "发出答复",
        "checkpoint": "保存检查结果",
        "cancel": "撤销",
    }
    events = [
        f"{at:>5g}s   {ticket}   {t(kind, words.get(kind, kind))}"
        for at, ticket, kind, _ in row["events"]
        if kind != "checkpoint"
    ]
    summary = t("Completed answers", "成功答复") + "   " + ", ".join(row["answers"])
    outcome = row["answer"] or {
        "deadline": t("The retry would miss the deadline.", "重试赶不上截止时间。"),
        "retry_limit": t("No retries left.", "重试次数已用完。"),
        "model_error": t("The provider refused the request.", "服务端拒绝了请求。"),
    }.get(row["reason"], t("The user cancelled.", "用户已撤销。"))
    return "\n".join([first, *events, summary, "A17   " + outcome])
