"""Tests for the shared source retrieval module."""

import ast
import json
import lzma
from pathlib import Path

import pytest
import requests

from tenno_ledger.data import fetch, source_cache
from tenno_ledger.data.fetch import (
    CacheWriteError,
    DisallowedUrlError,
    FetchError,
    SourceUnavailableError,
    UnexpectedSourceResponseError,
    sync_sources,
)
from tenno_ledger.data.source_cache import (
    KIND_DE_INDEX,
    KIND_DE_MANIFEST,
    KIND_WIKI_MODULE,
    load_records,
    read_cache,
)

ROOT = Path(__file__).resolve().parents[1]

USER_AGENT = "TennoLedger/0.0.0 (test contact)"

MANIFEST_NAME = "ExportWeapons_en"
MODULE_TITLE = "Module:Weapons/data/melee"
MANIFEST_SUFFIX = "abc123"
WIKI_REVISION = 2803537

MANIFEST_PAYLOAD = json.dumps(
    {
        "ExportWeapons_en.json": [
            {
                "uniqueName": "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",
                "name": "Skana",
                "productCategory": "Melee",
                "masteryReq": 0,
            }
        ]
    }
).encode("utf-8")

WIKI_LUA_PAYLOAD = (
    "\nreturn {\n"
    '\tSkana = {\n'
    '\t\tName = "Skana",\n'
    '\t\tLink = "Skana",\n'
    '\t\tClass = "Sword",\n'
    "\t\tMaxRank = 30,\n"
    "\t\tMastery = 0,\n"
    '\t\tInternalName = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",\n'
    "\t},\n"
    "}\n"
).encode("utf-8")


def index_payload(
    entries: dict[str, str] | None = None, *, include_manifest: bool = True
) -> bytes:
    lines = {f"{MANIFEST_NAME}.json": MANIFEST_SUFFIX} if include_manifest else {}
    lines.update(entries or {})
    text = "".join(f"{name}!{suffix}\n" for name, suffix in lines.items())
    return lzma.compress(text.encode("utf-8"))


def revisions_payload(titles: tuple[str, ...] = (MODULE_TITLE,)) -> bytes:
    return json.dumps(
        {
            "query": {
                "pages": [
                    {
                        "title": title,
                        "revisions": [{"revid": WIKI_REVISION}],
                    }
                    for title in titles
                ]
            }
        }
    ).encode("utf-8")


def content_payload(revision: int = WIKI_REVISION) -> bytes:
    return json.dumps(
        {
            "parse": {
                "revid": revision,
                "wikitext": WIKI_LUA_PAYLOAD.decode("utf-8"),
            }
        }
    ).encode("utf-8")


class FakeResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(
        self,
        body: bytes = b"",
        *,
        status_code: int = 200,
        url: str = fetch.INDEX_URL,
        history: tuple["FakeResponse", ...] = (),
        headers: dict[str, str] | None = None,
    ) -> None:
        self.body = body
        self.status_code = status_code
        self.url = url
        self.history = list(history)
        self.headers = headers or {}
        self.closed = False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(
                f"{self.status_code} error for {self.url}", response=self
            )

    def iter_content(self, chunk_size: int = 1):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start : start + chunk_size]

    def close(self) -> None:
        self.closed = True


class FakeSession:
    """A requests.Session stand-in that answers from a handler."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        return self._handler(url, kwargs)


def standard_handler():
    """Answer every request of a one-manifest, one-module sync."""

    def handle(url: str, kwargs: dict) -> FakeResponse:
        if url == fetch.INDEX_URL:
            return FakeResponse(index_payload(), url=url)
        if url.startswith(f"{fetch.MANIFEST_BASE}/"):
            return FakeResponse(MANIFEST_PAYLOAD, url=url)
        if url == fetch.WIKI_API:
            if kwargs["params"]["action"] == "query":
                return FakeResponse(revisions_payload(), url=url)
            return FakeResponse(content_payload(), url=url)
        raise AssertionError(f"unexpected request to {url}")

    return handle


def run_sync(
    session: FakeSession,
    cache_dir: Path,
    *,
    force: bool = False,
    sleep=None,
    manifests: tuple[str, ...] = (MANIFEST_NAME,),
    modules: tuple[str, ...] = (MODULE_TITLE,),
    user_agent: str = USER_AGENT,
):
    kwargs = {
        "user_agent": user_agent,
        "manifests": manifests,
        "modules": modules,
        "force": force,
    }
    if sleep is not None:
        kwargs["sleep"] = sleep
    return sync_sources(session, cache_dir, **kwargs)


def calls_to(session: FakeSession, url_prefix: str) -> list[tuple[str, dict]]:
    return [call for call in session.calls if call[0].startswith(url_prefix)]


def snapshot(cache_dir: Path) -> dict[Path, bytes]:
    """Every file in the cache, keyed by its path inside the cache."""
    return {
        path.relative_to(cache_dir): path.read_bytes()
        for path in sorted(cache_dir.rglob("*"))
        if path.is_file()
    }


def test_full_sync_writes_a_cache_that_load_records_accepts(
    tmp_path: Path, capsys
) -> None:
    cache_dir = tmp_path / "cache"
    session = FakeSession(standard_handler())
    result = run_sync(session, cache_dir)

    # The module never prints; the CLI decides what to report.
    assert capsys.readouterr().out == ""

    sources = read_cache(cache_dir)
    assert [source.path for source in sources] == [
        "de/ExportWeapons_en.json",
        "de/index_en.txt.lzma",
        "wiki/Module_Weapons_data_melee.lua",
    ]
    assert [source.kind for source in sources] == [
        KIND_DE_MANIFEST,
        KIND_DE_INDEX,
        KIND_WIKI_MODULE,
    ]
    records = load_records(cache_dir)
    assert [record.name for record in records.de_records] == ["Skana"]
    assert [record.internal_name for record in records.wiki_records] == [
        "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword"
    ]
    assert {source.name for source in records.sources} == {
        "de-public-export",
        "warframe-wiki",
    }

    assert result.index_manifests == 1
    assert result.index_bytes == len(index_payload())
    assert len(result.sources) == 3
    assert result.reused_paths == frozenset()


def test_unchanged_revisions_are_reused(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    before = snapshot(cache_dir)

    session = FakeSession(standard_handler())
    result = run_sync(session, cache_dir)

    assert result.reused_paths == frozenset(
        {fetch.manifest_path(MANIFEST_NAME), fetch.module_path(MODULE_TITLE)}
    )
    # Only the index and the wiki revision query are requested again.
    assert [url for url, _ in session.calls] == [fetch.INDEX_URL, fetch.WIKI_API]
    after = snapshot(cache_dir)
    assert after == before


def test_force_redownloads_every_payload(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)

    session = FakeSession(standard_handler())
    result = run_sync(session, cache_dir, force=True)

    assert result.reused_paths == frozenset()
    # Index, manifest, wiki revision query, wiki content.
    assert len(session.calls) == 4
    assert len(calls_to(session, f"{fetch.MANIFEST_BASE}/")) == 1


def test_every_request_carries_the_user_agent_and_timeout(tmp_path: Path) -> None:
    session = FakeSession(standard_handler())
    run_sync(session, tmp_path / "cache")
    assert len(session.calls) == 4
    for _, kwargs in session.calls:
        assert kwargs["headers"] == {"User-Agent": USER_AGENT}
        assert kwargs["timeout"] == fetch.REQUEST_TIMEOUT
        assert kwargs["timeout"] == (
            fetch.CONNECT_TIMEOUT,
            fetch.READ_TIMEOUT,
        )
        assert kwargs["stream"] is True
        assert kwargs["allow_redirects"] is False


def test_empty_user_agent_is_refused(tmp_path: Path) -> None:
    session = FakeSession(standard_handler())
    with pytest.raises(ValueError):
        run_sync(session, tmp_path / "cache", user_agent="   ")
    assert session.calls == []


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(requests.exceptions.Timeout("timed out"), id="timeout"),
        pytest.param(
            requests.exceptions.ConnectionError("connection reset"),
            id="connection",
        ),
        pytest.param(FakeResponse(status_code=503), id="status-503"),
        pytest.param(FakeResponse(status_code=429), id="status-429"),
    ],
)
def test_transient_failures_are_retried(tmp_path: Path, failure) -> None:
    attempts: list[int] = []
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.INDEX_URL:
            attempts.append(1)
            if len(attempts) == 1:
                if isinstance(failure, Exception):
                    raise failure
                return FakeResponse(
                    failure.body, status_code=failure.status_code, url=url
                )
        return handle(url, kwargs)

    sleeps: list[float] = []
    session = FakeSession(handler)
    result = run_sync(session, tmp_path / "cache", sleep=sleeps.append)

    assert len(attempts) == 2
    assert sleeps == [fetch.RETRY_BACKOFF_SECONDS]
    assert len(result.sources) == 3


def test_transient_failure_stops_after_the_attempt_limit(tmp_path: Path) -> None:
    def handler(url: str, kwargs: dict):
        raise requests.exceptions.Timeout("timed out")

    sleeps: list[float] = []
    session = FakeSession(handler)
    with pytest.raises(SourceUnavailableError) as info:
        run_sync(session, tmp_path / "cache", sleep=sleeps.append)

    assert info.value.status_code is None
    assert len(session.calls) == fetch.MAX_ATTEMPTS == 3
    assert sleeps == [1.0, 2.0]
    assert not (tmp_path / "cache" / "sources.json").exists()


def test_http_error_after_the_attempt_limit_keeps_the_status(
    tmp_path: Path,
) -> None:
    session = FakeSession(
        lambda url, kwargs: FakeResponse(status_code=503, url=url)
    )
    with pytest.raises(SourceUnavailableError) as info:
        run_sync(session, tmp_path / "cache", sleep=lambda _: None)

    assert info.value.status_code == 503
    assert len(session.calls) == fetch.MAX_ATTEMPTS


@pytest.mark.parametrize("status", [400, 403, 404, 410])
def test_client_errors_are_not_retried(tmp_path: Path, status: int) -> None:
    sleeps: list[float] = []
    session = FakeSession(
        lambda url, kwargs: FakeResponse(status_code=status, url=url)
    )
    with pytest.raises(SourceUnavailableError) as info:
        run_sync(session, tmp_path / "cache", sleep=sleeps.append)

    assert info.value.status_code == status
    assert len(session.calls) == 1
    assert sleeps == []


def test_certificate_failure_is_not_retried(tmp_path: Path) -> None:
    def handler(url: str, kwargs: dict):
        raise requests.exceptions.SSLError("certificate verify failed")

    sleeps: list[float] = []
    session = FakeSession(handler)
    with pytest.raises(SourceUnavailableError):
        run_sync(session, tmp_path / "cache", sleep=sleeps.append)

    assert len(session.calls) == 1
    assert sleeps == []


def test_non_https_url_is_refused_without_a_request(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        fetch, "INDEX_URL", "http://origin.warframe.com/index_en.txt.lzma"
    )
    session = FakeSession(standard_handler())
    with pytest.raises(DisallowedUrlError):
        run_sync(session, tmp_path / "cache")
    assert session.calls == []


def test_unapproved_host_is_refused_without_a_request(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        fetch, "INDEX_URL", "https://evil.example/index_en.txt.lzma"
    )
    session = FakeSession(standard_handler())
    with pytest.raises(DisallowedUrlError):
        run_sync(session, tmp_path / "cache")
    assert session.calls == []


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(
            "https://origin.warframe.com:8443/index_en.txt.lzma", id="port"
        ),
        pytest.param(
            "https://user:pass@origin.warframe.com/index_en.txt.lzma",
            id="credentials",
        ),
        pytest.param(
            "https://evil.com\\@origin.warframe.com/index_en.txt.lzma",
            id="userinfo-differential",
        ),
    ],
)
def test_disallowed_url_shapes_are_refused(
    tmp_path: Path, monkeypatch, url: str
) -> None:
    """urlsplit reports an approved host for the last URL; requests does not."""
    monkeypatch.setattr(fetch, "INDEX_URL", url)
    session = FakeSession(standard_handler())
    with pytest.raises(DisallowedUrlError):
        run_sync(session, tmp_path / "cache")
    assert session.calls == []


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("https://evil.example/index_en.txt.lzma", id="host"),
        pytest.param("http://origin.warframe.com/index_en.txt.lzma", id="http"),
    ],
)
def test_redirect_outside_the_policy_is_refused(
    tmp_path: Path, target: str
) -> None:
    """The refused hop is never requested, not merely rejected after it."""

    def handler(url: str, kwargs: dict) -> FakeResponse:
        return FakeResponse(
            status_code=302, url=url, headers={"Location": target}
        )

    sleeps: list[float] = []
    session = FakeSession(handler)
    with pytest.raises(DisallowedUrlError):
        run_sync(session, tmp_path / "cache", sleep=sleeps.append)

    assert [url for url, _ in session.calls] == [fetch.INDEX_URL]
    assert sleeps == []


def test_redirect_to_an_approved_host_is_followed(tmp_path: Path) -> None:
    handle = standard_handler()
    moved = f"{fetch.MANIFEST_BASE}/moved/index_en.txt.lzma"

    def handler(url: str, kwargs: dict):
        if url == fetch.INDEX_URL:
            return FakeResponse(
                status_code=302, url=url, headers={"Location": moved}
            )
        if url == moved:
            assert kwargs["params"] is None
            return FakeResponse(index_payload(), url=url)
        return handle(url, kwargs)

    session = FakeSession(handler)
    result = run_sync(session, tmp_path / "cache")

    assert [url for url, _ in session.calls][:2] == [fetch.INDEX_URL, moved]
    assert len(result.sources) == 3


def test_redirect_loop_is_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(fetch, "MAX_REDIRECTS", 2)

    def handler(url: str, kwargs: dict) -> FakeResponse:
        return FakeResponse(
            status_code=302, url=url, headers={"Location": url}
        )

    session = FakeSession(handler)
    with pytest.raises(SourceUnavailableError, match="redirect"):
        run_sync(session, tmp_path / "cache", sleep=lambda _: None)

    assert len(session.calls) == fetch.MAX_REDIRECTS + 1


def test_redirect_without_a_location_is_rejected(tmp_path: Path) -> None:
    session = FakeSession(
        lambda url, kwargs: FakeResponse(status_code=302, url=url)
    )
    with pytest.raises(UnexpectedSourceResponseError, match="redirect location"):
        run_sync(session, tmp_path / "cache")


@pytest.mark.parametrize("status", [300, 304])
def test_other_3xx_statuses_are_rejected(tmp_path: Path, status: int) -> None:
    session = FakeSession(
        lambda url, kwargs: FakeResponse(
            index_payload(), status_code=status, url=url
        )
    )
    with pytest.raises(UnexpectedSourceResponseError, match="redirect location"):
        run_sync(session, tmp_path / "cache")


def test_oversize_response_is_rejected(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(fetch, "MAX_RESPONSE_BYTES", 64)
    sleeps: list[float] = []
    session = FakeSession(
        lambda url, kwargs: FakeResponse(b"x" * 1000, url=url)
    )
    with pytest.raises(UnexpectedSourceResponseError, match="response limit"):
        run_sync(session, tmp_path / "cache", sleep=sleeps.append)

    assert len(session.calls) == 1
    assert sleeps == []
    assert not (tmp_path / "cache" / "sources.json").exists()


def test_empty_body_is_rejected(tmp_path: Path) -> None:
    """A zero-byte payload would produce a cache its own reader refuses."""
    session = FakeSession(lambda url, kwargs: FakeResponse(b"", url=url))
    with pytest.raises(UnexpectedSourceResponseError, match="empty body"):
        run_sync(session, tmp_path / "cache")
    assert not (tmp_path / "cache" / "sources.json").exists()


def test_malformed_index_is_rejected(tmp_path: Path) -> None:
    session = FakeSession(lambda url, kwargs: FakeResponse(b"not lzma", url=url))
    with pytest.raises(UnexpectedSourceResponseError, match="decompress"):
        run_sync(session, tmp_path / "cache")
    assert len(session.calls) == 1


def test_decompression_bomb_is_rejected(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(fetch, "MAX_INDEX_BYTES", 64)
    bomb = lzma.compress(b"\x00" * 4096)
    session = FakeSession(lambda url, kwargs: FakeResponse(bomb, url=url))
    with pytest.raises(UnexpectedSourceResponseError, match="limit"):
        run_sync(session, tmp_path / "cache")


def test_truncated_index_is_rejected(tmp_path: Path) -> None:
    payload = index_payload()[:-4]
    session = FakeSession(lambda url, kwargs: FakeResponse(payload, url=url))
    with pytest.raises(UnexpectedSourceResponseError):
        run_sync(session, tmp_path / "cache")


@pytest.mark.parametrize(
    "body",
    [pytest.param(b"{not json", id="json"), pytest.param(b"\xfd\xfe", id="utf-8")],
)
def test_malformed_wiki_json_is_rejected(tmp_path: Path, body: bytes) -> None:
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "query":
            return FakeResponse(body, url=url)
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError, match="not valid JSON"):
        run_sync(FakeSession(handler), tmp_path / "cache")


def test_manifest_absent_from_the_index_is_rejected(tmp_path: Path) -> None:
    session = FakeSession(
        lambda url, kwargs: FakeResponse(
            index_payload(
                {"ExportWarframes_en.json": "def456"}, include_manifest=False
            ),
            url=url,
        )
    )
    with pytest.raises(UnexpectedSourceResponseError, match="export index"):
        run_sync(session, tmp_path / "cache")
    assert len(session.calls) == 1


def test_missing_wiki_keys_are_rejected(tmp_path: Path) -> None:
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "query":
            return FakeResponse(
                json.dumps(
                    {"query": {"pages": [{"title": MODULE_TITLE}]}}
                ).encode("utf-8"),
                url=url,
            )
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError, match="revision"):
        run_sync(FakeSession(handler), tmp_path / "cache")


def test_malformed_wiki_content_is_rejected(tmp_path: Path) -> None:
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "parse":
            return FakeResponse(json.dumps({"parse": {}}).encode("utf-8"), url=url)
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError, match="wikitext"):
        run_sync(FakeSession(handler), tmp_path / "cache")


def test_empty_wikitext_is_rejected(tmp_path: Path) -> None:
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "parse":
            return FakeResponse(
                json.dumps({"parse": {"wikitext": ""}}).encode("utf-8"), url=url
            )
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError, match="empty wikitext"):
        run_sync(FakeSession(handler), tmp_path / "cache")


def test_empty_payload_does_not_replace_a_good_cache(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    before = snapshot(cache_dir)
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "parse":
            return FakeResponse(
                json.dumps({"parse": {"wikitext": ""}}).encode("utf-8"), url=url
            )
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError):
        run_sync(FakeSession(handler), cache_dir, force=True)

    after = snapshot(cache_dir)
    assert after == before
    assert read_cache(cache_dir)


def test_errors_never_contain_response_bodies(tmp_path: Path) -> None:
    sentinel = b"SECRET-RESPONSE-BODY"
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "query":
            return FakeResponse(sentinel, url=url)
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError) as info:
        run_sync(FakeSession(handler), tmp_path / "cache")
    assert "SECRET-RESPONSE-BODY" not in str(info.value)


def test_corrupt_manifest_is_replaced_instead_of_crashing(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    (cache_dir / "sources.json").write_bytes(b"\xff\xfe not json")

    session = FakeSession(standard_handler())
    result = run_sync(session, cache_dir)

    assert result.reused_paths == frozenset()
    assert len(result.sources) == 3
    assert read_cache(cache_dir)


def test_colliding_cache_paths_are_refused(tmp_path: Path) -> None:
    colliding = ("Module:A/B", "Module:A_B")
    assert fetch.module_path(colliding[0]) == fetch.module_path(colliding[1])
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "query":
            return FakeResponse(revisions_payload(colliding), url=url)
        return handle(url, kwargs)

    session = FakeSession(handler)
    with pytest.raises(FetchError, match="cache path"):
        run_sync(session, tmp_path / "cache", modules=colliding)
    assert not (tmp_path / "cache" / "sources.json").exists()


def test_module_path_stays_inside_the_wiki_directory() -> None:
    assert fetch.module_path("Module:Weapons/data/melee") == (
        "wiki/Module_Weapons_data_melee.lua"
    )
    assert fetch.module_path("../../escape") == "wiki/.._.._escape.lua"
    # The title never contributes a path separator.
    assert "/" not in fetch.module_path("../../escape").removeprefix("wiki/")


def test_index_suffix_with_plus_is_accepted(tmp_path: Path) -> None:
    """Real index suffixes contain "+", so the pattern must allow it."""
    plus = "00_z6+DxmOuJPrnkKv+auytSQ"
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.INDEX_URL:
            return FakeResponse(
                index_payload({f"{MANIFEST_NAME}.json": plus}), url=url
            )
        return handle(url, kwargs)

    result = run_sync(FakeSession(handler), tmp_path / "cache")

    manifest = next(
        source for source in result.sources if source.kind == KIND_DE_MANIFEST
    )
    assert manifest.revision == plus


def test_malformed_index_suffix_is_rejected(tmp_path: Path) -> None:
    session = FakeSession(
        lambda url, kwargs: FakeResponse(
            index_payload({f"{MANIFEST_NAME}.json": "../../evil"}), url=url
        )
    )
    with pytest.raises(
        UnexpectedSourceResponseError, match="malformed index suffix"
    ):
        run_sync(session, tmp_path / "cache")
    assert not (tmp_path / "cache" / "sources.json").exists()


def test_malformed_manifest_name_is_rejected(tmp_path: Path) -> None:
    session = FakeSession(standard_handler())
    with pytest.raises(UnexpectedSourceResponseError, match="manifest name"):
        run_sync(
            session, tmp_path / "cache", manifests=("../ExportWeapons_en",)
        )
    assert calls_to(session, f"{fetch.MANIFEST_BASE}/") == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"<html>error page</html>", id="not-json"),
        pytest.param(b"[1, 2, 3]", id="not-an-object"),
        pytest.param(b"{}", id="empty-object"),
        pytest.param(b'{"error": "maintenance"}', id="error-document"),
        pytest.param(b'{"ExportWeapons_en.json": [{"name": "x"}]}', id="no-records"),
    ],
)
def test_invalid_manifest_is_rejected_before_anything_is_written(
    tmp_path: Path, body: bytes
) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    before = snapshot(cache_dir)
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url.startswith(f"{fetch.MANIFEST_BASE}/"):
            return FakeResponse(body, url=url)
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError):
        run_sync(FakeSession(handler), cache_dir, force=True)

    assert snapshot(cache_dir) == before


def test_deeply_nested_manifest_is_rejected(tmp_path: Path) -> None:
    body = b"[" * 100_000 + b"]" * 100_000
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url.startswith(f"{fetch.MANIFEST_BASE}/"):
            return FakeResponse(body, url=url)
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError, match="not valid JSON"):
        run_sync(FakeSession(handler), tmp_path / "cache")


def test_manifest_is_requested_at_the_indexed_revision(tmp_path: Path) -> None:
    session = FakeSession(standard_handler())
    run_sync(session, tmp_path / "cache")

    manifest_calls = calls_to(session, f"{fetch.MANIFEST_BASE}/")
    assert [url for url, _ in manifest_calls] == [
        f"{fetch.MANIFEST_BASE}/{MANIFEST_NAME}.json!{MANIFEST_SUFFIX}"
    ]


@pytest.mark.parametrize(
    "parse_result",
    [
        pytest.param({"wikitext": WIKI_LUA_PAYLOAD.decode("utf-8")}, id="no-revid"),
        pytest.param(
            {
                "revid": WIKI_REVISION + 1,
                "wikitext": WIKI_LUA_PAYLOAD.decode("utf-8"),
            },
            id="wrong-revid",
        ),
    ],
)
def test_wiki_revision_mismatch_is_rejected(
    tmp_path: Path, parse_result: dict
) -> None:
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "parse":
            assert kwargs["params"]["oldid"] == str(WIKI_REVISION)
            return FakeResponse(
                json.dumps({"parse": parse_result}).encode("utf-8"), url=url
            )
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError, match="expected"):
        run_sync(FakeSession(handler), tmp_path / "cache")


def test_non_integer_revid_is_bounded_in_the_error(tmp_path: Path) -> None:
    hostile = "x" * 5000 + "\x1b[31m"
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "parse":
            parse = {"revid": hostile, "wikitext": WIKI_LUA_PAYLOAD.decode("utf-8")}
            return FakeResponse(
                json.dumps({"parse": parse}).encode("utf-8"), url=url
            )
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError) as info:
        run_sync(FakeSession(handler), tmp_path / "cache")

    message = str(info.value)
    assert "\x1b" not in message
    assert len(message) < 400


def test_deeply_nested_previous_cache_manifest_is_refetched(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / source_cache.MANIFEST_NAME).write_text(
        "[" * 100_000 + "]" * 100_000, encoding="utf-8"
    )

    run_sync(FakeSession(standard_handler()), cache_dir)

    assert load_records(cache_dir).de_records


def test_refused_cache_path_is_not_reported_as_a_partial_write(
    tmp_path: Path, monkeypatch
) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    before = snapshot(cache_dir)
    monkeypatch.setattr(fetch, "module_path", lambda title: "../escape.lua")

    with pytest.raises(FetchError) as info:
        run_sync(FakeSession(standard_handler()), cache_dir, force=True)

    assert not isinstance(info.value, CacheWriteError)
    assert snapshot(cache_dir) == before
    assert not (tmp_path / "escape.lua").exists()


def test_response_title_is_bounded_and_escaped(tmp_path: Path) -> None:
    hostile = "Module:Weapons/data/" + "x" * 500 + "\x1b[31m\nevil"
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "query":
            pages = [{"title": hostile}]  # no revisions: the title is reported
            return FakeResponse(
                json.dumps({"query": {"pages": pages}}).encode("utf-8"), url=url
            )
        return handle(url, kwargs)

    with pytest.raises(UnexpectedSourceResponseError) as info:
        run_sync(FakeSession(handler), tmp_path / "cache")

    message = str(info.value)
    assert "\n" not in message
    assert "\x1b" not in message
    assert hostile not in message
    assert len(message) < 400


def test_redirect_location_is_bounded_and_escaped(tmp_path: Path) -> None:
    hostile = "https://evil.example/" + "a" * 500 + "\r\nInjected: 1"

    def handler(url: str, kwargs: dict) -> FakeResponse:
        return FakeResponse(
            status_code=302, url=url, headers={"Location": hostile}
        )

    with pytest.raises(DisallowedUrlError) as info:
        run_sync(FakeSession(handler), tmp_path / "cache")

    message = str(info.value)
    assert "\r" not in message
    assert "\n" not in message
    assert len(message) < 400


def test_write_failure_is_wrapped_and_leaves_the_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    before = snapshot(cache_dir)
    calls = {"count": 0}
    real_write = source_cache._write_file

    def flaky(target: Path, payload: bytes) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("disk full")
        real_write(target, payload)

    monkeypatch.setattr(source_cache, "_write_file", flaky)
    with pytest.raises(CacheWriteError) as info:
        run_sync(FakeSession(standard_handler()), cache_dir, force=True)

    assert "disk full" in str(info.value)
    assert isinstance(info.value.__cause__, OSError)
    assert not list(cache_dir.rglob("*.tmp"))
    # The manifest is the previous one and still describes a loadable cache.
    assert snapshot(cache_dir)[Path("sources.json")] == before[Path("sources.json")]
    assert read_cache(cache_dir)


def test_failure_midway_leaves_the_previous_cache_untouched(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    run_sync(FakeSession(standard_handler()), cache_dir)
    before = snapshot(cache_dir)
    handle = standard_handler()

    def handler(url: str, kwargs: dict):
        if url == fetch.WIKI_API and kwargs["params"]["action"] == "query":
            return FakeResponse(status_code=503, url=url)
        return handle(url, kwargs)

    with pytest.raises(SourceUnavailableError):
        run_sync(FakeSession(handler), cache_dir, sleep=lambda _: None)

    after = snapshot(cache_dir)
    assert after == before


def _package_of(path: Path) -> str:
    """The dotted package a module file belongs to, e.g. tenno_ledger.data."""
    return ".".join(path.relative_to(ROOT).parts[:-1])


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    """Resolve an ImportFrom target against the importing module's package."""
    if level == 0:
        return module or ""
    parts = package.split(".") if package else []
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    base = ".".join(parts)
    return f"{base}.{module}" if module else base


def _imported_modules_from_source(source: str, package: str) -> set[str]:
    """Every module one source file imports, relative imports included.

    ``from . import fetch`` and ``from .fetch import x`` resolve against
    the package; ``from package import name`` also records the module the
    name may be, so a guard cannot be bypassed by an import style.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_relative(package, node.level, node.module)
            if not base:
                continue
            modules.add(base)
            modules.update(f"{base}.{alias.name}" for alias in node.names)
    return modules


def _imported_modules(path: Path) -> set[str]:
    return _imported_modules_from_source(
        path.read_text(encoding="utf-8"), _package_of(path)
    )


def _package_modules() -> list[Path]:
    return sorted((ROOT / "tenno_ledger").rglob("*.py"))


@pytest.mark.parametrize(
    ("source", "package"),
    [
        pytest.param(
            "from tenno_ledger.data import fetch",
            "tenno_ledger.data",
            id="absolute-package",
        ),
        pytest.param("from . import fetch", "tenno_ledger.data", id="relative-name"),
        pytest.param(
            "from .fetch import sync_sources",
            "tenno_ledger.data",
            id="relative-module",
        ),
        pytest.param(
            "from ..data import fetch", "tenno_ledger.ui", id="parent-relative"
        ),
    ],
)
def test_guard_sees_every_import_form(source: str, package: str) -> None:
    assert "tenno_ledger.data.fetch" in _imported_modules_from_source(
        source, package
    )


def test_package_of_module_paths() -> None:
    data = ROOT / "tenno_ledger" / "data"
    assert _package_of(data / "fetch.py") == "tenno_ledger.data"
    assert _package_of(data / "__init__.py") == "tenno_ledger.data"
    assert _package_of(ROOT / "tenno_ledger" / "app.py") == "tenno_ledger"


def test_only_the_fetch_module_imports_requests() -> None:
    """Version 0.1 has no runtime network path outside data/fetch.py."""
    fetch_module = ROOT / "tenno_ledger" / "data" / "fetch.py"
    assert "requests" in _imported_modules(fetch_module)
    offenders = [
        path
        for path in _package_modules()
        if path != fetch_module
        and any(
            name == "requests" or name.startswith("requests.")
            for name in _imported_modules(path)
        )
    ]
    assert offenders == []


def test_no_package_module_imports_the_fetch_module() -> None:
    """Nothing in the application calls retrieval in this step."""
    fetch_module = ROOT / "tenno_ledger" / "data" / "fetch.py"
    offenders = [
        path
        for path in _package_modules()
        if path != fetch_module
        and "tenno_ledger.data.fetch" in _imported_modules(path)
    ]
    assert offenders == []
