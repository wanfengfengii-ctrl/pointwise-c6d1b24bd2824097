"""In-memory paged device used by the scenario and by the test suite.

The task's device ``d`` is specified only by its shape (1040 pages of
4096 bytes, numbered from 0) and its whole-page ``read``/``write``
operations.  ``PageDevice`` is a faithful, dependency-free stand-in: every
page is a fixed 4096-byte buffer and transfers are whole-page copies.

The page array is allocated by the *caller* during material/device setup,
i.e. outside the tracemalloc window that starts at ``Session(d)``.  The
Session itself never keeps strip bytes on the Python heap.
"""

from .session import N_PAGES, PAGE_SIZE


class PageDevice:
    """A simple 1040 x 4096 byte paged device."""

    def __init__(self, pages: int = N_PAGES, page_size: int = PAGE_SIZE):
        if pages <= 0 or page_size <= 0:
            raise ValueError("pages and page_size must be positive")
        self.n_pages = pages
        self.page_size = page_size
        self._pages = [bytearray(page_size) for _ in range(pages)]

    def read(self, i: int) -> bytes:
        """Return page ``i`` as a fresh ``bytes`` of ``page_size`` bytes."""
        if not isinstance(i, int) or isinstance(i, bool):
            raise TypeError("page index must be an int")
        if i < 0 or i >= self.n_pages:
            raise IndexError(f"page index {i} out of range [0, {self.n_pages - 1}]")
        return bytes(self._pages[i])

    def write(self, i: int, b: bytes) -> None:
        """Write a whole page from a ``page_size``-byte buffer."""
        if not isinstance(i, int) or isinstance(i, bool):
            raise TypeError("page index must be an int")
        if i < 0 or i >= self.n_pages:
            raise IndexError(f"page index {i} out of range [0, {self.n_pages - 1}]")
        if not isinstance(b, (bytes, bytearray, memoryview)):
            raise TypeError("page payload must be bytes-like")
        if len(b) != self.page_size:
            raise ValueError(
                f"whole-page transfer expects {self.page_size} bytes, got {len(b)}"
            )
        self._pages[i][:] = b

    def __len__(self) -> int:
        return self.n_pages
