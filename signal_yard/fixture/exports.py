"""Expiry rules for the small repository bundled with the replay."""

from datetime import datetime, timedelta

FILE_TTL = timedelta(days=30)  # Export files are deleted after 30 days.
LINK_TTL = timedelta(hours=24)  # Share links expire after 24 hours.


def share_until(created: datetime, shared: datetime) -> datetime:
    return min(created + FILE_TTL, shared + LINK_TTL)
