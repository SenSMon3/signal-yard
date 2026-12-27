"""Export the scheduler traces and verified expiry rules for the static demo."""

import json
from pathlib import Path

from lab.deadline import recorded_rules
from signal_yard.replay import SCENARIOS, THREADS, replay

TARGET = Path(__file__).resolve().parents[1] / "docs" / "runs.js"


def pair(en: str, zh: str) -> dict:
    return {"en": en, "zh": zh}


TITLES = {
    "redirect": pair("A late answer", "迟到的回答"),
    "recovery": pair("Worker crash", "进程中断"),
    "clarify": pair("Ask first", "等一句补充"),
}
SUMMARIES = {
    "redirect": pair(
        "A follow-up changes the question while the old answer is in flight.",
        "用户改口时，第一版答案已经算完了。",
    ),
    "recovery": pair(
        "One worker stops after a search. Its replacement starts with the saved result.",
        "刚搜到结果，进程就退出了。接手后还得重搜吗？",
    ),
    "clarify": pair(
        "One thread needs more context. The other can finish in the meantime.",
        "一个问题没说清楚，另一个能先回答吗？",
    ),
}
OUTPUT = {
    "ATTEMPTS": pair("Three attempts, including the first.", "算上首次投递，最多 3 次。"),
    "FILE_TTL": pair("Export files last 30 days.", "导出文件保留 30 天。"),
    "LINK_TTL": pair("Share links last up to 24 hours.", "分享链接最多能用 24 小时。"),
    "QUESTION": pair("Which phrase should I look up?", "你想查的是哪一项？"),
}


def readable(message: dict) -> dict:
    if message["state"] == "waiting":
        return OUTPUT["QUESTION"]
    return OUTPUT[message["text"].split(" = ")[0]]


def describe(scenario: str, frame: dict) -> tuple[dict, dict]:
    lane, event = frame["lane"], frame["event"]
    kind = event["kind"]
    worker = event["details"].get("worker", "")
    ref = "#" + event["thread"].split("#")[-1]
    if kind == "open":
        question = pair("When do exported files expire?", "导出的文件能保留多久？")
        if lane == "B":
            question = pair("How many times can a webhook be sent?", "Webhook 最多投递几次？")
        elif scenario == "clarify":
            question = pair("How long?", "能留多久？")
        return pair(f"{ref} arrives", f"收到 {ref}"), question
    if kind == "claim":
        if event["details"]["recovered"]:
            return pair(f"{worker} takes over", f"{worker} 接手"), pair(
                "The search is already in SQLite. Read the matching lines next.",
                "SQLite 里有上次的搜索结果，接着读对应的代码行。",
            )
        return pair(f"{worker} picks up {ref}", f"{worker} 领取 {ref}"), pair(
            f"Only {ref} and its own history enter this session.",
            f"这个工作进程只读 {ref} 的会话记录。",
        )
    if kind == "checkpoint":
        ref = frame["evidence"]
        file = f"{ref['path']}:{ref['line']}"
        if event["details"]["tool"] == "search":
            return pair("Search saved", "已保存搜索结果"), pair(
                f"{worker} found a match at {file}. This step can survive a restart.",
                f"{worker} 找到 {file}，重启后仍能读到这一步。",
            )
        return pair("Read the source", "核对原文"), pair(
            f"{worker} reads {file}. The quoted line will be checked again before delivery.",
            f"{worker} 读到 {file}，发出前还会再核对一次。",
        )
    if kind == "reply":
        return pair(f"{ref} gets a follow-up", f"{ref} 收到补充"), pair(
            "I meant share links, not the exported file.", "我问的是分享链接，文件本身不用查了。"
        )
    if kind == "waiting":
        return pair(f"{ref} needs a detail", f"{ref} 等待补充"), pair(
            "Ask what to look up and release the worker slot.",
            "先问清查什么，把工作位让给其他任务。",
        )
    if kind == "done":
        return pair(f"Reply to {ref}", f"回复 {ref}"), readable(frame["deliveries"][-1])
    if kind == "expired":
        return pair(f"{worker} stops responding", f"{worker} 失去响应"), pair(
            "Its lease has expired. Another worker can claim the same revision.",
            "租约到期，其他进程可以接手同一版任务。",
        )
    if kind == "stale":
        return pair("Old answer blocked", "旧答案被拦下"), pair(
            "The 30-day answer belongs to the old question. Only the 24-hour reply reached #42.",
            "30 天是文件的保留期。#42 只收到链接最多能用 24 小时的回答。",
        )
    raise ValueError(kind)


def render(scenario: str) -> dict:
    data = replay(scenario)
    frames = []
    for index, f in enumerate(data["frames"], 1):
        e = f["event"]
        caption, detail = describe(scenario, f)
        deliveries = [
            {
                "lane": next(k for k, v in THREADS.items() if v == message["thread"]),
                "rev": message["rev"],
                "kind": message["state"],
                "text": readable(message),
            }
            for message in f["deliveries"]
        ]
        frames.append(
            {
                "seq": index,
                "eventSeq": e["seq"],
                "at": e["at"],
                "kind": e["kind"],
                "lane": f["lane"],
                "rev": e["rev"],
                "token": e["token"],
                "worker": e["details"].get("worker", ""),
                "caption": caption,
                "detail": detail,
                "tool": e["details"].get("tool", ""),
                "evidence": f["evidence"],
                "lanes": f["lanes"],
                "deliveries": deliveries,
            }
        )
    return {
        "id": scenario,
        "title": TITLES[scenario],
        "summary": SUMMARIES[scenario],
        "frames": frames,
    }


def javascript() -> str:
    data = [render(scenario) for scenario in SCENARIOS]
    return (
        "// Generated by python -m lab.render\nwindow.YARD_RUNS = "
        + json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        + ";\nwindow.YARD_DEADLINE = "
        + json.dumps(recorded_rules(), ensure_ascii=False, indent=2, allow_nan=False)
        + ";\n"
    )


if __name__ == "__main__":
    TARGET.write_bytes(javascript().encode("utf8"))
