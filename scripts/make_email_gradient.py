"""Render the brand blurred-conic gradient as a PNG for the email header.

Reproduces the website hero:
    conic-gradient(from 90deg at 50% 50%, #58ACC1, #DCA5EE, #89D8B0, #58ACC1)
    + blur(80px) + scale(1.2)

numpy does the math; the PNG is written with the stdlib (no Pillow needed).

    python scripts/make_email_gradient.py            # -> email_header_gradient.png (1200x300)
    python scripts/make_email_gradient.py W H BLUR    # custom size / blur radius
"""
import struct
import sys
import zlib

import numpy as np

A = (0x58, 0xAC, 0xC1)  # #58ACC1
B = (0xDC, 0xA5, 0xEE)  # #DCA5EE
C = (0x89, 0xD8, 0xB0)  # #89D8B0


def _blur_axis(a: np.ndarray, r: int, axis: int) -> np.ndarray:
    """Box blur (moving average, edge-padded) along one axis via cumulative sum."""
    a = np.moveaxis(a, axis, 0)
    n, k = a.shape[0], 2 * r + 1
    pad = np.pad(a, [(r, r)] + [(0, 0)] * (a.ndim - 1), mode="edge")
    csum = np.concatenate([np.zeros((1,) + a.shape[1:]), np.cumsum(pad, axis=0)], axis=0)
    out = (csum[k:k + n] - csum[0:n]) / k
    return np.moveaxis(out, 0, axis)


def box_blur(img: np.ndarray, r: int, passes: int = 3) -> np.ndarray:
    """Three box-blur passes ≈ a Gaussian blur."""
    for _ in range(passes):
        img = _blur_axis(img, r, axis=1)
        img = _blur_axis(img, r, axis=0)
    return img


def conic(w: int, h: int, scale: float = 1.2) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    dx = (xx - w / 2) / scale
    dy = (yy - h / 2) / scale
    # CSS conic 'from 90deg', clockwise from the top. atan2 here gives 0 at east,
    # so rotate to start at the top and run clockwise.
    ang = np.arctan2(dy, dx)
    t = ((ang + np.pi / 2) / (2 * np.pi)) % 1.0
    pos = [0.0, 1 / 3, 2 / 3, 1.0]
    r = np.interp(t, pos, [A[0], B[0], C[0], A[0]])
    g = np.interp(t, pos, [A[1], B[1], C[1], A[1]])
    b = np.interp(t, pos, [A[2], B[2], C[2], A[2]])
    return np.stack([r, g, b], axis=-1)


def write_png(path: str, arr: np.ndarray) -> None:
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    h, w, _ = arr.shape
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # filter type 0 (none)
        raw.extend(arr[y].tobytes())
    comp = zlib.compress(bytes(raw), 9)

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + typ + data
            + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)  # 8-bit RGB
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", comp) + chunk(b"IEND", b""))


def main() -> None:
    w = int(sys.argv[1]) if len(sys.argv) > 1 else 1200
    h = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    # Scale the blur radius with width so it looks like the site's 80px at hero size.
    blur = int(sys.argv[3]) if len(sys.argv) > 3 else max(8, w // 16)
    img = box_blur(conic(w, h), blur)
    out = "email_header_gradient.png"
    write_png(out, img)
    print(f"✓ wrote {out} ({w}x{h}, blur r={blur})")


if __name__ == "__main__":
    main()
