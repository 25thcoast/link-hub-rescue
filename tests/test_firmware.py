"""Firmware pins: only Corsair's exact official images are accepted, the repair images must reproduce the pins."""
import io
import struct
import zipfile

import pytest

from hubrescue import firmware as F
from hubrescue import protocol as P


def test_legacy_patch_is_azurionte_exactly(stock3):
    im = F.build_images(F.LEGACY, stock3)
    stock, fix = im["stock"][0], im["fix"][0]
    assert fix[0xD796:0xD79C] == bytes.fromhex("002303700020")
    assert struct.unpack_from("<I", fix, 0x200)[0] == 0x54644B7E
    assert P.crc32_mpeg2(stock) == 0x3A1A3CA5 and P.crc32_mpeg2(fix) == 0x83B8A99F
    assert F.sha512_b64(fix).startswith("YZMNhxMz3j5r")
    assert [i for i in range(F.LEGACY.size) if stock[i] != fix[i]] == \
        [0x200, 0x201, 0x202, 0x203, 0xD796, 0xD797, 0xD798, 0xD799, 0xD79B]


def test_modern_failsafe_reproduces_pins(stock4):
    im = F.build_images(F.MODERN, stock4)
    stock, fix = im["stock"][0], im["fix"][0]
    assert P.crc32_mpeg2(stock) == 0x57C004CA and P.crc32_mpeg2(fix) == 0x2B07707B
    assert struct.unpack_from("<I", fix, 0x200)[0] == 0x7A94CB34
    diff = [i for i in range(F.MODERN.size) if stock[i] != fix[i]]
    assert len(diff) == 53 and diff[:4] == [0x200, 0x201, 0x202, 0x203]
    assert fix[0x2B380 - 0x18000:0x2B38A - 0x18000] == bytes.fromhex("14b10098002404700020")      # P1a
    assert fix[0x30A5C - 0x18000:0x30A5E - 0x18000] == bytes.fromhex("09d0")                     # P4 NOT applied


def test_packetisation(images):
    for key, n, last in (("3x", 1821, 125), ("4x", 2061, 9)):
        img, crc = images[key]["stock"]
        pk, a = F.flash_packets(img, crc)
        assert len(pk) == n == F.LAYOUTS[key].packets                  # kit: 1821 (3.4.587) / 2061 (4.1.656)
        assert len(pk[-1][1]) == last
        f0 = P.build_frame(*pk[0], P.LDR_OUT)
        assert f0[:9] == bytes([0, 0, 1, 6, 1]) + struct.pack("<I", len(img)) and f0[9:] == img[:120]


def _zip(name, data):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, data)
    return b.getvalue()


def test_wrong_firmware_refused(stock3, stock4, images, tmp_path):
    bad = [bytes(F.LEGACY.size), stock3[:-1] + bytes([stock3[-1] ^ 1]), images["3x"]["fix"][0], stock4]
    for b in bad:
        with pytest.raises(P.Abort):
            F.extract(F.LEGACY, b)
    with pytest.raises(P.Abort):
        F.extract(F.MODERN, images["4x"]["fix"][0])                  # our own repair image is never "official"
    with pytest.raises(P.Abort):
        F.extract(F.LEGACY, _zip("other.bin", stock3))                 # wrong entry name
    with pytest.raises(P.Abort):
        F.extract(F.MODERN, _zip(F.MODERN.entry, stock3))              # 3.x bytes under the 4.x name
    assert F.extract(F.LEGACY, _zip(F.LEGACY.entry, stock3)) == stock3
    p = tmp_path / "x.zip"
    p.write_bytes(_zip(F.LEGACY.entry, stock3))
    assert F.from_file(F.LEGACY, str(p)) == stock3
    with pytest.raises(P.Abort):
        F.store(str(tmp_path), F.LEGACY, stock4)
    # a tampered cache file is ignored, not used
    (tmp_path / F.LEGACY.entry).write_bytes(stock3[:-1] + b"\0")
    assert F.load_cached(str(tmp_path), F.LEGACY) is None


class _Resp:
    def __init__(self, data, length=None):
        self.b, self.headers = io.BytesIO(data), {"Content-Length": str(length if length is not None else len(data))}

    def read(self, n):
        return self.b.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_download_verified_and_limited(stock3):
    z = _zip(F.LEGACY.entry, stock3)
    assert F.download(F.LEGACY, opener=lambda req, timeout: _Resp(z)) == stock3
    with pytest.raises(P.Abort, match="larger"):
        F.download(F.LEGACY, opener=lambda req, timeout: _Resp(z, length=10 ** 8))
    with pytest.raises(P.Abort):
        F.download(F.LEGACY, opener=lambda req, timeout: _Resp(_zip(F.LEGACY.entry, bytes(F.LEGACY.size))))

    def boom(req, timeout):
        raise OSError("offline")
    with pytest.raises(P.Abort, match="download failed"):
        F.download(F.LEGACY, opener=boom)
    assert F.LEGACY.url == "https://www3.corsair.com/software/CUE_V5/public/fw/LINKSYSTEMHUB.zip"
    assert F.MODERN.url == "https://www3.corsair.com/software/CUE_V5/public/fw/LINKSYSTEMHUB_App.zip"
