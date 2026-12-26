"""The full catalog is built locally, so a fresh clone does not have it."""

from importlib.resources import files as resource_files

import pytest

from tenno_ledger.services.catalog import BUNDLED_SNAPSHOT_PATH

needs_built_catalog = pytest.mark.skipif(
    not resource_files("tenno_ledger").joinpath(BUNDLED_SNAPSHOT_PATH).is_file(),
    reason="the full catalog is not built; see Install in the README",
)
