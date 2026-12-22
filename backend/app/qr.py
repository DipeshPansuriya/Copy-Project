"""QR code as a PNG, written with the standard library.

qrcode only builds the module matrix here. Its PNG writers need an extra
package (Pillow or PyPNG); a black and white image needs neither.
"""

import struct
import zlib

import qrcode

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))


def qr_png(data: str, box_size: int = 10, border: int = 4) -> bytes:
    """Return a 1-bit grayscale PNG of the QR code for ``data``."""
    qr = qrcode.QRCode(border=border)
    qr.add_data(data)
    matrix = qr.get_matrix()  # includes the border
    width = len(matrix) * box_size
    stride = (width + 7) // 8
    scanlines = []
    for modules in matrix:
        # PNG grayscale: bit 1 is white. Pad the last byte on the right.
        bits = "".join(("0" if dark else "1") * box_size for dark in modules)
        packed = int(bits.ljust(stride * 8, "0"), 2).to_bytes(stride, "big")
        scanlines.append((b"\x00" + packed) * box_size)  # filter type 0
    header = struct.pack(">IIBBBBB", width, width, 1, 0, 0, 0, 0)
    return (
        _PNG_MAGIC
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b"".join(scanlines)))
        + _chunk(b"IEND", b"")
    )
