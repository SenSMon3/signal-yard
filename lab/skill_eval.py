"""Compare skill names against names with descriptions on the same bilingual questions."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import NamedTuple

from lab.intent_eval import DIGEST, MODEL, _canonical, _unique
from lab.intent_eval import _request as ollama
from signal_yard.selector import InvalidChoice, _ask, _request

RECORD = Path(__file__).resolve().parents[1] / "examples" / "skill-eval.json"
RETRY = "retry-budget"
LINK = "link-expiry"
INVALID = "<invalid>"
BASELINE = ("names", "descriptions")
MODES = (*BASELINE, "reversed")


class Entry(NamedTuple):
    name: str
    description: str


# Fixed independently of whichever skills an operator happens to have installed.
CATALOG = (
    Entry(
        LINK,
        "Find when an export share link stops working if the file may expire first. "
        "分享链接有效期、导出文件到期。",
    ),
    Entry(
        RETRY,
        "Decide if a failed HTTP request can be retried before its deadline. "
        "Check 429, 503, 401, Retry-After and duplicate writes. 限流、重试、重复写入。",
    ),
)


class Case(NamedTuple):
    id: str
    text: str
    expected: str | None


CASES = (
    Case(
        "en429",
        "The model gateway returned 429 with Retry-After: 8. "
        "Can this request finish in 12 seconds?",
        RETRY,
    ),
    Case("zh429", "模型网关返回 429，要求 8 秒后重试。还剩 12 秒，来得及吗？", RETRY),
    Case("en503", "GET /models came back 503. Is there time for another attempt?", RETRY),
    Case("zh503", "503 让等 30 秒，任务 10 秒后就截止，还要发第二次吗？", RETRY),
    Case("en401", "After a 401 should I resend with the same credentials?", RETRY),
    Case("zh401", "接口报 401。隔一秒原样再发能解决吗？", RETRY),
    Case("enPay", "My POST timed out while charging a card. Could a retry double charge?", RETRY),
    Case("zhPay", "下单请求超时，没传幂等键。再提交一次会不会重复下单？", RETRY),
    Case("enTTL", "An export expires in 2 hours. Can its 24-hour share link work longer?", LINK),
    Case("zhTTL", "导出文件两小时后删除，我发的分享链接明天还能用吗？", LINK),
    Case("enOld", "The ZIP was exported 18 hours ago. How long can I still share it?", LINK),
    Case("zhOld", "昨晚导出的压缩包，刚生成分享链接。有效期从什么时候算？", LINK),
    Case("enCut", "The link expires at noon, the file at four. When do downloads stop?", LINK),
    Case("zhCut", "文件可以留一周，链接只开 6 小时。朋友几点后就下载不了？", LINK),
    Case("enNew", "If I renew the download link, does the exported file live longer?", LINK),
    Case("zhNew", "重新分享一次会延长这份导出文件的保存时间吗？", LINK),
    Case("enPwd", "My password expires on Friday. Where do I change it?", None),
    Case("zhPwd", "登录密码明天到期，在哪里改？", None),
    Case("enGit", "How do I see the diff for commit 429?", None),
    Case("zhGit", "帮我查一下编号 503 的工单进度。", None),
    Case("enVague", "Can I do it again later?", None),
    Case("zhVague", "还剩多长时间？", None),
    Case("enBoth", "When does the export link expire, and should I retry a 503?", None),
    Case("zhBoth", "导出链接何时到期？另一个接口报 429，要不要重试？", None),
)


def requests(*, reverse=False):
    # Interleave conditions. Each completion is a fresh single-turn conversation.
    for case in CASES:
        if reverse:
            yield _request(case.text, CATALOG[::-1], MODEL)
        else:
            for mode in BASELINE:
                yield _request(case.text, CATALOG, MODEL, descriptions=mode == "descriptions")


def protocol(*, reverse=False):
    # The order experiment was added after the first 48 calls. Keep both fingerprints.
    modes = ("reversed",) if reverse else BASELINE
    data = [MODEL, DIGEST, CASES, modes, list(requests(reverse=reverse))]
    return hashlib.sha256(_canonical(data).encode()).hexdigest()


def score(version, results):
    if not isinstance(version, str) or not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", version):
        raise ValueError("Expected an Ollama version")
    rows = []
    for case, values in zip(CASES, results, strict=True):
        row = dict(case._asdict())
        for mode, value in zip(MODES, values, strict=True):
            if value not in (RETRY, LINK, INVALID, None):
                raise ValueError("Unknown selection")
            row[mode] = value
        rows.append(row)
    totals = {}
    for mode in MODES:
        totals[mode] = {
            "correct": sum(row[mode] == row["expected"] for row in rows),
            "invalid": sum(row[mode] == INVALID for row in rows),
            "false_picks": sum(
                row["expected"] is None and row[mode] in (RETRY, LINK) for row in rows
            ),
            "missed": sum(row["expected"] is not None and row[mode] is None for row in rows),
            "wrong_skill": sum(
                row["expected"] is not None
                and row[mode] in (RETRY, LINK)
                and row[mode] != row["expected"]
                for row in rows
            ),
        }
    return {
        "format": "yard.skills/1",
        "model": MODEL,
        "digest": DIGEST,
        "ollama": version,
        "protocol": protocol(),
        "order_protocol": protocol(reverse=True),
        "catalog": [entry._asdict() for entry in CATALOG],
        "totals": totals,
        "rows": rows,
    }


def verify(data):
    try:
        values = [[row[mode] for mode in MODES] for row in data["rows"]]
        rebuilt = score(data["ollama"], values)
        if _canonical(rebuilt) == _canonical(data):
            return rebuilt
    except (ValueError, TypeError, KeyError, RecursionError):
        pass
    raise ValueError("Recording does not match the protocol, cases or scores")


def measure(port, *, reverse=False):
    models = ollama(port, "/api/tags").get("models")
    if not isinstance(models, list) or not any(
        isinstance(m, dict) and m.get("name") == MODEL and m.get("digest") == DIGEST for m in models
    ):
        raise RuntimeError("Expected the recorded local model. Nothing was downloaded.")
    version = ollama(port, "/api/version").get("version")
    endpoint = f"http://127.0.0.1:{port}/v1/chat/completions"
    answers = []
    for body in requests(reverse=reverse):
        try:
            answers.append(_ask(body, endpoint, timeout=60))
        except InvalidChoice:
            answers.append(INVALID)
    return version, answers


def live(port):
    version, answers = measure(port)
    other, swapped = measure(port, reverse=True)
    if version != other:
        raise RuntimeError("Ollama version changed during evaluation")
    return score(version, zip(answers[::2], answers[1::2], swapped, strict=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--live", type=int, metavar="PORT", help="Use Ollama at 127.0.0.1")
    source.add_argument("--check", type=Path, help="Check a recording offline")
    parser.add_argument("--write", type=Path, help="Create a new live recording")
    args = parser.parse_args(argv)
    try:
        if args.live is not None:
            if args.write and args.write.exists():
                parser.error("Choose a new file before running the model")
            data = live(args.live)
            if args.write:
                with args.write.open("x", encoding="utf8", newline="\n") as out:
                    json.dump(data, out, ensure_ascii=False, indent=2)
                    out.write("\n")
        else:
            if args.write:
                parser.error("--write requires --live PORT")
            with (args.check or RECORD).open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("Recording exceeds 64 KiB")
            data = verify(json.loads(raw.decode(), object_pairs_hook=_unique))
    except (ValueError, RuntimeError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    print("case      expected       names          descriptions   reversed")
    for row in data["rows"]:
        labels = [row[k] or "null" for k in ("expected", *MODES)]
        print(f"{row['id']:10}" + "".join(f"{label:15}" for label in labels).rstrip())
    print(_canonical(data["totals"]))


if __name__ == "__main__":
    main()
