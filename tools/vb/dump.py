# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Host structured crash-dump reader (`./vb dump <file>`, Charter D8)."""

from __future__ import annotations

import struct
import sys
from pathlib import Path
from typing import Sequence

DUMP_MAGIC = b"VBDMP001"
DUMP_VERSION = 1
DUMP_HEADER_SIZE = 1368
DUMP_MAX_BT = 16
DUMP_MAX_THREADS = 32


def _cstr(raw: bytes) -> str:
    nul = raw.find(b"\x00")
    if nul >= 0:
        raw = raw[:nul]
    return raw.decode("utf-8", errors="replace")


def format_crash_dump(data: bytes) -> str:
    if len(data) < DUMP_HEADER_SIZE:
        raise ValueError(f"dump too small ({len(data)} bytes < {DUMP_HEADER_SIZE})")
    magic = data[0:8]
    if magic != DUMP_MAGIC:
        raise ValueError(f"invalid dump magic {magic!r} (expected {DUMP_MAGIC!r})")

    version, panic_cpu, online_cpus, bt_count, thread_count, log_offset, log_len, _res0 = struct.unpack_from(
        "<8I", data, 8
    )
    if version != DUMP_VERSION:
        raise ValueError(f"unsupported dump version {version} (expected {DUMP_VERSION})")

    ticks, pc, sp, fp = struct.unpack_from("<4Q", data, 40)
    isa = _cstr(data[72:88])
    reason = _cstr(data[88:216])
    bt = struct.unpack_from("<16Q", data, 216)

    lines = [
        f"VestraBSD Crash Dump v{version} ({isa})",
        f"  reason:      {reason}",
        f"  panic_cpu:   {panic_cpu} (online={online_cpus}, ticks={ticks})",
        f"  registers:   pc=0x{pc:016x} sp=0x{sp:016x} fp=0x{fp:016x}",
        f"  backtrace ({min(bt_count, DUMP_MAX_BT)} frames):",
    ]
    for i in range(min(bt_count, DUMP_MAX_BT)):
        lines.append(f"    #{i} 0x{bt[i]:016x}")

    lines.append(f"  threads ({min(thread_count, DUMP_MAX_THREADS)}):")
    for i in range(min(thread_count, DUMP_MAX_THREADS)):
        off = 344 + i * 32
        tid, cpu_id, state, prio, base_prio, _pad = struct.unpack_from("<IIBBBB", data, off)
        name = _cstr(data[off + 12 : off + 32])
        lines.append(f"    tid={tid:<6d} cpu={cpu_id:<2d} st={state} prio={prio}/{base_prio} {name}")

    if log_offset < len(data) and log_len > 0:
        avail = len(data) - log_offset
        n = min(log_len, avail)
        log_tail = data[log_offset : log_offset + n].decode("utf-8", errors="replace")
        lines.append(f"  log tail ({n} bytes):")
        lines.append(log_tail.rstrip("\n"))

    return "\n".join(lines) + "\n"


def run_dump(args: Sequence[str]) -> int:
    if len(args) < 1:
        print("usage: ./vb dump <dump-file>", file=sys.stderr)
        return 1
    path = Path(args[0])
    if not path.is_file():
        print(f"error: cannot read '{path}'", file=sys.stderr)
        return 1
    try:
        out = format_crash_dump(path.read_bytes())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(out)
    return 0
