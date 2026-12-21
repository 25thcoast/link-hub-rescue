"""Test fixtures.  The official Corsair images are NOT in the repository: the tests read them from HUBRESCUE_FW_DIR or
./fw_cache_dev/ (LINKSYSTEMHUB.zip and LINKSYSTEMHUB_App.zip, exactly as downloaded from Corsair's CDN)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hubrescue import engine as E          # noqa: E402
from hubrescue import firmware as F        # noqa: E402
from hubrescue.link import Log             # noqa: E402

FW_DIR = os.environ.get("HUBRESCUE_FW_DIR") or os.path.join(ROOT, "fw_cache_dev")


def _stock(lay):
    p = os.path.join(FW_DIR, lay.package)
    if not os.path.exists(p):
        pytest.skip(f"{lay.package} not in {FW_DIR} (download it from {lay.url})")
    return F.from_file(lay, p)


@pytest.fixture(scope="session")
def stock3():
    return _stock(F.LEGACY)


@pytest.fixture(scope="session")
def stock4():
    return _stock(F.MODERN)


@pytest.fixture(scope="session")
def images(stock3, stock4):
    return {"3x": F.build_images(F.LEGACY, stock3), "4x": F.build_images(F.MODERN, stock4)}


@pytest.fixture
def mkctx(tmp_path):
    def make(bus, rivals=lambda: []):
        return E.Ctx(bus, Log(str(tmp_path / "session.log")), str(tmp_path / "data"), sleep=lambda s: None,
                     rivals=rivals)
    return make
