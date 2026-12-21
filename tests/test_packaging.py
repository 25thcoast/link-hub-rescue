"""The packaged exe must keep every standard-library module the program needs (an excluded `email` once crashed it at start-up)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spec_does_not_exclude_modules_urllib_needs():
    spec = (ROOT / "LINK-Hub-Rescue.spec").read_text()
    excludes = set(re.findall(r'"([\w.]+)"', re.search(r"excludes=\[(.*?)\]", spec, re.S).group(1)))
    needed = {"email", "http", "http.client", "urllib", "urllib.request", "ssl", "socket", "zipfile", "tkinter", "hid"}
    assert not (excludes & needed), excludes & needed


def test_fetch_firmware_flag_downloads_and_verifies_with_a_fake_opener(tmp_path, monkeypatch):
    """--fetch-firmware must loop the layouts and report PASS/FAIL per layout (the real network check runs in the built exe)."""
    from hubrescue import firmware as F, main as M

    calls = []

    def fake_download(lay, *a, **k):
        calls.append(lay.key)
        return b"x" * lay.size

    monkeypatch.setattr(F, "download", fake_download)
    monkeypatch.setattr(F, "build_images", lambda lay, stock: {})
    assert M.main(["--fetch-firmware", "--data-dir", str(tmp_path)]) == 0
    assert sorted(calls) == sorted(F.LAYOUTS)
    assert "PASS" in (tmp_path / "fetch-firmware.txt").read_text()
