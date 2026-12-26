"""The offline image pack: retrieval policy, building, and loading."""

import json
import lzma

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage

from tenno_ledger.data import fetch
from tenno_ledger.data.fetch import (
    SourceUnavailableError,
    UnexpectedSourceResponseError,
    fetch_image_manifest,
    fetch_item_image,
)
from tenno_ledger.ui.images import INDEX_NAME, ItemImages
from tools import fetch_images

from test_fetch import USER_AGENT, FakeResponse, FakeSession

TEXTURE = "/Lotus/Interface/Icons/Skana.png!00_abc-DEF_1"
OTHER_TEXTURE = "/Lotus/Interface/Icons/Lex.png!00_xyz"
FILE_NAME = "0123456789abcdef01234567.webp"


def encoded(side: int = 512, kind: str = "PNG") -> bytes:
    image = QImage(side, side, QImage.Format.Format_ARGB32)
    image.fill(QColor("#336699"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, kind)
    return bytes(buffer.data().data())


def session_for(manifest: object, images: dict[str, bytes] | None = None):
    index = lzma.compress(b"ExportManifest.json!00_suffix\n")

    def handler(url: str, _kwargs):
        if url == fetch.INDEX_URL:
            return FakeResponse(index, url=url)
        if url == f"{fetch.MANIFEST_BASE}/ExportManifest.json!00_suffix":
            return FakeResponse(json.dumps(manifest).encode("utf-8"), url=url)
        for texture, payload in (images or {}).items():
            if url == f"{fetch.IMAGE_BASE}{texture}":
                return FakeResponse(payload, url=url)
        return FakeResponse(b"", status_code=404, url=url)

    return FakeSession(handler)


def record(name: str, texture: object) -> dict:
    return {"uniqueName": name, "textureLocation": texture}


# --- Retrieval ---------------------------------------------------------------


def test_manifest_keeps_only_plain_texture_paths() -> None:
    session = session_for(
        {
            "Manifest": [
                record("/Lotus/Good", TEXTURE),
                record("/Lotus/Up", "/Lotus/../../secret.png!00_a"),
                record("/Lotus/Query", "/Lotus/a.png!00_a?x=1"),
                record("/Lotus/Host", "//evil.example/a.png!00_a"),
                record("/Lotus/At", "@evil.example/a.png!00_a"),
                record("/Lotus/Escape", "/Lotus/%2e%2e/a.png!00_a"),
                record("/Lotus/Jpg", "/Lotus/a.jpg!00_a"),
                record("/Lotus/NoHash", "/Lotus/a.png"),
                record("/Lotus/Type", 7),
                "not a record",
            ]
        }
    )
    assert fetch_image_manifest(session, user_agent=USER_AGENT) == {
        "/Lotus/Good": TEXTURE
    }


@pytest.mark.parametrize("manifest", [[], {}, {"Manifest": {}}, {"Manifest": []}])
def test_unusable_manifest_is_refused(manifest) -> None:
    with pytest.raises(UnexpectedSourceResponseError):
        fetch_image_manifest(session_for(manifest), user_agent=USER_AGENT)


def test_malformed_texture_is_refused_before_any_request() -> None:
    session = session_for({})
    with pytest.raises(UnexpectedSourceResponseError):
        fetch_item_image(session, "/Lotus/../a.png!00_a", user_agent=USER_AGENT)
    assert session.calls == []


def test_only_png_payloads_are_accepted() -> None:
    session = session_for({}, {TEXTURE: b"<html>error</html>"})
    with pytest.raises(UnexpectedSourceResponseError, match="not a PNG"):
        fetch_item_image(session, TEXTURE, user_agent=USER_AGENT)
    with pytest.raises(SourceUnavailableError):
        fetch_item_image(session, OTHER_TEXTURE, user_agent=USER_AGENT)


# --- Building ----------------------------------------------------------------


CATALOG = {
    "items": [
        {
            "id": f"de:{name}",
            "name": name.rsplit("/", 1)[-1],
            "external_ids": [{"source": "de", "external_id": name}],
        }
        for name in ("/Lotus/Skana", "/Lotus/Lex", "/Lotus/Plexus")
    ]
}
MANIFEST = {
    "Manifest": [record("/Lotus/Skana", TEXTURE), record("/Lotus/Lex", OTHER_TEXTURE)]
}


@pytest.fixture
def network(monkeypatch):
    """Route every session the tool opens to one fake session."""
    images = {TEXTURE: encoded(), OTHER_TEXTURE: encoded(300)}
    session = session_for(MANIFEST, images)
    session.images = images

    class Opened:
        def __enter__(self):
            return session

        def __exit__(self, *_args):
            return False

        get = staticmethod(session.get)

    monkeypatch.setattr(fetch_images.requests, "Session", Opened)
    return session


def test_pack_round_trip_and_second_run_downloads_nothing(
    qtbot, network, tmp_path, capsys
) -> None:
    pack = tmp_path / "pack"
    assert fetch_images.build_pack(CATALOG, pack) == 0
    output = capsys.readouterr().out
    assert "2 of 3 items have an image: 2 downloaded" in output
    assert "no official image: Plexus" in output

    images = ItemImages(pack)
    assert len(images) == 2
    assert images.pixmap("de:/Lotus/Skana", 96).width() == 96
    assert images.pixmap("de:/Lotus/Skana", 96, 2.0).width() == 192
    assert images.pixmap("de:/Lotus/Plexus", 96) is None
    assert images.pixmap("unknown", 96) is None

    network.calls.clear()
    assert fetch_images.build_pack(CATALOG, pack) == 0
    assert [url for url, _ in network.calls if "/Icons/" in url] == []


def test_missing_requirements_stop_before_any_request(
    network, monkeypatch, tmp_path, capsys
) -> None:
    arguments = ["--catalog", str(tmp_path / "absent.json"), "--output", str(tmp_path)]
    assert fetch_images.main(arguments) == 1
    assert "run tools/build_catalog.py first" in capsys.readouterr().err
    monkeypatch.setattr(fetch_images, "supports_webp", lambda: False)
    assert fetch_images.main(arguments) == 1
    assert "qt6-imageformats" in capsys.readouterr().err
    assert network.calls == []


def test_changed_image_replaces_the_old_file(qtbot, network, tmp_path) -> None:
    pack = tmp_path / "pack"
    fetch_images.build_pack(CATALOG, pack)
    unrelated = pack / "keep-me.txt"
    unrelated.write_text("mine")
    changed = TEXTURE.replace("00_abc", "00_new")
    network.images[changed] = network.images.pop(TEXTURE)
    MANIFEST_CHANGED = {"Manifest": [record("/Lotus/Skana", changed)]}
    replacement = session_for(MANIFEST_CHANGED, network.images)
    network._handler = replacement._handler
    assert fetch_images.build_pack(CATALOG, pack) == 0
    names = {path.name for path in pack.iterdir()}
    assert names == {
        INDEX_NAME,
        "keep-me.txt",
        fetch_images.image_file_name(changed),
    }


def test_one_bad_image_does_not_lose_the_others(
    qtbot, network, tmp_path, capsys
) -> None:
    network.images[TEXTURE] = encoded()[:200]  # a truncated PNG
    pack = tmp_path / "pack"
    assert fetch_images.build_pack(CATALOG, pack) == 1
    assert "Skana.png" in capsys.readouterr().err
    images = ItemImages(pack)
    assert images.pixmap("de:/Lotus/Skana", 96) is None
    assert images.pixmap("de:/Lotus/Lex", 96) is not None


def test_oversized_source_image_is_refused() -> None:
    with pytest.raises(fetch_images.ImageError, match="size"):
        fetch_images.shrink(encoded(fetch_images.MAX_SOURCE_SIDE + 1))


# --- Loading -----------------------------------------------------------------


def write_pack(directory, images: object, payload: bytes | None = None) -> ItemImages:
    directory.mkdir(exist_ok=True)
    (directory / INDEX_NAME).write_text(
        json.dumps({"schema_version": 1, "images": images})
    )
    if payload is not None:
        (directory / FILE_NAME).write_bytes(payload)
    return ItemImages(directory)


def test_missing_pack_is_not_an_error(qtbot, tmp_path) -> None:
    images = ItemImages(tmp_path / "nothing")
    assert len(images) == 0
    assert images.pixmap("de:/Lotus/Skana", 96) is None


@pytest.mark.parametrize(
    "text", ["", "[]", "{", '{"schema_version": 2, "images": {}}', "[" * 100_000]
)
def test_damaged_index_is_ignored(qtbot, tmp_path, text) -> None:
    (tmp_path / INDEX_NAME).write_text(text)
    assert len(ItemImages(tmp_path)) == 0


def test_index_cannot_point_outside_the_pack(qtbot, tmp_path) -> None:
    secret = tmp_path / "secret.webp"
    secret.write_bytes(encoded(64, "WEBP"))
    images = write_pack(
        tmp_path / "pack",
        {"a": "../secret.webp", "b": str(secret), "c": 5, "d": "x.webp"},
    )
    assert len(images) == 0


@pytest.mark.parametrize(
    "payload", [None, b"not an image", encoded(1025, "WEBP"), encoded(64, "PNG")]
)
def test_unusable_image_falls_back_to_the_placeholder(
    qtbot, tmp_path, payload
) -> None:
    images = write_pack(tmp_path / "pack", {"a": FILE_NAME}, payload)
    assert images.pixmap("a", 96) is None
    assert images.pixmap("a", 96) is None
