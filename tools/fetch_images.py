"""Build the local item image pack from the Digital Extremes Public Export.

Developer tool. It reads the bundled catalog, downloads the official
image of every item that has one, shrinks it, and writes the pack the
application reads offline::

    tenno_ledger/resources/item-images/index.json
    tenno_ledger/resources/item-images/<digest>.webp

The pack is git-ignored, like the catalog itself: the artwork belongs to
Digital Extremes, and redistributing it needs its own review. Images whose
source is unchanged are kept, so a second run only downloads what is new.
The index is written last; an interrupted run leaves the previous pack
usable and can simply be repeated.
"""

import argparse
import hashlib
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt  # noqa: E402
from PySide6.QtGui import QImage, QImageReader, QImageWriter  # noqa: E402

from tenno_ledger.data.fetch import (  # noqa: E402
    FetchError,
    fetch_image_manifest,
    fetch_item_image,
)
from tenno_ledger.ui.images import (  # noqa: E402
    IMAGE_FILE,
    INDEX_NAME,
    INDEX_SCHEMA_VERSION,
    PACK_DIR,
)
from tools.fetch_sources import USER_AGENT  # noqa: E402

CATALOG_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-v2.json"

IMAGE_SIDE = 256
WEBP_QUALITY = 82
# The export ships 512-pixel images; the bound only stops a file that
# declares a huge canvas.
MAX_SOURCE_SIDE = 2048
# Few enough to stay polite to a public content server.
WORKERS = 4


class ImageError(Exception):
    """A downloaded file is not a usable item image."""


def supports_webp() -> bool:
    """Whether Qt can write WebP; some distributions package it separately."""
    return QByteArray(b"webp") in QImageWriter.supportedImageFormats()


def item_textures(catalog: dict, textures: dict[str, str]) -> dict[str, str]:
    """Map catalog item ids to texture locations, by exact identifier."""
    found: dict[str, str] = {}
    for item in catalog["items"]:
        for external in item["external_ids"]:
            texture = textures.get(external["external_id"])
            if texture is not None:
                found[item["id"]] = texture
                break
    return found


def image_file_name(texture: str) -> str:
    """A safe file name that changes whenever the source image changes."""
    return hashlib.sha256(texture.encode("utf-8")).hexdigest()[:24] + ".webp"


def shrink(payload: bytes) -> bytes:
    """Decode one PNG and return it as a small WebP."""
    source = QBuffer()
    source.setData(QByteArray(payload))
    source.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(source, QByteArray(b"png"))
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > MAX_SOURCE_SIDE:
        raise ImageError(f"unexpected image size {size.width()}x{size.height()}")
    image = reader.read()
    if image.isNull():
        raise ImageError(f"cannot decode the image: {reader.errorString()}")
    small: QImage = image.scaled(
        QSize(IMAGE_SIDE, IMAGE_SIDE),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    target = QBuffer()
    target.open(QIODevice.OpenModeFlag.WriteOnly)
    if not small.save(target, "WEBP", WEBP_QUALITY):
        raise ImageError("cannot encode the image as WebP")
    return bytes(target.data().data())


def write_atomically(path: Path, payload: bytes) -> None:
    staged = path.with_name(path.name + ".part")
    staged.write_bytes(payload)
    os.replace(staged, path)


def build_pack(
    catalog: dict, pack_dir: Path, *, force: bool = False, workers: int = WORKERS
) -> int:
    """Download what is missing and rewrite the index; return an exit code."""
    with requests.Session() as session:
        textures = fetch_image_manifest(session, user_agent=USER_AGENT)
    wanted = item_textures(catalog, textures)
    pack_dir.mkdir(parents=True, exist_ok=True)

    pending = {
        image_file_name(texture): texture
        for texture in wanted.values()
        if force or not (pack_dir / image_file_name(texture)).is_file()
    }
    local = threading.local()

    def download(entry: tuple[str, str]) -> tuple[str, str | None]:
        name, texture = entry
        # requests does not promise that a Session is thread-safe.
        session = getattr(local, "session", None)
        if session is None:
            session = local.session = requests.Session()
        try:
            payload = fetch_item_image(session, texture, user_agent=USER_AGENT)
            write_atomically(pack_dir / name, shrink(payload))
        except (FetchError, ImageError, OSError) as exc:
            return name, str(exc)
        return name, None

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(download, pending.items()))
    failures = {name: error for name, error in results if error is not None}

    index = {
        item_id: image_file_name(texture)
        for item_id, texture in sorted(wanted.items())
        if (pack_dir / image_file_name(texture)).is_file()
    }
    write_atomically(
        pack_dir / INDEX_NAME,
        (
            json.dumps(
                {"schema_version": INDEX_SCHEMA_VERSION, "images": index},
                indent=1,
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8"),
    )
    # Only files this tool names itself are ever removed.
    kept = set(index.values())
    stale = [
        path
        for path in pack_dir.iterdir()
        if IMAGE_FILE.fullmatch(path.name) and path.name not in kept
    ]
    for path in stale:
        path.unlink()

    names = {item["id"]: item["name"] for item in catalog["items"]}
    missing = sorted(names[item_id] for item_id in names if item_id not in wanted)
    size = sum((pack_dir / name).stat().st_size for name in kept)
    print(
        f"{len(index)} of {len(names)} items have an image: "
        f"{len(pending) - len(failures)} downloaded, "
        f"{len(kept) - len(pending) + len(failures)} kept, "
        f"{len(stale)} removed, {size / 1e6:.1f} MB"
    )
    if missing:
        print(f"no official image: {', '.join(missing)}")
    for name, error in sorted(failures.items()):
        print(f"failed {pending[name]}: {error}", file=sys.stderr)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the item image pack.")
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--output", type=Path, default=PACK_DIR)
    parser.add_argument(
        "--force", action="store_true", help="download every image again"
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if not supports_webp():
        print(
            "Qt cannot write WebP images: install the Qt image formats plugin "
            "(qt6-imageformats on Arch Linux)",
            file=sys.stderr,
        )
        return 1
    try:
        catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    except OSError as exc:
        print(
            f"cannot read the catalog ({exc}); run tools/build_catalog.py first",
            file=sys.stderr,
        )
        return 1
    try:
        return build_pack(catalog, args.output, force=args.force)
    except FetchError as exc:
        print(f"image fetch failed: {exc}", file=sys.stderr)
        print("the image pack was not changed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
