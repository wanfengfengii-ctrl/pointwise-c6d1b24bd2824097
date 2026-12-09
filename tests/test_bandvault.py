"""Conformance tests for bandvault.Session and the BV01 wire contract."""

import os
import struct
import sys
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bandvault import (  # noqa: E402
    BAD,
    FULL,
    MAGIC,
    N_PAGES,
    N_STRIPS,
    OK,
    PAGE_SIZE,
    PageDevice,
    Session,
    encode_frame,
    encode_frame_from_payloads,
    flip_crc,
    rle_group,
    rle_payload,
)
from bandvault.codec import crc32_frame_prefix, frame_prefix_from_payloads  # noqa: E402


def pattern_strip(i: int) -> bytes:
    """A 4096-byte strip whose bytes uniquely identify i in 0..1023."""
    return struct.pack("<H", i & 0xFFFF) * (PAGE_SIZE // 2)


def feed_in_chunks(session, data: bytes, sizes):
    """Feed data using an iterator/list of chunk sizes (last chunk absorbs)."""
    pos = 0
    for size in sizes:
        if pos >= len(data):
            break
        session.feed(data[pos:pos + size])
        pos += size
    if pos < len(data):
        session.feed(data[pos:])
    return session.end()


def feed_bytewise(session, data: bytes) -> str:
    for b in data:
        session.feed(bytes((b,)))
    return session.end()


def raw_frame(strips) -> bytes:
    return encode_frame(list(strips))


class TestReadContract(unittest.TestCase):
    def test_empty_session_returns_none(self):
        s = Session(PageDevice())
        self.assertIsNone(s.read(0))
        self.assertIsNone(s.read(N_STRIPS - 1))

    def test_out_of_range_raises_value_error(self):
        s = Session(PageDevice())
        for bad in (N_STRIPS, 1025, -1, -1024):
            with self.subTest(i=bad):
                with self.assertRaises(ValueError):
                    s.read(bad)

    def test_page_device_contract(self):
        d = PageDevice()
        self.assertEqual(len(d), N_PAGES)
        page = bytes(range(256)) * 16  # 4096 bytes
        d.write(0, page)
        self.assertEqual(d.read(0), page)
        with self.assertRaises(IndexError):
            d.read(N_PAGES)
        with self.assertRaises(IndexError):
            d.write(-1, page)
        with self.assertRaises(ValueError):
            d.write(0, b"short")


class TestRawFrames(unittest.TestCase):
    def test_raw_roundtrip_all_distinct(self):
        strips = [pattern_strip(i) for i in range(N_STRIPS)]
        card = raw_frame(strips)
        self.assertEqual(len(card), 4 + N_STRIPS * (2 + PAGE_SIZE) + 4)
        s = Session(PageDevice())
        verdict = feed_in_chunks(s, card, [1, 2, 3, 32768])
        self.assertEqual(verdict, OK)
        for i in range(N_STRIPS):
            self.assertEqual(s.read(i), strips[i], f"strip {i}")

    def test_standard_crc_field(self):
        strips = [pattern_strip(i) for i in range(N_STRIPS)]
        prefix = frame_prefix_from_payloads(strips)
        card = encode_frame(strips)
        self.assertEqual(card[:4], MAGIC)
        self.assertEqual(
            struct.unpack("<I", card[-4:])[0], crc32_frame_prefix(prefix)
        )

    def test_duplicate_strips_dedup(self):
        # Only 256 distinct contents across 1024 positions.
        strips = [bytes([i % 256]) * PAGE_SIZE for i in range(N_STRIPS)]
        s = Session(PageDevice())
        self.assertEqual(feed_in_chunks(s, raw_frame(strips), [4096, 4097, 100]), OK)
        self.assertEqual(s._committed_distinct, 256)
        for i in range(N_STRIPS):
            self.assertEqual(s.read(i), strips[i])


class TestRLEFrames(unittest.TestCase):
    def test_single_group_per_strip(self):
        payloads = [rle_payload([(PAGE_SIZE, i & 0xFF)]) for i in range(N_STRIPS)]
        card = encode_frame_from_payloads(payloads)
        # Minimal legal frame: magic + 1024*(2+3) + crc.
        self.assertEqual(len(card), 4 + N_STRIPS * 5 + 4)
        s = Session(PageDevice())
        self.assertEqual(feed_bytewise(s, card), OK)  # ~5KB -> bytewise is cheap
        for i in range(N_STRIPS):
            self.assertEqual(s.read(i), bytes([i & 0xFF]) * PAGE_SIZE)

    def test_multi_group_and_boundary_counts(self):
        p0 = rle_payload([(100, 0x11), (PAGE_SIZE - 100, 0x22)])
        self.assertEqual(len(p0), 6)
        p1 = rle_payload([(1, 0xEE), (PAGE_SIZE - 1, 0xEE)])  # count 1 boundary
        p2 = rle_payload([(PAGE_SIZE, 0xAB)])                  # count 4096 boundary
        payloads = [p0, p1, p2] + [rle_payload([(PAGE_SIZE, 0x00)])] * (
            N_STRIPS - 3
        )
        s = Session(PageDevice())
        self.assertEqual(feed_in_chunks(
            s, encode_frame_from_payloads(payloads), [7, 3, 1000, 32768]
        ), OK)
        self.assertEqual(
            s.read(0), bytes([0x11]) * 100 + bytes([0x22]) * (PAGE_SIZE - 100)
        )
        self.assertEqual(s.read(1), bytes([0xEE]) * PAGE_SIZE)
        self.assertEqual(s.read(2), bytes([0xAB]) * PAGE_SIZE)
        self.assertEqual(s.read(1023), bytes([0x00]) * PAGE_SIZE)

    def test_rle_group_encoding_values(self):
        # count=4096 -> low12 = 0xFFF; value=0xAB sits in bits 12..19 and
        # therefore straddles the second/third LE bytes: word = 0x0ABFFF
        self.assertEqual(rle_group(4096, 0xAB), bytes.fromhex("ff bf 0a"))
        # count=1, value=0x00 -> word 0
        self.assertEqual(rle_group(1, 0x00), b"\x00\x00\x00")
        # count=100 (low12=99=0x063), value=0x11 -> word 0x11063 -> LE 63 10 01
        self.assertEqual(rle_group(100, 0x11), bytes.fromhex("63 10 01"))


class TestMalformedAndRecovery(unittest.TestCase):
    def setUp(self):
        self.good = raw_frame([pattern_strip(i) for i in range(N_STRIPS)])
        self.s = Session(PageDevice())
        self.assertEqual(feed_card(self.s, self.good), OK)

    def _assert_bad_keeps_old(self, card, chunk=32768):
        verdict = feed_in_chunks(self.s, card, [chunk]) if chunk else feed_bytewise(self.s, card)
        self.assertEqual(verdict, BAD)
        self.assertEqual(self.s.read(0), pattern_strip(0))
        self.assertEqual(self.s.read(N_STRIPS - 1), pattern_strip(N_STRIPS - 1))

    def test_bad_magic(self):
        prefix = b"XXXX" + self.good[4:-4]
        card = prefix + struct.pack("<I", crc32_frame_prefix(prefix))
        self._assert_bad_keeps_old(card)

    def test_illegal_lengths(self):
        for bad_len in (0, 1, 2, 4, 4095 + 1, 4097, 65535):
            with self.subTest(length=bad_len):
                # magic + u16 length + a few payload bytes; parser rejects length
                card = MAGIC + struct.pack("<H", bad_len) + b"\x00" * 8
                s = Session(PageDevice())
                self.assertEqual(feed_card(s, card), BAD)

    def test_illegal_length_not_multiple_of_three(self):
        # length 6 (multiple of 3? no, 6 is) -> use 7 (in 3..4095 but not /3)
        card = MAGIC + struct.pack("<H", 7) + b"\x00" * 7
        s = Session(PageDevice())
        self.assertEqual(feed_card(s, card), BAD)

    def test_bad_run_high_nibble(self):
        # 24-bit word 0x100000: high nibble (bits 20..23) = 1
        card = MAGIC + struct.pack("<H", 3) + bytes.fromhex("00 00 10")
        s = Session(PageDevice())
        self.assertEqual(feed_card(s, card), BAD)

    def test_bad_run_expansion_short(self):
        card = MAGIC + struct.pack("<H", 3) + rle_group(PAGE_SIZE - 1, 0xAA)
        s = Session(PageDevice())
        self.assertEqual(feed_card(s, card), BAD)

    def test_bad_run_expansion_wrong_sum(self):
        groups = [(2000, 0x01), (2000, 0x02)]  # totals 4000, legal encoding length
        raw_groups = b"".join(rle_group(c, v) for c, v in groups)
        card = MAGIC + struct.pack("<H", len(raw_groups)) + raw_groups
        s = Session(PageDevice())
        self.assertEqual(feed_card(s, card), BAD)

    def test_truncation(self):
        self._assert_bad_keeps_old(self.good[:100])
        self._assert_bad_keeps_old(self.good[:-1])
        self._assert_bad_keeps_old(self.good[:4 + 2 + 10])

    def test_trailing_bytes(self):
        self._assert_bad_keeps_old(self.good + b"\x00")
        self._assert_bad_keeps_old(self.good + b"BV01")

    def test_crc_mismatch(self):
        self._assert_bad_keeps_old(flip_crc(self.good))

    def test_next_frame_after_bad_is_accepted(self):
        self.assertEqual(feed_card(self.s, flip_crc(self.good)), BAD)
        rotated = [pattern_strip((i + 1) % N_STRIPS) for i in range(N_STRIPS)]
        card_b = raw_frame(rotated)
        self.assertEqual(feed_card(self.s, card_b), OK)
        self.assertEqual(self.s.read(0), pattern_strip(1))
        self.assertEqual(self.s.read(N_STRIPS - 1), pattern_strip(0))


class TestCapacityUnion(unittest.TestCase):
    def _brand(self, j):
        # 17 brand-new distinct constant strips, far from pattern contents.
        return bytes([0x80 + j]) * PAGE_SIZE

    def test_1041_union_full_then_1040_ok(self):
        old = [pattern_strip(i) for i in range(N_STRIPS)]
        s = Session(PageDevice())
        self.assertEqual(feed_card(s, raw_frame(old)), OK)
        self.assertEqual(s._committed_distinct, N_STRIPS)
        self.assertEqual(len(s._free), N_PAGES - N_STRIPS)  # 16 spare pages

        c17 = [self._brand(j) for j in range(17)] + old[:N_STRIPS - 17]
        self.assertEqual(feed_card(s, raw_frame(c17)), FULL)
        # Rejection keeps the old image and reclaims staged pages.
        self.assertEqual(s.read(0), pattern_strip(0))
        self.assertEqual(len(s._free), N_PAGES - N_STRIPS)

        c16 = [self._brand(j) for j in range(16)] + old[:N_STRIPS - 16]
        self.assertEqual(feed_card(s, raw_frame(c16)), OK)
        self.assertEqual(s._committed_distinct, N_PAGES)  # 1024 + 16
        self.assertEqual(len(s._free), 0)
        for j in range(16):
            self.assertEqual(s.read(j), self._brand(j))
        self.assertEqual(s.read(16), pattern_strip(0))
        self.assertEqual(s.read(N_STRIPS - 1), pattern_strip(N_STRIPS - 1 - 16))


class TestMidFrameRead(unittest.TestCase):
    def test_read_during_unfinalized_frame_is_old(self):
        old = [pattern_strip(i) for i in range(N_STRIPS)]
        s = Session(PageDevice())
        self.assertEqual(feed_card(s, raw_frame(old)), OK)

        new = [pattern_strip((i + 1) % N_STRIPS) for i in range(N_STRIPS)]
        card = raw_frame(new)
        s.feed(card[: 4096])  # only magic + first length + part of strip 0
        self.assertEqual(s.read(0), pattern_strip(0))  # still committed old
        self.assertEqual(s.read(7), pattern_strip(7))
        rest = card[4096:]
        for off in range(0, len(rest), 32768):
            s.feed(rest[off:off + 32768])
        self.assertEqual(s.end(), OK)
        self.assertEqual(s.read(0), pattern_strip(1))


class TestPrescribedScenario(unittest.TestCase):
    def test_full_scenario_and_memory_gate(self):
        import scenario

        report = scenario.run_scenario(verbose=False)
        self.assertTrue(report["passed"], msg=report)
        self.assertEqual(
            report["verdicts"],
            {"old": OK, "c17_bad": BAD, "c17_good": FULL, "c16_good": OK},
        )
        self.assertLessEqual(report["peak_bytes"], scenario.MEM_LIMIT)
        self.assertLessEqual(report["peak_kib"], 256.0)


def feed_card(session, card, chunk=32768):
    for off in range(0, len(card), chunk):
        session.feed(card[off:off + chunk])
    return session.end()


if __name__ == "__main__":
    unittest.main(verbosity=2)
