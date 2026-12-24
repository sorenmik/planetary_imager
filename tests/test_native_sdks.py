"""The bindings against the makers' real libraries, where they are here (scripts/fetch_sdks.py, or a library the
settings point at): every function the binding declares exists, and the calls that need no camera work. Skipped
for a library that is not here. (Whether a camera then works is the contract's job: --camera=<kind>.)"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.all_cameras


def _load(make):
    from planetary_imager.hardware.native import LibraryNotFound

    try:
        return make()
    except LibraryNotFound as e:
        pytest.skip(str(e).splitlines()[0])


def test_zwo_library():
    from planetary_imager.hardware.cameras.zwo import sdk

    s = _load(sdk.AsiSdk)
    assert s.version().count(",") >= 2 and s.num_cameras() >= 0 and s.has_serial


def test_playerone_library():
    from planetary_imager.hardware.cameras.playerone import sdk

    s = _load(sdk.PoaSdk)
    assert s.version().startswith("3.") and s.num_cameras() >= 0
    if s.num_cameras() == 0:
        with pytest.raises(sdk.PoaError, match="INVALID_INDEX"):
            s.camera_info(0)


@pytest.mark.parametrize("brand", ["toupcam", "altaircam", "omegonprocam", "mallincam", "nncam", "ogmacam",
                                   "bressercam", "starshootg", "tscam", "meadecam", "svbonycam"])
def test_touptek_library(brand):
    """toupcam, mallincam and svbonycam come with the app; the other brands' libraries cannot (no permission to pass
    them on): found only where the maker's software put it, or through <BRAND>_LIB."""
    from planetary_imager.hardware.cameras.touptek import sdk

    s = _load(lambda: sdk.ToupSdk(brand))
    assert s.version().startswith("5") or s.version().startswith("6") or s.version() == "?"
    assert isinstance(s.enum(), list)


def test_qhy_library():
    """Not included with the app (no licence to pass it on): found where QHY's software put it, or QHY_LIB."""
    from planetary_imager.hardware.cameras.qhy import sdk

    s = _load(sdk.QhySdk)
    assert s.version().count(".") == 2 and isinstance(s.scan(), list)


def test_svbony_library():
    """Not included with the app (no stated terms for passing it on): SVBONY's own install, or SVBONY_LIB."""
    from planetary_imager.hardware.cameras.svbony import sdk

    s = _load(sdk.SvbSdk)
    assert s.version() and s.num_cameras() >= 0
    assert s._restore is not None  # SVBRestoreDefaultParam
