class JsonShapeError(ValueError):
    """A JSON payload does not match the expected field shape."""


def require_object(payload, field: str, ctx: str) -> dict:
    value = payload.get(field)
    if not isinstance(value, dict):
        raise JsonShapeError(f"{ctx}.{field} must be an object, got {value!r}")
    return value


def require_list(payload, field: str, ctx: str) -> list:
    value = payload.get(field)
    if not isinstance(value, list):
        raise JsonShapeError(f"{ctx}.{field} must be a list, got {value!r}")
    return value


def require_str(payload, field: str, ctx: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise JsonShapeError(f"{ctx}.{field} must be a non-empty string, got {value!r}")
    return value


def optional_str(payload, field: str, ctx: str) -> str | None:
    value = payload.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise JsonShapeError(f"{ctx}.{field} must be a string or null, got {value!r}")
    return value


def require_int(payload, field: str, ctx: str, *, minimum: int | None = None) -> int:
    value = payload.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise JsonShapeError(f"{ctx}.{field} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise JsonShapeError(f"{ctx}.{field} must be >= {minimum}, got {value}")
    return value


def optional_int(payload, field: str, ctx: str, *, minimum: int | None = None) -> int | None:
    value = payload.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise JsonShapeError(f"{ctx}.{field} must be an integer or null, got {value!r}")
    if minimum is not None and value < minimum:
        raise JsonShapeError(f"{ctx}.{field} must be >= {minimum}, got {value}")
    return value


def require_bool(payload, field: str, ctx: str) -> bool:
    value = payload.get(field)
    if not isinstance(value, bool):
        raise JsonShapeError(f"{ctx}.{field} must be a boolean, got {value!r}")
    return value
