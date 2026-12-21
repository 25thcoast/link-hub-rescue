"""The packaged exe must keep every standard-library module the program needs (an excluded `email` once crashed it at start-up)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_spec_does_not_exclude_modules_urllib_needs():
    spec = (ROOT / "LINK-Hub-Rescue.spec").read_text()
    excludes = set(re.findall(r'"([\w.]+)"', re.search(r"excludes=\[(.*?)\]", spec, re.S).group(1)))
    needed = {"email", "http", "http.client", "urllib", "urllib.request", "ssl", "socket", "zipfile", "tkinter", "hid"}
    assert not (excludes & needed), excludes & needed
