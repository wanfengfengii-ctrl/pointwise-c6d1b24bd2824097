# bandvault — 炉壁复核重排图收发工程

本工程按原题契约实现 Python 库 `bandvault.Session(d)`，并用确定性
`Random(9173)` 场景完成“收旧图 → 拒坏帧 → 读旧图 → 17 换条判 full →
16 换条判 ok → 逐条核新图”的同次实跑核验。运行清单见
[`.pointwise-runtime.json`](.pointwise-runtime.json)（`version=1`、
`kind="cli"`）。

## 运行入口（执行目录为仓库根目录）

| 用途 | argv | 说明 |
| --- | --- | --- |
| setup | `python3 -B -m compileall -q bandvault scenario.py verify.py demo.py tests` | 字节码编译/语法自检，无第三方依赖 |
| verify | `python3 -B verify.py` | 先跑 22 项协议/契约单测，再跑完整场景与 256 KiB 内存门；任一失败退出码非 0 |
| demo | `python3 -B demo.py` | 同一次实跑演示：坏 CRC 帧被拒（`bad`）、逐条读回旧图、17 换条好帧 `full`、16 换条好帧 `ok` 并逐条读回下一好图 |
| 直接跑场景 | `python3 -B scenario.py` | 与 demo 同一 `run_scenario` 入口 |

仅依赖 Python 3.11 标准库（`zlib`/`struct`/`random`/`tracemalloc`/
`array`/`unittest`）。

## 帧协议（实现于 `bandvault/codec.py`、`bandvault/session.py`）

- 帧：`b"BV01"` + 1024 个条带记录 + 小端 u32 CRC32（`zlib.crc32`，覆盖
  CRC 前全部字节）。
- 每条带：小端 u16 载荷长 `L`。`L == 4096` 为原样 4096 字节；否则
  `3 ≤ L ≤ 4095` 且 `L % 3 == 0`，每 3 字节为一个小端 24 位游程组：
  低 12 位 +1 为展开次数，中 8 位为字节值，高 4 位必须为 0，各组展开
  合计恰为 4096 字节。
- 坏标识 / 非法长度 / 坏游程 / 截断 / 尾随字节 / CRC 不符，`end()` 均
  返回 `"bad"`；好帧与现行旧图按**完整字节**去重后的并集条带数
  `≤ 1040` 时换图返回 `"ok"`，否则返回 `"full"`。拒收一律保留旧图，
  下一帧照常接收；未结帧期间 `read(i)` 仍返回旧图。
- `read(i)` 取现行第 `i` 条（`0..1023`）原样 4096 字节；无图返回
  `None`；越界抛 `ValueError`。

## 设备与内存设计

- `bandvault/device.py` 的 `PageDevice` 是题目 `d` 的等价实现：
  1040 个 4096 字节整页，`read(i)`/`write(i,b)` 整页传输。
- `Session` 把所有条带字节只放在设备页中；heap 内只有
  `array('H')` 的 1024 项条号→页号映射、紧凑的 CRC 过滤+全字节比对
  去重索引，以及单条 4096 字节工作缓冲。帧解析为增量状态机，
  `feed` 边收边解析，不缓存整帧；待决帧先写入从空闲池分配的页，
  `end()` 判 `ok` 才提交，`bad`/`full` 回滚并归还页。
- 场景的备料（1024 旧条 + 17 新条，约 4.3 MiB）与备卡发生在
  tracemalloc 窗口之前；窗口在 `Session(d)` 建会话前启动，到逐条核完
  为止。期望值用全新 `Random(9173)` 按生成顺序一条一再生、一条一比对，
  不在 heap 中囤积材料。实测峰值增量约 197–200 KiB（限 256 KiB），
  由 `scenario.run_scenario` 内的硬检查把关，超限即核验失败。

## 关键数字（`Random(9173)`，调用顺序：1024 次 `randbytes(4096)` 旧条，
随后 17 次新条）

- 1024 旧条两两不同；17 新条两两不同且与旧图无交集。
- C17 = 旧图左环移 1 条后换首 17 条（用 `new[0..16]`）：与旧图并集
  `1024 + 17 = 1041 > 1040` → 坏 CRC 版 `bad`，正确 CRC 版 `full`。
- C16 = 同样左环移但只换首 16 条（`new[0..15]`）：并集
  `1024 + 16 = 1040 ≤ 1040` → `ok`，换图后 1024 条逐条核验一致。

## 目录

```
.workspace/
├── .pointwise-runtime.json   # CLI 运行清单（setup/verify/demo 的 argv）
├── RUNTIME_GUIDE.md          # 运行清单格式说明（题目提供）
├── README.md
├── bandvault/                # 库：Session / PageDevice / BV01 编解码
│   ├── __init__.py
│   ├── session.py            # 增量解析、裁决、设备页去重池
│   ├── device.py             # 1040x4096 页设备
│   └── codec.py              # 帧/RLE 编码与 CRC
├── scenario.py               # 确定性场景 + 流式逐条核验 + 内存门
├── verify.py                 # verify 入口（单测 + 场景）
├── demo.py                   # demo 入口（同次实跑演示）
└── tests/test_bandvault.py  # 22 项协议与场景契约测试
```
