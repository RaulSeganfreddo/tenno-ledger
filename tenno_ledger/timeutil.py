from datetime import datetime, timezone

_RFC3339_FORMATS = (
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%fZ",
)


def utc_now() -> str:
    """Current time as a UTC RFC 3339 string ending in Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_utc_timestamp(value: str) -> bool:
    """Whether value is a UTC RFC 3339 timestamp string.

    The designator must be an uppercase literal Z; strptime would accept
    other trailing characters, so the shape is checked explicitly first.
    """
    if not value or not value.endswith("Z"):
        return False
    for fmt in _RFC3339_FORMATS:
        try:
            datetime.strptime(value, fmt)
        except ValueError:
            continue
        return True
    return False
