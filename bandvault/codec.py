"""BV01 frame encoding helpers.

Frame layout (all multi-byte integers are little-endian)::

    b"BV01"                         magic identifier (4 bytes)
    repeat 1024 times:
        u16 payload length L
        L payload bytes
    u32 CRC32                       zlib CRC32 over every preceding byte

A strip payload is either:

* ``L == 4096``: the raw 4096 strip bytes; or
* ``3 <= L <= 4095`` with ``L % 3 == 0``: ``L // 3`` run groups, each
  three bytes forming a little-endian 24-bit word::

      bits  0..11 : count - 1   (expansion length = low12 + 1, 1..4096)
      bits 12..19: run value    (one byte)
      bits 20..23: must be zero

  and the expanded runs must total exactly 4096 bytes.
"""

import struct
import zlib

MAGIC = b"BV01"
MAGIC_LEN = 4
N_STRIPS = 1024
PAGE_SIZE = 4096
N_PAGES = 1040
CRC_LEN = 4
LEN_LEN = 2

#: Maximum feed chunk size promised by the task.
MAX_FEED_CHUNK = 32 * 1024


def crc32_frame_prefix(prefix: bytes) -> int:
    """CRC32 (standard zlib/ISO-HDLC) of the bytes before the CRC field."""
    return zlib.crc32(prefix) & 0xFFFFFFFF


def rle_group(count: int, value: int) -> bytes:
    """Encode one 3-byte run group expanding to ``count`` copies of ``value``.

    ``count`` is in 1..4096 and ``value`` in 0..255; the high nibble is
    always zero by construction.
    """
    if not (1 <= count <= PAGE_SIZE):
        raise ValueError("run count must be in 1..4096")
    if not (0 <= value <= 0xFF):
        raise ValueError("run value must be a byte")
    word = ((count - 1) & 0x0FFF) | ((value & 0xFF) << 12)
    return struct.pack("<I", word)[:3]  # little-endian 24-bit


def rle_payload(groups) -> bytes:
    """Concatenate encoded run groups into a legal compressed payload."""
    payload = b"".join(rle_group(count, value) for count, value in groups)
    if len(payload) < 3 or len(payload) > PAGE_SIZE - 1 or len(payload) % 3:
        raise ValueError("illegal RLE payload length")
    total = sum(count for count, _ in groups)
    if total != PAGE_SIZE:
        raise ValueError(f"run groups expand to {total}, expected {PAGE_SIZE}")
    return payload


def frame_prefix_from_payloads(payloads) -> bytes:
    """Build the magic + 1024 length/payload records (CRC excluded)."""
    if len(payloads) != N_STRIPS:
        raise ValueError(f"frame must contain exactly {N_STRIPS} strips")
    out = bytearray(MAGIC)
    for payload in payloads:
        length = len(payload)
        if length == PAGE_SIZE:
            pass  # raw strip
        elif 3 <= length <= PAGE_SIZE - 1 and length % 3 == 0:
            pass  # RLE payload
        else:
            raise ValueError(f"illegal strip payload length {length}")
        out += struct.pack("<H", length)
        out += payload
    return bytes(out)


def frame_prefix(strips) -> bytes:
    """Build the prefix for 1024 raw 4096-byte strips."""
    payloads = []
    for strip in strips:
        if len(strip) != PAGE_SIZE:
            raise ValueError(f"raw strip must be {PAGE_SIZE} bytes")
        payloads.append(strip)
    return frame_prefix_from_payloads(payloads)


def encode_frame(strips, *, crc_override=None) -> bytes:
    """Encode 1024 raw strips into a complete BV01 frame with CRC32."""
    prefix = frame_prefix(strips)
    crc = crc32_frame_prefix(prefix)
    if crc_override is not None:
        crc = crc_override & 0xFFFFFFFF
    return prefix + struct.pack("<I", crc)


def encode_frame_from_payloads(payloads, *, crc_override=None) -> bytes:
    """Encode pre-built strip payloads (raw or RLE) into a BV01 frame."""
    prefix = frame_prefix_from_payloads(payloads)
    crc = crc32_frame_prefix(prefix)
    if crc_override is not None:
        crc = crc_override & 0xFFFFFFFF
    return prefix + struct.pack("<I", crc)


def flip_crc(frame: bytes, xor_mask: int = 0xFFFFFFFF) -> bytes:
    """Return a copy of a complete frame whose CRC field is corrupted."""
    if len(frame) < CRC_LEN:
        raise ValueError("frame too short to contain a CRC field")
    body, crc_field = frame[:-CRC_LEN], frame[-CRC_LEN:]
    (crc,) = struct.unpack("<I", crc_field)
    return body + struct.pack("<I", crc ^ (xor_mask & 0xFFFFFFFF))
