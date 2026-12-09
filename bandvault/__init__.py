"""bandvault — 1040-page strip vault for the BV01 frame protocol.

Public contract implemented here (see the task specification):

* ``Session(d)`` where ``d`` is a device with 1040 pages of 4096 bytes,
  indexed from 0, exposing ``read(i) -> bytes`` and ``write(i, b)`` for
  whole pages.
* ``Session.feed(bytes)`` streams frame bytes (callers may split into
  chunks of at most 32 KiB; any fragmentation is accepted).
* ``Session.end()`` finalizes a frame and returns one of:
  ``"ok"``  — good frame whose union with the current image has at most
              1040 distinct raw strips; image is swapped;
  ``"full"``— good frame but the union would exceed 1040 distinct strips;
              the current image is kept;
  ``"bad"`` — bad magic / illegal length / bad run / truncation / trailing
              bytes / CRC mismatch; the current image is kept.
* ``Session.read(i)`` returns the current image's strip ``i`` (0..1023) as
  raw 4096 bytes, ``None`` when no image exists yet, and raises
  ``ValueError`` for out-of-range strip numbers.

While a frame has not been finalized, ``read`` keeps serving the previous
committed image.  All strip storage lives in the device pages; the Python
heap only holds compact maps/indexes and at most one working strip.
"""

from .device import PageDevice
from .session import (
    BAD,
    FULL,
    MAGIC,
    N_PAGES,
    N_STRIPS,
    OK,
    PAGE_SIZE,
    Session,
)
from .codec import (
    crc32_frame_prefix,
    encode_frame,
    encode_frame_from_payloads,
    flip_crc,
    frame_prefix,
    frame_prefix_from_payloads,
    rle_group,
    rle_payload,
)

__version__ = "1.0.0"

__all__ = [
    "Session",
    "PageDevice",
    "encode_frame",
    "encode_frame_from_payloads",
    "frame_prefix",
    "frame_prefix_from_payloads",
    "crc32_frame_prefix",
    "rle_group",
    "rle_payload",
    "flip_crc",
    "MAGIC",
    "N_STRIPS",
    "PAGE_SIZE",
    "N_PAGES",
    "OK",
    "BAD",
    "FULL",
]
