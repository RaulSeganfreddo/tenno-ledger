import re
from datetime import datetime, timezone

_RFC3339_SHAPE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z"
)
_RFC3339_FORMATS = (
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%fZ",
)


def utc_now() -> str:
    """Current time as a UTC RFC 3339 string ending in Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_utc_timestamp(value: str) -> bool:
    """Whether value is a UTC RFC 3339 timestamp string.

    The shape is checked first, because strptime also accepts fields
    without padding and digits of other scripts.
    """
    if _RFC3339_SHAPE.fullmatch(value) is None:
        return False
    for fmt in _RFC3339_FORMATS:
        try:
            datetime.strptime(value, fmt)
        except ValueError:
            continue
        return True
    return False
