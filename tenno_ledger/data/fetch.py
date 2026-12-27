"""Retrieve catalog sources into the source cache.

Only the command-line tools in ``tools/`` use this module, to retrieve
the Digital Extremes Public Export manifests, the Warframe Wiki data
modules, and the item images. The application never imports it. It is the only module of
the package allowed to import ``requests``; ``public_export.py`` and
``wiki.py`` stay pure parsers.

Every request is HTTPS to an approved host, time-bounded, size-bounded,
and retried only for transient failures. Catalog sources are requested
one at a time; ``tools/fetch_images.py`` downloads item images with a few
parallel sessions through the same policy. The module never
prints: callers decide what to report.

A sync resolves every source and validates each payload it interprets
(index, DE manifest, and wiki response shapes) before it touches the
cache, so a retrieval or validation failure leaves the previous cache
untouched. The write itself happens in one pass at the end through
``source_cache.write_cache``: every payload is staged next to its target
and replaced atomically, and the manifest is replaced last. A failure
during that pass raises CacheWriteError; payload files replaced before
it may disagree with the previous manifest, which the digest check in
``source_cache.load_payload`` rejects instead of returning wrong bytes.
"""

import json
import lzma
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import requests

from tenno_ledger.data.source_cache import (
    KIND_DE_INDEX,
    KIND_DE_MANIFEST,
    KIND_WIKI_MODULE,
    MISSIONS_MODULE,
    REGIONS_MANIFEST,
    CachedSource,
    SourceCacheError,
    load_payload,
    payload_digest,
    read_cache,
    write_cache,
)
from tenno_ledger.timeutil import utc_now

INDEX_URL = "https://origin.warframe.com/PublicExport/index_en.txt.lzma"
MANIFEST_BASE = "https://content.warframe.com/PublicExport/Manifest"
IMAGE_BASE = "https://content.warframe.com/PublicExport"
WIKI_API = "https://wiki.warframe.com/api.php"

# Reviewed: the only hosts the catalog refresh may contact.
APPROVED_HOSTS = frozenset(
    {"origin.warframe.com", "content.warframe.com", "wiki.warframe.com"}
)

# Connect fails fast on an unreachable host; the read budget is generous
# for the largest real payload (ExportWeapons_en, about 0.6 MB).
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 60.0
REQUEST_TIMEOUT = (CONNECT_TIMEOUT, READ_TIMEOUT)

# About 25x the largest real payload, so a compromised or misconfigured
# endpoint cannot stream an unbounded body into memory.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

# The export index decompresses to under 1 kB today; the bound only
# stops a decompression bomb.
MAX_INDEX_BYTES = 1024 * 1024

# Far above the dictionary the real index needs; the bound stops a
# hostile stream from declaring a huge one.
MAX_INDEX_MEMORY = 64 * 1024 * 1024

# Redirects are followed here rather than by requests, so that every hop
# is checked against the URL policy before it is requested. The statuses
# are the ones requests itself follows.
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5

# Three attempts in total, waiting 1 s and then 2 s between them.
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 1.0

# Response-derived text is bounded before it reaches an error message.
MAX_ERROR_TEXT = 200

# Export index lines are "Name.json!suffix". The suffix alphabet is the
# one the real index uses (base64url-style base plus "+"); a manifest
# name is an identifier plus the .json extension.
_MANIFEST_FILE = re.compile(r"[A-Za-z0-9_]+\.json")
_MANIFEST_SUFFIX = re.compile(r"[A-Za-z0-9_+-]{1,128}")

# The image manifest maps an item to "/Lotus/<path>.png!<hash>". The path
# becomes part of a URL, so only plain path segments are accepted: no
# query, no fragment, no percent escapes, and no "." or ".." segments.
_IMAGE_MANIFEST = "ExportManifest"
_TEXTURE = re.compile(
    r"/Lotus(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+\.png![A-Za-z0-9_+-]{1,128}"
)
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_CHUNK_SIZE = 64 * 1024

INDEX_PATH = "de/index_en.txt.lzma"

DEFAULT_MANIFESTS = (
    "ExportWeapons_en",
    "ExportWarframes_en",
    "ExportSentinels_en",
    REGIONS_MANIFEST,
)

DEFAULT_MODULES = (
    "Module:Weapons/data/primary",
    "Module:Weapons/data/secondary",
    "Module:Weapons/data/melee",
    "Module:Weapons/data/archwing",
    "Module:Weapons/data/companion",
    "Module:Weapons/data/railjack",
    "Module:Weapons/data/modular",
    "Module:Weapons/data/misc",
    "Module:Warframes/data",
    "Module:Companions/data",
    "Module:Vehicles/data",
    MISSIONS_MODULE,
)


class FetchError(Exception):
    """Base class for source retrieval failures."""


class DisallowedUrlError(FetchError):
    """A URL is not an approved HTTPS catalog endpoint."""


class SourceUnavailableError(FetchError):
    """A source could not be retrieved within the retry budget."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class UnexpectedSourceResponseError(FetchError):
    """A retrieved payload is not a usable source response."""


class CacheWriteError(FetchError):
    """The resolved sources could not be written to the source cache."""


class _RetryableFailure(Exception):
    """Internal marker: one attempt hit a transient failure."""

    def __init__(
        self, message: str, cause: Exception, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.cause = cause
        self.status_code = status_code


@dataclass(frozen=True)
class SyncResult:
    """What one sync retrieved and what it reused from the cache."""

    sources: tuple[CachedSource, ...]
    reused_paths: frozenset[str]
    index_manifests: int
    index_bytes: int


def module_path(title: str) -> str:
    """Cache-relative payload path for a wiki module title."""
    safe = title.replace(":", "_").replace("/", "_")
    return f"wiki/{safe}.lua"


def manifest_path(name: str) -> str:
    return f"de/{name}.json"


def read_previous_cache(cache_dir: Path) -> dict[str, CachedSource]:
    """The previous cache entries, or nothing when they cannot be trusted.

    A missing, malformed, or unreadable manifest also makes reusing its
    payloads unsafe, so every source is fetched again; the bad cache is
    replaced by the successful sync.
    """
    try:
        return {source.path: source for source in read_cache(cache_dir)}
    except (SourceCacheError, ValueError, OSError):
        return {}


def reuse(
    cache_dir: Path,
    previous: dict[str, CachedSource],
    path: str,
    revision: str,
    force: bool,
) -> tuple[CachedSource, bytes] | None:
    """Return the cached entry and payload when its revision still matches."""
    if force or not revision:
        return None
    entry = previous.get(path)
    if entry is None or entry.revision != revision:
        return None
    try:
        return entry, load_payload(cache_dir, entry)
    except SourceCacheError:
        return None


def sync_sources(
    session: requests.Session,
    cache_dir: Path,
    *,
    user_agent: str,
    manifests: Sequence[str] = DEFAULT_MANIFESTS,
    modules: Sequence[str] = DEFAULT_MODULES,
    force: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> SyncResult:
    """Resolve every requested source and rewrite the cache in one step.

    Every source is downloaded or reused and validated in memory first;
    the cache is written only after all of them are resolved, so a
    retrieval or validation failure leaves the previous cache untouched.
    A failure during the write pass itself raises CacheWriteError, and a
    payload that no longer matches the previous manifest is rejected by
    the digest check in source_cache.load_payload.
    """
    if not user_agent.strip():
        raise ValueError("user_agent must not be empty")
    cache_dir = Path(cache_dir)
    previous = read_previous_cache(cache_dir)
    now = utc_now()
    resolved: list[tuple[CachedSource, bytes]] = []
    reused_paths: set[str] = set()

    index_payload, index = _fetch_index(session, user_agent=user_agent, sleep=sleep)
    resolved.append(
        (
            CachedSource(
                kind=KIND_DE_INDEX,
                name="index_en.txt.lzma",
                url=INDEX_URL,
                revision=payload_digest(index_payload)[:12],
                retrieved_at=now,
                sha256=payload_digest(index_payload),
                bytes=len(index_payload),
                path=INDEX_PATH,
            ),
            index_payload,
        )
    )

    for name in manifests:
        if _MANIFEST_FILE.fullmatch(f"{name}.json") is None:
            raise UnexpectedSourceResponseError(
                f"manifest name {_short(name)} is not a valid export "
                "manifest name"
            )
        suffix = index.get(f"{name}.json")
        if suffix is None:
            raise UnexpectedSourceResponseError(
                f"manifest {_short(name)} is not in the export index"
            )
        if _MANIFEST_SUFFIX.fullmatch(suffix) is None:
            raise UnexpectedSourceResponseError(
                f"manifest {_short(name)} has a malformed index suffix "
                f"{_short(suffix)}"
            )
        path = manifest_path(name)
        cached = reuse(cache_dir, previous, path, suffix, force)
        if cached is not None:
            resolved.append(cached)
            reused_paths.add(path)
            continue
        url = f"{MANIFEST_BASE}/{name}.json!{suffix}"
        payload = _request(session, url, user_agent=user_agent, sleep=sleep)
        _validate_de_manifest(payload, name)
        resolved.append(
            (
                CachedSource(
                    kind=KIND_DE_MANIFEST,
                    name=name,
                    url=url,
                    revision=suffix,
                    retrieved_at=now,
                    sha256=payload_digest(payload),
                    bytes=len(payload),
                    path=path,
                ),
                payload,
            )
        )

    revisions = _fetch_wiki_revisions(
        session, list(modules), user_agent=user_agent, sleep=sleep
    )
    for title in modules:
        path = module_path(title)
        revision = revisions[title]
        cached = reuse(cache_dir, previous, path, revision, force)
        if cached is not None:
            resolved.append(cached)
            reused_paths.add(path)
            continue
        payload = _fetch_wiki_content(
            session, title, revision, user_agent=user_agent, sleep=sleep
        )
        resolved.append(
            (
                CachedSource(
                    kind=KIND_WIKI_MODULE,
                    name=title,
                    url=WIKI_API,
                    revision=revision,
                    retrieved_at=now,
                    sha256=payload_digest(payload),
                    bytes=len(payload),
                    path=path,
                ),
                payload,
            )
        )

    # Two names can sanitize to the same cache path (module titles map
    # ":" and "/" to "_"); writing both would leave one manifest entry
    # describing bytes that the other overwrote.
    seen_paths: set[str] = set()
    for source, _ in resolved:
        if source.path in seen_paths:
            raise FetchError(f"two sources share the cache path {source.path!r}")
        seen_paths.add(source.path)

    try:
        write_cache(cache_dir, resolved)
    except SourceCacheError as exc:
        # write_cache() validates every target path before its first
        # write, so a refused path leaves the previous cache untouched.
        raise FetchError(
            f"refused to write the source cache to {_short(str(cache_dir))}: {exc}"
        ) from exc
    except OSError as exc:
        raise CacheWriteError(
            f"cannot write the source cache to {_short(str(cache_dir))}: {exc}"
        ) from exc
    return SyncResult(
        sources=tuple(source for source, _ in resolved),
        reused_paths=frozenset(reused_paths),
        index_manifests=len(index),
        index_bytes=len(index_payload),
    )


def fetch_image_manifest(
    session: requests.Session,
    *,
    user_agent: str,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    """Return {Digital Extremes unique name: texture location}.

    A location that is not a plain texture path is left out, so callers
    only ever see values that fetch_item_image() accepts.
    """
    _, index = _fetch_index(session, user_agent=user_agent, sleep=sleep)
    suffix = index.get(f"{_IMAGE_MANIFEST}.json")
    if suffix is None or _MANIFEST_SUFFIX.fullmatch(suffix) is None:
        raise UnexpectedSourceResponseError(
            "the export index has no usable image manifest"
        )
    payload = _request(
        session,
        f"{MANIFEST_BASE}/{_IMAGE_MANIFEST}.json!{suffix}",
        user_agent=user_agent,
        sleep=sleep,
    )
    data = _decode_json(payload, "image manifest")
    records = data.get("Manifest") if isinstance(data, dict) else None
    if not isinstance(records, list):
        raise UnexpectedSourceResponseError("image manifest has no record list")
    textures: dict[str, str] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        name = record.get("uniqueName")
        texture = record.get("textureLocation")
        if (
            isinstance(name, str)
            and isinstance(texture, str)
            and _TEXTURE.fullmatch(texture)
        ):
            textures[name] = texture
    if not textures:
        raise UnexpectedSourceResponseError("image manifest has no usable records")
    return textures


def fetch_item_image(
    session: requests.Session,
    texture: str,
    *,
    user_agent: str,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    """Download one PNG named by the image manifest."""
    if _TEXTURE.fullmatch(texture) is None:
        raise UnexpectedSourceResponseError(
            f"refusing malformed texture location {_short(texture)}"
        )
    payload = _request(
        session, f"{IMAGE_BASE}{texture}", user_agent=user_agent, sleep=sleep
    )
    if not payload.startswith(_PNG_SIGNATURE):
        raise UnexpectedSourceResponseError(
            f"image {_short(texture)} is not a PNG file"
        )
    return payload


def _fetch_index(
    session: requests.Session,
    *,
    user_agent: str,
    sleep: Callable[[float], None],
) -> tuple[bytes, dict[str, str]]:
    """Return the raw index payload and {manifest file name: hash suffix}."""
    payload = _request(session, INDEX_URL, user_agent=user_agent, sleep=sleep)
    decompressor = lzma.LZMADecompressor(memlimit=MAX_INDEX_MEMORY)
    try:
        text = decompressor.decompress(
            payload, max_length=MAX_INDEX_BYTES + 1
        ).decode("utf-8")
    except (lzma.LZMAError, UnicodeDecodeError) as exc:
        raise UnexpectedSourceResponseError(
            f"cannot decompress the export index: {exc}"
        ) from exc
    if len(text) > MAX_INDEX_BYTES:
        raise UnexpectedSourceResponseError(
            f"export index exceeds the {MAX_INDEX_BYTES}-byte limit"
        )
    if not decompressor.eof:
        raise UnexpectedSourceResponseError("export index is truncated")
    index: dict[str, str] = {}
    for line in text.splitlines():
        name, _, suffix = line.partition("!")
        if suffix:
            index[name] = suffix
    return payload, index


def _validate_de_manifest(payload: bytes, name: str) -> None:
    """Reject a manifest that source_cache could not parse.

    source_cache._parse_de_manifest() expects a JSON object whose values
    are record lists; checking the decode and that top-level shape here
    keeps an error page or a truncated download from replacing a good
    cached manifest, where it would only fail later at catalog build.
    """
    data = _decode_json(payload, f"manifest {_short(name)}")
    if not isinstance(data, dict):
        raise UnexpectedSourceResponseError(
            f"manifest {_short(name)} must be a JSON object"
        )
    # A JSON object without any record list (an error document, "{}")
    # would parse to zero records, so it must not replace a good manifest.
    if not any(
        isinstance(raw, dict) and "uniqueName" in raw and "name" in raw
        for values in data.values()
        if isinstance(values, list)
        for raw in values
    ):
        raise UnexpectedSourceResponseError(
            f"manifest {_short(name)} contains no records"
        )


def _fetch_wiki_revisions(
    session: requests.Session,
    titles: list[str],
    *,
    user_agent: str,
    sleep: Callable[[float], None],
) -> dict[str, str]:
    """Return {title: revision id} for the requested modules."""
    payload = _request(
        session,
        WIKI_API,
        params={
            "action": "query",
            "prop": "revisions",
            "rvprop": "ids|timestamp",
            "titles": "|".join(titles),
            "format": "json",
            "formatversion": 2,
        },
        user_agent=user_agent,
        sleep=sleep,
    )
    data = _decode_json(payload, "wiki revision response")
    query = data.get("query") if isinstance(data, dict) else None
    pages = query.get("pages") if isinstance(query, dict) else None
    if not isinstance(pages, list):
        raise UnexpectedSourceResponseError(
            "wiki revision response has no query.pages list"
        )
    revisions: dict[str, str] = {}
    for page in pages:
        if not isinstance(page, dict):
            raise UnexpectedSourceResponseError(
                "wiki revision response has a malformed page"
            )
        title = page.get("title")
        page_revisions = page.get("revisions")
        if (
            not isinstance(title, str)
            or not isinstance(page_revisions, list)
            or not page_revisions
        ):
            raise UnexpectedSourceResponseError(
                "wiki revision response is missing a revision for "
                + (_short(title) if isinstance(title, str) else "<no title>")
            )
        first = page_revisions[0]
        revision = first.get("revid") if isinstance(first, dict) else None
        if not isinstance(revision, int):
            raise UnexpectedSourceResponseError(
                f"wiki revision response has no revid for {_short(title)}"
            )
        revisions[title] = str(revision)
    missing = [title for title in titles if title not in revisions]
    if missing:
        raise UnexpectedSourceResponseError(
            "wiki revision response is missing "
            f"{[_short(title) for title in missing]}"
        )
    return revisions


def _fetch_wiki_content(
    session: requests.Session,
    title: str,
    revision: str,
    *,
    user_agent: str,
    sleep: Callable[[float], None],
) -> bytes:
    """Fetch one module's wikitext at the recorded revision.

    The content is requested by ``oldid`` so it cannot drift from the
    revision recorded by the query, and the ``revid`` in the response is
    checked against that revision as well. ``action=parse&page=`` would
    return whatever is current and does not report a revid at all.
    """
    payload = _request(
        session,
        WIKI_API,
        params={
            "action": "parse",
            "oldid": revision,
            "prop": "wikitext",
            "format": "json",
            "formatversion": 2,
        },
        user_agent=user_agent,
        sleep=sleep,
    )
    data = _decode_json(payload, f"wiki response for {_short(title)}")
    parse = data.get("parse") if isinstance(data, dict) else None
    content = parse.get("wikitext") if isinstance(parse, dict) else None
    if isinstance(content, dict):
        # Older MediaWiki responses wrap the text in a "*" key.
        content = content.get("*")
    if not isinstance(content, str):
        raise UnexpectedSourceResponseError(
            f"wiki response for {_short(title)} has no wikitext"
        )
    if not content:
        raise UnexpectedSourceResponseError(
            f"wiki response for {_short(title)} has an empty wikitext"
        )
    returned = parse.get("revid")
    if not isinstance(returned, int) or str(returned) != revision:
        raise UnexpectedSourceResponseError(
            f"wiki response for {_short(title)} is revision {_short(repr(returned))}, "
            f"expected {revision}"
        )
    return content.encode("utf-8")


def _decode_json(payload: bytes, label: str) -> object:
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise UnexpectedSourceResponseError(
            f"{label} is not valid JSON ({exc})"
        ) from exc


def _short(value: str) -> str:
    """Render response-derived text safely inside an error message.

    Titles, index suffixes, URLs, and Location headers come from the
    network, so they are truncated and their control characters escaped
    before they are quoted back at the caller.
    """
    clipped = (
        value if len(value) <= MAX_ERROR_TEXT else f"{value[:MAX_ERROR_TEXT]}..."
    )
    return repr(clipped)


def _check_url(url: str) -> None:
    """Refuse anything but an approved HTTPS catalog endpoint."""
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise DisallowedUrlError(f"refusing malformed URL {_short(url)}") from exc
    if parsed.scheme != "https":
        raise DisallowedUrlError(f"refusing non-HTTPS URL {_short(url)}")
    if host not in APPROVED_HOSTS:
        raise DisallowedUrlError(f"refusing unapproved host in {_short(url)}")
    if port not in (None, 443):
        raise DisallowedUrlError(f"refusing non-standard port in {_short(url)}")
    if parsed.username is not None or parsed.password is not None:
        raise DisallowedUrlError(f"refusing credentials in URL {_short(url)}")


def _check_response_urls(response: requests.Response) -> None:
    """Refuse a redirect chain that leaves the approved HTTPS hosts."""
    for hop in (*response.history, response):
        _check_url(hop.url)


def _is_transient(exc: requests.exceptions.RequestException) -> bool:
    """Whether a transport failure may be retried.

    A certificate validation failure is refused immediately: it means
    the endpoint is not the one we trust, not that the network hiccuped.
    """
    if isinstance(exc, requests.exceptions.SSLError):
        return False
    return isinstance(
        exc,
        (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ),
    )


def _request(
    session: requests.Session,
    url: str,
    *,
    params: Mapping[str, object] | None = None,
    user_agent: str,
    sleep: Callable[[float], None],
) -> bytes:
    """Retrieve one URL, retrying transient failures with backoff."""
    _check_url(url)
    delay = RETRY_BACKOFF_SECONDS
    attempts = 0
    while True:
        attempts += 1
        try:
            return _attempt(session, url, params=params, user_agent=user_agent)
        except _RetryableFailure as exc:
            if attempts >= MAX_ATTEMPTS:
                raise SourceUnavailableError(
                    exc.message, exc.status_code
                ) from exc.cause
            sleep(delay)
            delay *= 2


def _attempt(
    session: requests.Session,
    url: str,
    *,
    params: Mapping[str, object] | None,
    user_agent: str,
) -> bytes:
    """Perform one request; a transient failure raises _RetryableFailure.

    Redirects are followed here instead of by requests so that every hop
    is checked against the URL policy before it is requested; requests
    would contact the redirect target first and only then let the caller
    look at where it went.
    """
    target = url
    hops = 0
    while True:
        try:
            response = session.get(
                target,
                params=params if target == url else None,
                headers={"User-Agent": user_agent},
                timeout=REQUEST_TIMEOUT,
                stream=True,
                allow_redirects=False,
            )
        except requests.exceptions.RequestException as exc:
            if _is_transient(exc):
                raise _RetryableFailure(
                    f"cannot retrieve {_short(target)}: {_short(str(exc))}", exc
                ) from exc
            raise SourceUnavailableError(
                f"cannot retrieve {_short(target)}: {_short(str(exc))}"
            ) from exc
        try:
            _check_response_urls(response)
            location = (
                response.headers.get("Location")
                if response.status_code in _REDIRECT_STATUSES
                else None
            )
            if location is not None:
                if hops >= MAX_REDIRECTS:
                    raise SourceUnavailableError(
                        f"{_short(url)} exceeded {MAX_REDIRECTS} redirects"
                    )
                hops += 1
                target = urllib.parse.urljoin(response.url, location)
                _check_url(target)
                continue
            if 300 <= response.status_code < 400:
                raise UnexpectedSourceResponseError(
                    f"{_short(target)} returned HTTP {response.status_code} "
                    "without a redirect location"
                )
            try:
                response.raise_for_status()
            except requests.exceptions.HTTPError as exc:
                status = response.status_code
                message = f"{_short(target)} returned HTTP {status}"
                if status == 429 or status >= 500:
                    raise _RetryableFailure(message, exc, status) from exc
                raise SourceUnavailableError(message, status) from exc
            return _read_body(response, target)
        finally:
            response.close()


def _read_body(response: requests.Response, url: str) -> bytes:
    """Stream the body, refusing one larger than the response limit."""
    chunks: list[bytes] = []
    total = 0
    try:
        for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise UnexpectedSourceResponseError(
                    f"{_short(url)} exceeded the "
                    f"{MAX_RESPONSE_BYTES}-byte response limit"
                )
            chunks.append(chunk)
    except requests.exceptions.RequestException as exc:
        if _is_transient(exc):
            raise _RetryableFailure(
                f"cannot read {_short(url)}: {_short(str(exc))}", exc
            ) from exc
        raise SourceUnavailableError(f"cannot read {_short(url)}: {_short(str(exc))}") from exc
    payload = b"".join(chunks)
    if not payload:
        # The cache refuses zero-byte payloads, so an empty body would
        # replace a good cache with one its own reader rejects.
        raise UnexpectedSourceResponseError(
            f"{_short(url)} returned an empty body"
        )
    return payload
