"""Interpret one trusted provider's wait hint. Never guess a delay from the body."""

import math
import re
import time
from collections.abc import Sequence
from datetime import UTC
from email.utils import format_datetime, parsedate_to_datetime


def retry_delay(headers: Sequence[str], *, now: float | None = None) -> int | None:
    """Accept one delay in seconds or an IMF-fixdate. Wait at least one second.

    Zero and already-past timestamps get a one-second floor to prevent a hot loop.
    The store, not this parser, checks the absolute deadline and retry count.
    """
    if isinstance(headers, (str, bytes)) or len(headers) != 1 or type(headers[0]) is not str:
        return None
    raw = headers[0].strip(" \t")
    if re.fullmatch(r"[0-9]{1,10}", raw):
        return max(1, int(raw))
    if len(raw) != 29 or not raw.isascii() or not raw.endswith(" GMT"):
        return None
    current = time.time() if now is None else now
    if type(current) not in (int, float) or not math.isfinite(current):
        raise ValueError("Expected a finite UTC timestamp")
    try:
        instant = parsedate_to_datetime(raw)
        if instant.tzinfo != UTC or format_datetime(instant, usegmt=True) != raw:
            return None
        return max(1, math.ceil(instant.timestamp() - current))
    except (ValueError, OSError, OverflowError, TypeError):
        return None
