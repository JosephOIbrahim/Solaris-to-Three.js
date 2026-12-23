"""Just enough image code to pack roughness and metallic maps into glTF's one texture.

glTF reads roughness from green and metallic from blue of a single image; USD usually has two
files. Pillow does the decoding when it is installed. Without it, the standard library reads
ordinary PNGs, so the core still has no dependency; a JPEG then cannot be packed and the profile
reports it.
"""
from __future__ import annotations

import functools
import struct
import zlib
from pathlib import Path

try:
    from PIL import Image as _pil
except ImportError:
    _pil = None

_PNG = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_INDEX = {"r": 0, "g": 1, "b": 2, "a": 3}


def _chunks(data: bytes):
    at = 8
    while at + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        yield kind, data[at + 8:at + 8 + size]
        at += 12 + size


def _header(path: Path):
    with open(path, "rb") as fh:
        head = fh.read(33)
    if len(head) < 33 or head[:8] != _PNG:
        return None
    return struct.unpack(">IIBBBBB", head[16:29])  # width, height, depth, type, -, -, interlace


def can_decode(path: Path) -> bool:
    if not Path(path).is_file():
        return False
    if _pil is not None:
        return True
    head = _header(path)
    return bool(head and head[2] in (8, 16) and head[3] in _CHANNELS and head[6] == 0)


def is_grey(path: Path) -> bool:
    """True for a PNG that stores one grey channel: r, g and b then all read the same."""
    head = _header(path) if Path(path).is_file() else None
    return bool(head and head[3] in (0, 4))


def _rows(data: bytes, stride: int, bpp: int, height: int):
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind, row = data[start], bytearray(data[start + 1:start + 1 + stride])
        if kind == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif kind == 2:
            row = bytearray((a + b) & 255 for a, b in zip(row, previous))
        elif kind == 3:
            for i in range(stride):
                row[i] = (row[i] + (((row[i - bpp] if i >= bpp else 0) + previous[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a, b = (row[i - bpp] if i >= bpp else 0), previous[i]
                c = previous[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        yield row
        previous = row


def read_channel(path: Path, channel: str) -> tuple[int, int, bytes]:
    """(width, height, one byte per pixel) for one channel. Grey images answer for r, g and b."""
    index = _INDEX.get(channel, 0)
    if _pil is not None:
        with _pil.open(path) as image:
            plane = image.convert("RGBA").getchannel(index)
            return plane.width, plane.height, plane.tobytes()
    data = Path(path).read_bytes()
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    palette, idat = b"", b""
    for name, body in _chunks(data):
        if name == b"PLTE":
            palette = body
        elif name == b"IDAT":
            idat += body
    size, n = depth // 8, _CHANNELS[kind]
    bpp = size * n
    if kind in (0, 4):
        offset = 0 if index < 3 else (1 if kind == 4 else None)
    elif kind == 2:
        offset = index if index < 3 else None
    else:
        offset = index
    if offset is None:  # no alpha in the file: opaque
        return width, height, b"\xff" * (width * height)
    out = bytearray()
    for row in _rows(zlib.decompress(idat), width * bpp, bpp, height):
        if kind == 3:
            out += bytes(palette[p * 3 + index] if index < 3 else 255 for p in row)
        else:
            out += row[offset * size::bpp]
    return width, height, bytes(out)


def average(path: Path) -> tuple[float, float, float] | None:
    """The mean colour of an sRGB image, in linear light. None when it cannot be decoded here, or when
    it is so big that decoding it without Pillow would hold Houdini up."""
    if not can_decode(path) or (_pil is None and _header(path)[0] * _header(path)[1] > 1 << 20):
        return None
    return _average(str(path), Path(path).stat().st_mtime_ns)


@functools.lru_cache(maxsize=256)  # the report and the writer both ask
def _average(path: str, _changed: int):
    try:
        if _pil is not None:
            with _pil.open(path) as image:
                image.draft("RGB", (256, 256))
                planes = image.convert("RGB")
                planes.thumbnail((256, 256))
                counts = planes.histogram()
        else:
            counts = []
            for channel in "rgb":
                plane = read_channel(path, channel)[2]
                counts += [plane.count(v) for v in range(256)]
    except (OSError, ValueError, struct.error, zlib.error, IndexError):
        return None
    linear = [v / 255 / 12.92 if v <= 10 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in range(256)]
    return tuple(sum(n * linear[v] for v, n in enumerate(counts[256 * c:256 * (c + 1)])) / max(1, sum(counts[256 * c:256 * (c + 1)]))
                 for c in range(3))


def write_rgb(width: int, height: int, rgb: bytes) -> bytes:
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    stride = width * 3
    raw = b"".join(b"\0" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    return (_PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _fit(plane, width: int, height: int) -> bytes:
    w, h, data = plane
    if (w, h) == (width, height):
        return data
    columns = [x * w // width for x in range(width)]  # nearest: these are data maps, not pictures
    return b"".join(bytes(data[(y * h // height) * w + x] for x in columns) for y in range(height))


def pack_roughness_metallic(rough, metal) -> bytes:
    """A PNG with roughness in green and metallic in blue. Each argument is (path, channel) or None;
    None writes 1.0, so the material's constant factor passes through."""
    planes = [read_channel(*ref) if ref else None for ref in (rough, metal)]
    width = max(p[0] for p in planes if p)
    height = max(p[1] for p in planes if p)
    full = b"\xff" * (width * height)
    rgb = bytearray(full * 3)
    for offset, plane in zip((1, 2), planes):
        rgb[offset::3] = _fit(plane, width, height) if plane else full
    return write_rgb(width, height, bytes(rgb))
