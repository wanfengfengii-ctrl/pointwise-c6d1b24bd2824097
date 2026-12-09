"""Streaming BV01 Session with a device-backed deduplicated strip pool.

Memory design (the task bounds the tracemalloc peak increment of the
Session -> strip-verification window to 256 KiB):

* The 1040 device pages are the *only* place strip bytes are stored.  The
  Session never keeps a 1024 x 4096 image in Python heap.
* ``_image`` / ``_pending_map`` are ``array('H')`` maps of strip number to
  page id (2 KiB each).
* The dedup index uses a CRC32 filter plus a full-byte compare, so equality
  is always judged by complete bytes.  In the common case each filter key is
  one compact ``dict[int, int]`` entry; genuine filter collisions use a
  small side list.
* Frame parsing is incremental: ``feed`` drains complete records from a
  small reassembly buffer and never buffers a whole frame.
* A frame is staged into freshly allocated free pages while parsing.  The
  committed image and its pages/index are untouched until ``end()`` returns
  ``ok``; on ``bad``/``full`` every page allocated for the pending frame is
  returned to the free pool.
"""

import struct
import zlib
from array import array

from .codec import (
    CRC_LEN,
    LEN_LEN,
    MAGIC,
    MAGIC_LEN,
    N_PAGES,
    N_STRIPS,
    PAGE_SIZE,
)

OK = "ok"
BAD = "bad"
FULL = "full"

_PHASE_MAGIC = 0
_PHASE_LEN = 1
_PHASE_PAYLOAD = 2
_PHASE_CRC = 3


class _PageIndex:
    """Exact strip-content -> device-page index.

    The CRC32 is only a filter: a match is confirmed by comparing the full
    4096-byte strip against the page.  A filter key lives in exactly one of
    ``_single`` (one page, stored as a plain int) or ``_multi`` (several
    pages when the filter collides between distinct contents).
    """

    __slots__ = ("d", "_single", "_multi")

    def __init__(self, d):
        self.d = d
        self._single = {}
        self._multi = {}

    def find(self, key: int, strip: bytes):
        """Return a page id holding exactly ``strip``, else ``None``."""
        pages = self._multi.get(key)
        if pages is not None:
            for page in pages:
                if bytes(self.d.read(page)) == strip:
                    return page
            return None
        page = self._single.get(key)
        if page is None:
            return None
        if bytes(self.d.read(page)) == strip:
            return page
        # Filter collision between two different strips: keep both pages.
        self._single.pop(key, None)
        self._multi[key] = [page]
        return None

    def add(self, key: int, page: int) -> None:
        """Record that ``page`` holds a strip with filter ``key``."""
        if key in self._multi:
            self._multi[key].append(page)
            return
        old = self._single.pop(key, None)
        if old is None:
            self._single[key] = page
        else:
            self._multi[key] = [old, page]

    def merge_from(self, other: "_PageIndex") -> None:
        for key, page in other._single.items():
            self.add(key, page)
        for key, pages in other._multi.items():
            for page in pages:
                self.add(key, page)

    def __len__(self) -> int:
        return len(self._single) + sum(len(v) for v in self._multi.values())


class Session:
    """A serial BV01 frame receiver bound to a 1040-page device ``d``."""

    def __init__(self, d, *, n_strips: int = N_STRIPS,
                 page_size: int = PAGE_SIZE, n_pages: int = N_PAGES):
        self.d = d
        self.n_strips = n_strips
        self.page_size = page_size
        self.n_pages = n_pages

        # Committed (current) image state.  These survive frame resets.
        self._has_image = False
        self._image = array("H", [0]) * n_strips
        self._index = _PageIndex(d)
        self._committed_distinct = 0
        self._free = array("H", range(n_pages))

        # Diagnostics only (not part of the public return contract).
        self.last_reason = None
        self.last_verdict = None

        self._begin_frame()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def feed(self, data) -> None:
        """Append frame bytes and incrementally parse complete records."""
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("feed expects bytes-like data")
        self._buf.extend(data)
        self._pump()

    def end(self) -> str:
        """Finalize the frame and return ``ok`` / ``bad`` / ``full``."""
        verdict = BAD
        try:
            if self._fatal is not None:
                verdict = BAD
                self.last_reason = self._fatal
            elif not self._complete:
                verdict = BAD
                self.last_reason = "truncated frame"
            elif len(self._buf) != 0:
                verdict = BAD
                self.last_reason = "trailing bytes after CRC"
            elif (self._crc_recv & 0xFFFFFFFF) != (self._crc & 0xFFFFFFFF):
                verdict = BAD
                self.last_reason = "CRC mismatch"
            elif self._overflow or (
                self._committed_distinct + len(self._pending_pages) > self.n_pages
            ):
                verdict = FULL
                self.last_reason = (
                    f"union would need "
                    f"{self._committed_distinct + len(self._pending_pages) + (1 if self._overflow else 0)} "
                    f"distinct pages > {self.n_pages}"
                )
            else:
                self._commit()
                verdict = OK
                self.last_reason = None
        finally:
            if verdict is not OK:
                self._rollback_pending()
            self.last_verdict = verdict
            self._begin_frame()
        return verdict

    def read(self, i: int):
        """Return current strip ``i`` as raw bytes, or ``None`` if no image."""
        if not isinstance(i, int) or isinstance(i, bool) or i < 0 or i >= self.n_strips:
            raise ValueError(
                f"strip index must be an integer in [0, {self.n_strips - 1}], got {i!r}"
            )
        if not self._has_image:
            return None
        page = int(self._image[i])
        return bytes(self.d.read(page))

    # ------------------------------------------------------------------
    # Frame lifecycle / state
    # ------------------------------------------------------------------
    def _begin_frame(self) -> None:
        self._buf = bytearray()
        self._phase = _PHASE_MAGIC
        self._strip_no = 0
        self._cur_len = 0
        self._crc = 0
        self._crc_recv = None
        self._fatal = None
        self._complete = False
        self._overflow = False
        self._pending_map = array("H", [0]) * self.n_strips
        self._pending_index = _PageIndex(self.d)
        self._pending_pages = []

    def _rollback_pending(self) -> None:
        # Return every page allocated for this rejected frame to the pool.
        if self._pending_pages:
            self._free.extend(self._pending_pages)
            self._pending_pages.clear()

    def _commit(self) -> None:
        self._index.merge_from(self._pending_index)
        self._committed_distinct += len(self._pending_pages)
        self._image = self._pending_map
        self._has_image = True

    def _fail(self, reason: str) -> None:
        if self._fatal is None:
            self._fatal = reason

    # ------------------------------------------------------------------
    # Incremental parser
    # ------------------------------------------------------------------
    def _take(self, n: int, count_crc: bool = True) -> bytes:
        chunk = bytes(self._buf[:n])
        del self._buf[:n]
        if count_crc:
            self._crc = zlib.crc32(chunk, self._crc) & 0xFFFFFFFF
        return chunk

    def _pump(self) -> None:
        while self._fatal is None and not self._complete:
            if self._phase == _PHASE_MAGIC:
                if len(self._buf) < MAGIC_LEN:
                    return
                magic = self._take(MAGIC_LEN)
                if magic != MAGIC:
                    self._fail("bad magic identifier")
                    return
                self._phase = _PHASE_LEN
                continue

            if self._phase == _PHASE_LEN:
                if len(self._buf) < LEN_LEN:
                    return
                (length,) = struct.unpack("<H", self._take(LEN_LEN))
                if length != self.page_size and not (
                    3 <= length <= self.page_size - 1 and length % 3 == 0
                ):
                    self._fail(f"illegal strip payload length {length}")
                    return
                self._cur_len = length
                self._phase = _PHASE_PAYLOAD
                continue

            if self._phase == _PHASE_PAYLOAD:
                length = self._cur_len
                if len(self._buf) < length:
                    return
                payload = self._take(length)
                strip = self._decode_strip(payload, length)
                if self._fatal is not None:
                    return
                self._stage_strip(self._strip_no, strip)
                self._strip_no += 1
                self._phase = (
                    _PHASE_CRC if self._strip_no >= self.n_strips else _PHASE_LEN
                )
                continue

            # _PHASE_CRC
            if len(self._buf) < CRC_LEN:
                return
            crc_bytes = self._take(CRC_LEN, count_crc=False)
            self._crc_recv = struct.unpack("<I", crc_bytes)[0]
            self._complete = True
            return

    def _decode_strip(self, payload: bytes, length: int) -> bytes:
        if length == self.page_size:
            # Raw 4096-byte strip.
            return payload

        out = bytearray()
        for off in range(0, length, 3):
            b0 = payload[off]
            b1 = payload[off + 1]
            b2 = payload[off + 2]
            word = b0 | (b1 << 8) | (b2 << 16)
            if word & 0xF00000:  # high 4 bits (bits 20..23) must be zero
                self._fail("bad run: high nibble nonzero")
                return b""
            count = (word & 0x0FFF) + 1
            value = (word >> 12) & 0xFF
            out.extend(bytes((value,)) * count)
        if len(out) != self.page_size:
            self._fail(
                f"bad run: groups expand to {len(out)} bytes, expected {self.page_size}"
            )
            return b""
        return bytes(out)

    def _stage_strip(self, idx: int, strip: bytes) -> None:
        key = zlib.crc32(strip) & 0xFFFFFFFF

        page = self._pending_index.find(key, strip)
        if page is not None:
            self._pending_map[idx] = page
            return

        page = self._index.find(key, strip)
        if page is not None:
            self._pending_map[idx] = page
            return

        # A strip whose full bytes are new to the union pool: allocate a page.
        if len(self._free) == 0:
            # The union would exceed the device's 1040 pages.  Keep parsing so
            # that the CRC can still be verified at end(); the verdict is
            # FULL when the CRC is good.
            self._overflow = True
            self._pending_map[idx] = 0
            return

        page = int(self._free.pop())
        self.d.write(page, strip)
        self._pending_index.add(key, page)
        self._pending_pages.append(page)
        self._pending_map[idx] = page
