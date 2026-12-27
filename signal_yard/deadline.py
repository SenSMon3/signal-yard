"""Resolve explicit file lifetimes against both bounds of a verified Python rule."""

import re

from .workspace import ToolError, Workspace

_SECONDS = {
    "days": 86400,
    "day": 86400,
    "d": 86400,
    "天": 86400,
    "hours": 3600,
    "hour": 3600,
    "hrs": 3600,
    "hr": 3600,
    "h": 3600,
    "小时": 3600,
    "minutes": 60,
    "minute": 60,
    "mins": 60,
    "min": 60,
    "分钟": 60,
    "seconds": 1,
    "second": 1,
    "s": 1,
    "秒": 1,
}
_DURATION = re.compile(
    r"(?<![0-9a-z.+\-])([0-9]{1,9})\s*(" + "|".join(_SECONDS) + r")(?![a-z])", re.IGNORECASE
)
_REMAINING = re.compile(
    r"\b(left|remaining|remains?|until|before|expires? in)\b|还?剩|还有(?!效)|后过期", re.IGNORECASE
)
_AGE = re.compile(r"\b(old|ago|age)\b|已(?:经)?(?:创建|保存|存放)|之前|小时前", re.IGNORECASE)
_LINK = re.compile(r"\blinks?\b|\burls?\b|链接|网址", re.IGNORECASE)
_FILE = re.compile(r"\b(files?|exports?|uploads?)\b|文件|导出", re.IGNORECASE)
_INEXACT = re.compile(
    r"[<>~≈≤≥±]|不到|不满|不超过|少于|多于|超过|左右|上下|至少|至多|最多|不足|大概|约|差不多|将近|以内|半"
    r"|以上|以下|\b(?:less than|more than|fewer than|at least|at most|approximately|approx|roughly"
    r"|around|nearly|almost|under|over|within|half|or so|up to|or less|or more)\b"
    r"|(?<!what )(?<!how )\babout\s+\d",
    re.IGNORECASE,
)
_AFTER_TIME = re.compile(
    r"\s*(?:(?:left|remaining)\s+)?(?:on|for|before|until)\s+"
    r"(?:(?:my|the|a|this|an)\s+)?(?:(?:share|download|exported)\s+)?"
    r"(?P<object>file|export|link|url)\b",
    re.IGNORECASE,
)
_PATH = re.compile(r"`([^`\n]+\.\w+)`")


def _is_file_time(text: str, follow_up: bool) -> bool:
    """Do not read a link's age or an interval as the file's remaining time."""
    if (
        _INEXACT.search(text)
        or len(re.findall(r"[0-9]+", text)) != 1
        or re.search(r"[-+]\s*[0-9]", text)
    ):
        return False
    match = _DURATION.search(text)
    prefix, suffix = text[: match.start()], text[match.end() :]
    owner = _AFTER_TIME.match(suffix)
    if owner:
        return bool(_FILE.fullmatch(owner["object"]))
    if not _FILE.search(prefix):
        return follow_up and not _LINK.search(text)
    file_pos = max(word.start() for word in _FILE.finditer(prefix))
    return not _LINK.search(prefix[file_pos:])


def request(messages: list[dict]) -> dict | None:
    """Keep the user's input distinct from repository data and model actions."""
    question = messages[-1]["text"]
    files = _PATH.findall(question)
    text = _PATH.sub("", question)
    previous = {}
    if len(messages) > 1 and messages[-2]["role"] == "assistant":
        previous = messages[-2].get("details", {}).get("deadline", {})
    if previous.get("reason") == "multiple_rules" and question.strip() in previous.get(
        "candidates", ()
    ):
        files, text = [question.strip()], ""
    durations = _DURATION.findall(text)
    conditional = (
        _LINK.search(text)
        and _FILE.search(text)
        and (
            durations
            or _REMAINING.search(text)
            or _AGE.search(text)
            or re.search(
                r"\b(if|when|before|while)\b|如果|假如|只剩|还剩|先过期", text, re.IGNORECASE
            )
        )
    )
    follow_up = previous and (
        (len(files) == 1 and not _LINK.search(text) and len(text.strip()) < 32)
        or durations
        and (
            _FILE.search(text)
            or re.match(
                r"^\s*(?:what if|what about|how about|it\b|only|剩|还剩|那|如果|[0-9])",
                text,
                re.IGNORECASE,
            )
        )
    )
    if not conditional and not follow_up:
        return None

    neutral = not text.strip() or re.fullmatch(r"\s*\d+\s*(?:h|d|s|min)?\s*", text, re.IGNORECASE)
    zh = bool(re.search(r"[\u3400-\u9fff]", text)) or bool(neutral and previous.get("zh"))
    result = {"zh": zh}
    if len(files) > 1:
        return {**result, "reason": "ambiguous_path"}
    if files:
        result["path"] = files[0]
    elif follow_up and not conditional and "path" in previous:
        result["path"] = previous["path"]

    if follow_up and not durations and "input_seconds" in previous:
        result.update(basis=previous["basis"], input_seconds=previous["input_seconds"])
    elif len(durations) == 1 and _is_file_time(text, bool(follow_up)):
        value, unit = durations[0]
        age, left = bool(_AGE.search(text)), bool(_REMAINING.search(text))
        if age != left or (not age and follow_up and _DURATION.fullmatch(text.strip())):
            result.update(
                basis="age" if age else "remaining",
                input_seconds=int(value) * _SECONDS[unit.lower()],
            )
    return result


def inspect(workspace: Workspace, messages: list[dict]) -> dict:
    prompt = request(messages) or {}
    try:
        return workspace.run("deadline", {"path": prompt["path"]} if "path" in prompt else {})
    except ToolError:
        return {"reason": "unavailable"}


def _duration(seconds: int, zh: bool) -> str:
    for size, en, cn in ((3600, "hour", "小时"), (60, "minute", "分钟"), (1, "second", "秒")):
        count, rem = divmod(seconds, size)
        if rem == 0:
            return f"{count} {cn if zh else en + ('s' if count != 1 else '')}"


def resolve(messages: list[dict], observation: dict) -> tuple[dict, dict]:
    """Only the user can supply the lifetime. Time limits come from inspected source."""
    evidence = request(messages) or {}
    zh = evidence.get("zh", False)

    def ask(reason, en, cn):
        evidence["reason"] = reason
        return {"tool": "ask", "args": {"question": cn if zh else en}}, evidence

    if evidence.get("reason") == "ambiguous_path":
        return ask("ambiguous_path", "Which Python file should I use?", "以哪个 Python 文件为准？")
    if "input_seconds" not in evidence:
        return ask(
            "missing_time",
            "How much time is left on the file? Give one duration, such as 8 hours left.",
            "文件还剩多久过期？请只给一个时长，比如“还剩 8 小时”。",
        )
    if observation.get("reason") == "multiple_rules":
        evidence["candidates"] = observation["paths"][:3]
        choices = " / ".join(f"`{name}`" for name in observation["paths"][:3])
        return ask(
            "multiple_rules",
            f"Several expiry rules match. Which file applies? {choices}",
            f"找到多份过期规则。以哪个文件为准？{choices}",
        )
    if "citations" not in observation:
        return ask(
            observation.get("reason", "unavailable"),
            "I couldn't verify both limits. Which Python file defines the earlier deadline?",
            "没能核对两个期限。哪个 Python 文件规定了取较早的时间？",
        )

    total, cap = observation["file_ttl"], observation["link_ttl"]
    value = evidence["input_seconds"]
    remaining = max(0, total - value) if evidence["basis"] == "age" else value
    if remaining > total:
        return ask(
            "outside_ttl",
            f"The file lasts {_duration(total, zh)} in this rule. How much time is left?",
            f"按这条规则，文件最多保留 {_duration(total, zh)}。现在还剩多久？",
        )
    valid = min(remaining, cap)
    limit = "file" if remaining < cap else "link" if cap < remaining else "both"
    evidence.update(
        file_ttl=total,
        link_ttl=cap,
        remaining_seconds=remaining,
        valid_seconds=valid,
        limit=limit,
    )
    lifetime = _duration(valid, zh)
    if valid == 0:
        reply = (
            "文件已过期，链接不可用。" if zh else "The file has expired. The link cannot be used."
        )
    elif zh:
        reason = {"file": "文件先过期", "link": "链接先过期", "both": "文件和链接同时过期"}[limit]
        reply = f"链接还能用 {lifetime}。{reason}。"
    else:
        reason = {
            "file": "The file expires first.",
            "link": "The link expires first.",
            "both": "Both expire together.",
        }[limit]
        reply = f"The link works for {lifetime}. {reason}"
    return {
        "tool": "answer",
        "args": {"text": reply, "citations": observation["citations"]},
    }, evidence
