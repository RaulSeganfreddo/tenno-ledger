"""Item images from the local pack built by tools/fetch_images.py.

The application never downloads an image. A missing or damaged pack is
not an error: items without an image get a drawn placeholder instead.
"""

import json
import logging
import re
from importlib.resources import files as resource_files
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImageReader, QPixmap, QPixmapCache

logger = logging.getLogger(__name__)

PACK_DIR = Path(str(resource_files("tenno_ledger"))) / "resources" / "item-images"
INDEX_NAME = "index.json"
INDEX_SCHEMA_VERSION = 1
IMAGE_FILE = re.compile(r"[0-9a-f]{24}\.webp")
MAX_INDEX_BYTES = 2 * 1024 * 1024
MAX_IMAGE_SIDE = 1024
# Holds every image at grid size on a normal display; Qt drops the least
# recently used ones beyond that.
CACHE_KIB = 64 * 1024


class ItemImages:
    """Loads, scales, and caches item images by catalog item id."""

    def __init__(self, pack_dir: Path = PACK_DIR):
        self._pack_dir = Path(pack_dir)
        self._files = _read_index(self._pack_dir / INDEX_NAME)
        self._broken: set[str] = set()
        if QPixmapCache.cacheLimit() < CACHE_KIB:
            QPixmapCache.setCacheLimit(CACHE_KIB)

    def __len__(self) -> int:
        return len(self._files)

    def pixmap(self, item_id: str, side: int, ratio: float = 1.0) -> QPixmap | None:
        """The item's image fitted into side x side, or None."""
        name = self._files.get(item_id)
        if name is None or name in self._broken:
            return None
        pixels = max(1, round(side * ratio))
        key = f"item-image/{self._pack_dir}/{name}/{pixels}"
        pixmap = QPixmap()
        if not QPixmapCache.find(key, pixmap):
            pixmap = self._load(name, pixels)
            if pixmap is None:
                self._broken.add(name)
                return None
            QPixmapCache.insert(key, pixmap)
        pixmap.setDevicePixelRatio(ratio)
        return pixmap

    def _load(self, name: str, pixels: int) -> QPixmap | None:
        reader = QImageReader(str(self._pack_dir / name), b"webp")
        size = reader.size()
        if not size.isValid() or max(size.width(), size.height()) > MAX_IMAGE_SIDE:
            logger.warning("item image %s is missing or has an invalid size", name)
            return None
        image = reader.read()
        if image.isNull():
            logger.warning("item image %s cannot be read", name)
            return None
        return QPixmap.fromImage(
            image.scaled(
                QSize(pixels, pixels),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


def _read_index(path: Path) -> dict[str, str]:
    """{item id: file name}, keeping only names this pack format can hold."""
    try:
        with path.open("rb") as handle:
            payload = handle.read(MAX_INDEX_BYTES + 1)
    except OSError:
        logger.info("no item image pack installed")
        return {}
    try:
        if len(payload) > MAX_INDEX_BYTES:
            raise ValueError("the index is too large")
        data = json.loads(payload)
        if (
            not isinstance(data, dict)
            or data.get("schema_version") != INDEX_SCHEMA_VERSION
            or not isinstance(data.get("images"), dict)
        ):
            raise ValueError("unknown index format")
    except (ValueError, RecursionError) as exc:
        logger.warning("item image index ignored: %s", exc)
        return {}
    return {
        item_id: name
        for item_id, name in data["images"].items()
        if isinstance(name, str) and IMAGE_FILE.fullmatch(name)
    }
