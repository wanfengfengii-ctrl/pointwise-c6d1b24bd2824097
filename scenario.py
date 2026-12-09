"""The prescribed furnace-wall rearrangement scenario.

Deterministic material (the task's exact recipe)::

    rng = random.Random(9173)
    old = [rng.randbytes(4096) for _ in range(1024)]   # 1024 old strips
    new = [rng.randbytes(4096) for _ in range(17)]     # 17 new strips

Sequence of frames fed to one ``bandvault.Session``:

1. the old image frame (1024 old strips)                       -> ``ok``
2. candidate C17 = left-rotate old by one, replace first 17
   slots with ``new[0:17]``, with a corrupted CRC              -> ``bad``
3. the same C17 with the correct CRC                           -> ``full``
   (union = 1024 old distinct + 17 new distinct = 1041 > 1040)
4. C16 = left-rotate old by one, replace first 16 slots with
   ``new[0:16]``, correct CRC                                  -> ``ok``
   (union = 1024 + 16 = 1040, exactly the device capacity)

All strip-by-strip verification is streaming: expected bytes are regenerated
from a fresh ``Random(9173)`` one strip at a time instead of holding the
~4 MiB material set inside the measured window.  The tracemalloc window
starts immediately before ``Session(d)`` construction (material/card/device
preparation is the explicit "备料备卡后" phase) and ends after the final
strip is checked; the peak increment must be <= 256 KiB.
"""

import random
import sys
import tracemalloc

from bandvault import (
    BAD,
    FULL,
    N_PAGES,
    N_STRIPS,
    OK,
    PAGE_SIZE,
    PageDevice,
    Session,
    encode_frame,
    flip_crc,
)

SEED = 9173
N_OLD = N_STRIPS          # 1024
N_NEW = 17
N_REPLACE_BAD = 17        # first candidate replaces 17 strips -> 1041 union
N_REPLACE_GOOD = 16       # final frame replaces 16 strips   -> 1040 union
FEED_CHUNK = 32 * 1024    # task mandates chunks <= 32 KiB
MEM_LIMIT = 256 * 1024    # 256 KiB tracemalloc peak increment


def _out(line=""):
    print(line, flush=True)


def make_materials():
    """Create the 1024 old strips and 17 new strips with Random(9173)."""
    rng = random.Random(SEED)
    old = [rng.randbytes(PAGE_SIZE) for _ in range(N_OLD)]
    new = [rng.randbytes(PAGE_SIZE) for _ in range(N_NEW)]
    return old, new


def candidate(old, new, n_replace):
    """Left cyclic shift by one of ``old``, then overwrite first slots.

    Position i receives ``old[(i+1) % 1024]`` except positions
    ``0..n_replace-1`` which receive ``new[0..n_replace-1]``.
    """
    return [
        new[i] if i < n_replace else old[(i + 1) % N_OLD]
        for i in range(N_OLD)
    ]


def feed_card(session, card, chunk=FEED_CHUNK):
    """Feed a complete frame in <=32 KiB slices and finalize it."""
    for off in range(0, len(card), chunk):
        session.feed(card[off:off + chunk])
    return session.end()


def verify_old_image(session):
    """Compare every current strip against freshly regenerated old material."""
    rng = random.Random(SEED)
    for i in range(N_OLD):
        expected = rng.randbytes(PAGE_SIZE)
        got = session.read(i)
        if got != expected:
            raise AssertionError(f"old image strip {i} mismatch after rejection")
    return N_OLD


def verify_final_image(session, n_replace=N_REPLACE_GOOD):
    """Verify C_n in material-generation order with one strip at a time.

    C_n positions:
      0..n-1            <- new[0..n-1]
      n..1022           <- old[n+1 .. 1023]   (rotation shifts old[k] to k-1)
      1023              <- old[0]
    old[1..n] and new[n..16] are absent from the final image.
    """
    rng = random.Random(SEED)

    # Regenerate the old strip stream in canonical order and check the
    # positions where each old strip lands under the rotation/replacement.
    for k in range(N_OLD):
        old_k = rng.randbytes(PAGE_SIZE)
        if k == 0:
            pos = N_OLD - 1
        elif 1 <= k <= n_replace:
            continue  # replaced-out strips, not present in C_n
        else:
            pos = k - 1
        got = session.read(pos)
        if got != old_k:
            raise AssertionError(
                f"final image position {pos} != old[{k}] under rotation"
            )

    # Regenerate the 17 new strips; only the first n_replace are used.
    for j in range(N_NEW):
        new_j = rng.randbytes(PAGE_SIZE)
        if j < n_replace:
            got = session.read(j)
            if got != new_j:
                raise AssertionError(f"final image position {j} != new[{j}]")
        # new[n_replace..16] is deliberately not part of the final frame.

    return N_OLD


def analyze_unions(old, new):
    """Return distinct-union sizes for the two candidates (prep-phase)."""
    old_distinct = len(set(old))
    new_distinct = len(set(new))
    overlap = len(set(old) & set(new))
    c17 = candidate(old, new, N_REPLACE_BAD)
    c16 = candidate(old, new, N_REPLACE_GOOD)
    union17 = len(set(old) | set(c17))
    union16 = len(set(old) | set(c16))
    return {
        "old_distinct": old_distinct,
        "new_distinct": new_distinct,
        "old_new_overlap": overlap,
        "union_c17": union17,
        "union_c16": union16,
    }


def run_scenario(verbose=True):
    """Run the whole scenario once, enforcing every prescribed outcome.

    Returns a report dict.  Raises AssertionError on any business mismatch.
    The tracemalloc peak-increment gate is included in ``report["checks"]``
    and flips ``report["passed"]`` to False if exceeded.
    """
    log = _out if verbose else lambda *_a, **_k: None
    checks = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        mark = "PASS" if ok else "FAIL"
        log(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))
        if not ok:
            raise AssertionError(f"check failed: {name} {detail}")

    log("=" * 72)
    log("bandvault 炉壁复核场景：Random(9173) 备料 -> 收旧图 -> 拒坏帧 ->")
    log("        读旧图 -> 17 换条 good/full -> 16 换条 good/ok -> 逐条核新图")
    log("=" * 72)

    # ---- 备料 (heavy deterministic material; outside measured window) ----
    log("[备料] random.Random(9173).randbytes(4096) x1024 旧条 + x17 新条")
    old, new = make_materials()
    stats = analyze_unions(old, new)
    log(
        f"[备料] 旧图不同条带 {stats['old_distinct']}；新条不同 {stats['new_distinct']}；"
        f"新旧交集 {stats['old_new_overlap']}"
    )
    log(
        f"[备料] 并集计数：C17(左环移1+换首17)={stats['union_c17']} 条；"
        f"C16(左环移1+换首16)={stats['union_c16']} 条；设备页数 {N_PAGES}"
    )
    check("旧图 1024 条两两不同", stats["old_distinct"] == N_OLD,
          f"{stats['old_distinct']} distinct")
    check("17 条新条两两不同且与旧图无交集",
          stats["new_distinct"] == N_NEW and stats["old_new_overlap"] == 0)
    check("C17 并集 = 1041 > 1040（应 full）", stats["union_c17"] == 1041,
          str(stats["union_c17"]))
    check("C16 并集 = 1040 <= 1040（应 ok）", stats["union_c16"] == N_PAGES,
          str(stats["union_c16"]))

    # ---- 备卡 (encode the four frames; raw 4096 strips) ----
    log("[备卡] BV01 帧编码（magic + 1024 条 raw 4096 + 小端 CRC32）")
    card_old = encode_frame(old)
    c17 = candidate(old, new, N_REPLACE_BAD)
    card_c17_good = encode_frame(c17)
    card_c17_bad = flip_crc(card_c17_good)
    c16 = candidate(old, new, N_REPLACE_GOOD)
    card_c16 = encode_frame(c16)
    log(
        f"[备卡] 帧长：old={len(card_old)}B, C17-good={len(card_c17_good)}B, "
        f"C17-bad={len(card_c17_bad)}B, C16={len(card_c16)}B；喂入分片 {FEED_CHUNK}B"
    )
    old_first_bytes = old[0]
    old_last_bytes = old[N_OLD - 1]
    del old, new, c17, c16

    # ---- 设备 + 测量窗口起点：建会话 ----
    d = PageDevice(N_PAGES, PAGE_SIZE)
    v_old = v_bad17 = v_good17 = v_good16 = None
    peak = 0
    peak_kib = 0.0
    tracemalloc.start(25)
    try:
        log("[建会话] Session(d)：d = 1040 页 x 4096B 内存页设备；heap 仅存映射/索引")
        session = Session(d)
        check("无图时 read(0) 为 None", session.read(0) is None)
        try:
            session.read(N_STRIPS)
            check("read(1024) 越界抛 ValueError", False, "未抛出")
        except ValueError:
            check("read(1024) 越界抛 ValueError", True)
        try:
            session.read(-1)
            check("read(-1) 越界抛 ValueError", False, "未抛出")
        except ValueError:
            check("read(-1) 越界抛 ValueError", True)

        # 1) 旧图帧 -> ok
        log("[帧1] 送入旧图帧 ...")
        v_old = feed_card(session, card_old)
        log(f"[帧1] end() = {v_old!r}")
        check("旧图好帧返回 ok", v_old == OK, repr(v_old))
        check("旧图 read(0) 首8字节与备料一致",
              session.read(0)[:8] == old_first_bytes[:8],
              session.read(0)[:8].hex())
        check("旧图 read(1023) 末条与备料一致",
              session.read(N_OLD - 1) == old_last_bytes)

        # 2) C17 坏 CRC 版：先喂首片，未结帧时读旧图，再送完 -> bad
        log("[帧2] 送入 C17（左环移1+换首17）的坏 CRC 版；首片后未结帧先读旧图")
        session.feed(card_c17_bad[:FEED_CHUNK])
        midframe = session.read(0)
        check("未结帧仍读旧图（首片喂入后 read(0)==旧 old[0]）",
              midframe == old_first_bytes, f"len={len(midframe) if midframe else 0}")
        for off in range(FEED_CHUNK, len(card_c17_bad), FEED_CHUNK):
            session.feed(card_c17_bad[off:off + FEED_CHUNK])
        v_bad17 = session.end()
        log(f"[帧2] end() = {v_bad17!r}（last_reason={session.last_reason!r}）")
        check("坏 CRC 帧返回 bad", v_bad17 == BAD, repr(v_bad17))
        check("拒坏帧后旧图保留 read(0)==old[0]",
              session.read(0) == old_first_bytes)

        # 3) 逐条核旧图（确定性再生，一条一比）
        log("[核旧图] 从 Random(9173) 再生 1024 旧条，逐条 session.read(i) 完整字节比对 ...")
        n_old = verify_old_image(session)
        check("拒坏帧后旧图 1024 条逐条一致", n_old == N_OLD, f"{n_old}/1024")
        log(f"[核旧图] 完成：{n_old}/1024 条按完整字节相等")

        # 4) C17 正确 CRC 原版 -> full（1041 > 1040），旧图仍保留
        log("[帧3] 送入同一 C17 的正确 CRC 原版 ...")
        v_good17 = feed_card(session, card_c17_good)
        log(f"[帧3] end() = {v_good17!r}（last_reason={session.last_reason!r}）")
        check("C17 好帧因并集 1041>1040 返回 full", v_good17 == FULL, repr(v_good17))
        check("full 拒收后旧图仍保留 read(0)==old[0]",
              session.read(0) == old_first_bytes)
        n_old2 = verify_old_image(session)
        check("full 后旧图 1024 条仍逐条一致", n_old2 == N_OLD, f"{n_old2}/1024")

        # 5) C16 好帧 -> ok（1040 == 容量），换图
        log("[帧4] 送入终帧 C16（左环移1+仅换首16）好帧 ...")
        v_good16 = feed_card(session, card_c16)
        log(f"[帧4] end() = {v_good16!r}（last_reason={session.last_reason!r}）")
        check("C16 好帧并集 1040<=1040 返回 ok", v_good16 == OK, repr(v_good16))

        # 6) 逐条核下一好图（重排后的现行图）
        log("[核新图] 按 RNG 生成顺序流式再生期望条，逐条核对重排映射 ...")
        n_new = verify_final_image(session, N_REPLACE_GOOD)
        check("下一好图 1024 条逐条一致（环移+首16替换映射）",
              n_new == N_OLD, f"{n_new}/1024")
        log("[核新图] 映射核验：位置0..15=新条0..15；位置16..1022=旧条17..1023；"
            "位置1023=旧条0")

        # 7) 内存门：测量窗口峰值增量
        _cur, peak = tracemalloc.get_traced_memory()
        peak_kib = peak / 1024.0
        check(
            f"tracemalloc 峰值增量 <= {MEM_LIMIT // 1024} KiB",
            peak <= MEM_LIMIT,
            f"peak={peak} bytes = {peak_kib:.1f} KiB",
        )
    finally:
        tracemalloc.stop()

    passed = all(c["ok"] for c in checks)
    log("-" * 72)
    log(
        f"场景结果：{'PASS' if passed else 'FAIL'}；"
        f"裁决序列 old={OK}, C17-bad={BAD}, C17-good={FULL}, C16-good={OK}；"
        f"tracemalloc 峰值增量 {peak_kib:.1f} KiB / 256 KiB"
    )
    log("=" * 72)
    return {
        "passed": passed,
        "checks": checks,
        "verdicts": {
            "old": v_old,
            "c17_bad": v_bad17,
            "c17_good": v_good17,
            "c16_good": v_good16,
        },
        "peak_bytes": peak,
        "peak_kib": peak_kib,
        "stats": stats,
    }


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    report = run_scenario(verbose=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
