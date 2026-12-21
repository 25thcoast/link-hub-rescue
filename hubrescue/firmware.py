"""Corsair's public hub firmware: download, pin, patch in memory, packetise.

This program never ships Corsair's binaries.  It downloads Corsair's own public package at run time (or takes a file the
user already downloaded), accepts ONLY the exact official image (SHA-512 pinned), builds the temporary repair image in
memory and accepts it ONLY if it reproduces the pinned SHA-512 and CRCs.  Anything else is refused.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import struct
import urllib.request
import zipfile
from typing import Dict, List, Optional, Tuple

from . import protocol as P
from .protocol import Abort

CDN = "https://www3.corsair.com/software/CUE_V5/public/fw/"
MAX_DOWNLOAD = 4 * 1024 * 1024


class Layout:
    """One firmware line: where the app lives, which loader writes it, and every pinned fact."""

    def __init__(self, key, name, package, entry, version, size, base, stock_sha, stock_icrc, stock_tcrc,
                 patches, fix_sha, fix_icrc, fix_tcrc, diff_count, loader, loader_mode, enter_mode):
        self.key, self.name, self.package, self.entry, self.version = key, name, package, entry, version
        self.size, self.base = size, base
        self.stock_sha, self.stock_icrc, self.stock_tcrc = stock_sha, stock_icrc, stock_tcrc
        self.patches = patches                      # [(file offset, before, after)]
        self.fix_sha, self.fix_icrc, self.fix_tcrc, self.diff_count = fix_sha, fix_icrc, fix_tcrc, diff_count
        self.loader, self.loader_mode, self.enter_mode = loader, loader_mode, enter_mode

    @property
    def url(self) -> str:
        return CDN + self.package

    @property
    def packets(self) -> int:
        return 1 + -(-(self.size - P.FIRST_CHUNK) // P.CHUNK)


def _p4(addr: int, before: str, after: str) -> Tuple[int, bytes, bytes]:
    return addr - 0x18000, bytes.fromhex(before), bytes.fromhex(after)


# Old layout: application 3.x at 0xC000, primary loader 0.3.12 only.  azurionte's 6-byte patch (TECHNICAL-RECOVERY.txt).
LEGACY = Layout(
    "3x", "3.x (old layout, no secondary loader)", "LINKSYSTEMHUB.zip", "KellyCC_App_v3.4.587.bin", "3.4.587",
    225800, 0xC000,
    "G/U/4fAaDzd8YW/BVDZ04c+4ZETy3Diz59gZEauhAsM4ibAVTcnBEca9v4aayFEt9fg2PRHdAgcnreC4tceP2g==", 0xF0F1F2EC, 0x3A1A3CA5,
    [(0xD796, bytes.fromhex("01F049FC0028"), bytes.fromhex("002303700020"))],
    "YZMNhxMz3j5rmFpkY3fhlpTpR1RjT5zGFTAKQb3e7b8omQLgNNgMPjeOnlnhXytE4WIGrlz49FsWEu2LNg1qSQ==", 0x54644B7E, 0x83B8A99F,
    9, "primary", P.MODE_PRIMARY, P.MODE_PRIMARY)

# New layout: application 4.x at 0x18000, secondary loader 1.2.27 at 0xC000.  The 10-patch fail-safe set
# (Prism notes/icue_hw/hardened_firmware/patches.json, P1a-f, P2, P3a-c; optional P4 is NOT applied).
MODERN = Layout(
    "4x", "4.x (new layout, secondary loader)", "LINKSYSTEMHUB_App.zip", "KellyCC_App_v4.1.656.bin", "4.1.656",
    255444, 0x18000,
    "J16cA4r+ZfSXYdo318JihwYVCaFtdtPCRzQsNxFQGFgo0te5tIBa226xvzm1OFQGVyMYAV7k43eFtGji1btssQ==", 0xF55EE560, 0x57C004CA,
    [_p4(0x2B380, "002808bf6ff007042046", "14b10098002404700020"),   # P1a  unreadable list -> empty list, return 0
     _p4(0x2B39A, "6ff00204", "002400bf"),                           # P1b  file missing/uncreatable -> 0
     _p4(0x2B3BC, "6ff00304", "002400bf"),                           # P1c  cannot open -> 0
     _p4(0x2B3B6, "6ff00404", "002400bf"),                           # P1d  shorter than header -> 0
     _p4(0x2B3D8, "6ff00604", "002400bf"),                           # P1e  header read short -> 0
     _p4(0x2B3F0, "6ff04704", "002400bf"),                           # P1f  bad header magic -> 0
     _p4(0x29A98, "40f0c580", "aff30080"),                           # P2   failed list rewrite no longer latches FAULT
     _p4(0x2C7D0, "0aa801f0cdf80028", "00238df8d832d2e7"),           # P3a  reset no longer aborts on a bad list
     _p4(0x2C75A, "6ff00205", "14e000bf"),                           # P3b  reset: missing file -> format
     _p4(0x2C7BA, "6ff00305", "e4e700bf")],                          # P3c  reset: unopenable file -> format
    "+MoZacRbCYcBcO0A5fNmoEoeaCc6k/6ukH8JFUwvK5wPjKTc3L0D5gdmfRVhoLFZtTqRVnEXCMyua2yHDbWUFQ==", 0x7A94CB34, 0x2B07707B,
    53, "secondary", P.MODE_SECONDARY, P.MODE_SECONDARY)

LAYOUTS = {LEGACY.key: LEGACY, MODERN.key: MODERN}


def sha512_b64(b: bytes) -> str:
    return base64.b64encode(hashlib.sha512(b).digest()).decode()


def _check_header(lay: Layout, b: bytes) -> None:
    stack, reset = struct.unpack_from("<II", b, 0)
    if stack != 0x20030000 or not (lay.base + 1 <= reset < lay.base + len(b)) or not reset & 1:
        raise Abort("image vectors invalid")
    if struct.unpack_from("<I", b, 0x208)[0] != lay.base:
        raise Abort(f"image header base is not 0x{lay.base:X}")


def verify_official(lay: Layout, stock: bytes) -> None:
    if len(stock) != lay.size or sha512_b64(stock) != lay.stock_sha:
        raise Abort(f"this is not Corsair's official {lay.entry} (length/SHA-512 mismatch); refused")
    _check_header(lay, stock)
    if struct.unpack_from("<I", stock, 0x200)[0] != lay.stock_icrc or P.crc32_mpeg2(stock, True) != lay.stock_icrc:
        raise Abort("official image internal CRC mismatch")
    if P.crc32_mpeg2(stock) != lay.stock_tcrc:
        raise Abort("official image transport CRC mismatch")


def build_images(lay: Layout, stock: bytes) -> Dict[str, Tuple[bytes, int]]:
    """{'stock': (bytes, transport crc), 'fix': (...)}.  Every fact pinned; any mismatch raises Abort."""
    verify_official(lay, stock)
    p = bytearray(stock)
    allowed = set(range(0x200, 0x204))
    for off, before, after in lay.patches:
        if bytes(p[off:off + len(before)]) != before or len(before) != len(after):
            raise Abort(f"patch site 0x{off:X} differs from the record")
        p[off:off + len(after)] = after
        allowed.update(range(off, off + len(after)))
    struct.pack_into("<I", p, 0x200, P.crc32_mpeg2(bytes(p), True))
    fix = bytes(p)
    if struct.unpack_from("<I", fix, 0x200)[0] != lay.fix_icrc:
        raise Abort("repair image internal CRC mismatch")
    if P.crc32_mpeg2(fix) != lay.fix_tcrc or sha512_b64(fix) != lay.fix_sha:
        raise Abort("repair image transport CRC / SHA-512 mismatch")
    _check_header(lay, fix)
    diff = [i for i in range(lay.size) if stock[i] != fix[i]]
    if len(diff) != lay.diff_count or not all(i in allowed for i in diff):
        raise Abort("repair image differs outside the patch sites / CRC field")
    return {"stock": (stock, lay.stock_tcrc), "fix": (fix, lay.fix_tcrc)}


def flash_packets(image: bytes, transport_crc: int) -> Tuple[List[Tuple[int, bytes]], bytes]:
    """[(cmd, args)] for WRITE_BEGIN + WRITEs sized for the 129-byte loader report, and the APPLY args."""
    pk = [(P.WRITE_BEGIN, bytes([P.BUF]) + struct.pack("<I", len(image)) + image[:P.FIRST_CHUNK])]
    off = P.FIRST_CHUNK
    while off < len(image):
        pk.append((P.WRITE, bytes([P.BUF]) + image[off:off + P.CHUNK]))
        off += P.CHUNK
    if b"".join(a[5:] if c == P.WRITE_BEGIN else a[1:] for c, a in pk) != image:
        raise Abort("packetisation does not reproduce the image")
    return pk, P.apply_args(transport_crc)


# ------------------------------------------------------------------------------------------------ acquisition
def extract(lay: Layout, data: bytes) -> bytes:
    """Official .bin from a package zip (exact entry name, size checked before reading) or a raw .bin."""
    if data[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise Abort("the file is not a valid zip")
        infos = [i for i in z.infolist() if i.filename == lay.entry]
        if len(infos) != 1 or infos[0].file_size != lay.size:
            raise Abort(f"the package does not contain exactly one {lay.entry} of {lay.size} bytes")
        data = z.read(infos[0])
    verify_official(lay, data)
    return data


def cache_path(cache_dir: str, lay: Layout) -> str:
    return os.path.join(cache_dir, lay.entry)


def load_cached(cache_dir: str, lay: Layout) -> Optional[bytes]:
    try:
        with open(cache_path(cache_dir, lay), "rb") as fh:
            data = fh.read(lay.size + 1)
        verify_official(lay, data)
        return data
    except (OSError, Abort):
        return None


def store(cache_dir: str, lay: Layout, stock: bytes) -> str:
    verify_official(lay, stock)
    os.makedirs(cache_dir, exist_ok=True)
    p = cache_path(cache_dir, lay)
    with open(p, "wb") as fh:
        fh.write(stock)
    return p


def from_file(lay: Layout, path: str) -> bytes:
    with open(path, "rb") as fh:
        data = fh.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise Abort("file too large to be the hub package")
    return extract(lay, data)


def download(lay: Layout, opener=urllib.request.urlopen, progress=lambda done, total: None) -> bytes:
    """Fetch Corsair's public package over HTTPS and return the verified official image.  The archive itself is NOT
    pinned (Corsair re-published LINKSYSTEMHUB.zip on 2026-11-27 with a byte-identical .bin); the image inside is."""
    req = urllib.request.Request(lay.url, headers={"User-Agent": "LINK-Hub-Rescue"})
    try:
        with opener(req, timeout=30) as r:
            total = int(r.headers.get("Content-Length") or 0)
            if total > MAX_DOWNLOAD:
                raise Abort("download larger than expected; refused")
            buf = bytearray()
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_DOWNLOAD:
                    raise Abort("download larger than expected; refused")
                progress(len(buf), total)
    except Abort:
        raise
    except Exception as e:
        raise Abort(f"download failed ({type(e).__name__}: {e}). Use 'I already downloaded the file' instead.")
    return extract(lay, bytes(buf))
