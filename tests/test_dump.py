#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""End-to-end verification of `./vb dump <file>` (Charter D8)."""

from __future__ import annotations

import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VB = ROOT / "vb"


def build_sample_dump() -> bytes:
    buf = bytearray(2048)
    buf[0:8] = b"VBDMP001"
    log_off = 1408
    log_msg = b"VestraBSD M1 test panic log tail\n"
    # version=1, panicCpu=2, onlineCpus=4, btCount=2, threadCount=2, logOff=1408, logLen, res0=0
    struct.pack_into("<8I", buf, 8, 1, 2, 4, 2, 2, log_off, len(log_msg), 0)
    struct.pack_into("<4Q", buf, 40, 123456789, 0xFFFFFFFF80201234, 0xFFFFF00000017F00, 0xFFFFF00000017F80)
    buf[72:77] = b"amd64"
    reason = b"m1-selftest synthetic crash"
    buf[88 : 88 + len(reason)] = reason
    struct.pack_into("<2Q", buf, 216, 0xFFFFFFFF80201234, 0xFFFFFFFF80200800)

    # Thread 0 & Thread 1 at offset 344 (each 32 bytes)
    struct.pack_into("<IIBBBB", buf, 344, 100000, 0, 3, 128, 128, 0)
    buf[356:360] = b"boot"
    struct.pack_into("<IIBBBB", buf, 376, 100001, 2, 2, 64, 64, 0)
    buf[388:394] = b"reaper"

    buf[log_off : log_off + len(log_msg)] = log_msg
    return bytes(buf[: log_off + len(log_msg)])


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        good = Path(td) / "good.dmp"
        good.write_bytes(build_sample_dump())
        proc = subprocess.run([str(VB), "dump", str(good)], capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"FAIL: ./vb dump failed on valid dump: {proc.stderr}", file=sys.stderr)
            return 1
        for expected in (
            "VestraBSD Crash Dump v1 (amd64)",
            "m1-selftest synthetic crash",
            "panic_cpu:   2 (online=4, ticks=123456789)",
            "pc=0xffffffff80201234",
            "#0 0xffffffff80201234",
            "tid=100000",
            "reaper",
            "VestraBSD M1 test panic log tail",
        ):
            if expected not in proc.stdout:
                print(f"FAIL: missing expected line '{expected}' in dump output:\n{proc.stdout}", file=sys.stderr)
                return 1

        bad = Path(td) / "bad.dmp"
        bad.write_bytes(b"NOTADUMP" + b"\x00" * 1400)
        proc2 = subprocess.run([str(VB), "dump", str(bad)], capture_output=True, text=True)
        if proc2.returncode == 0:
            print("FAIL: ./vb dump accepted invalid magic!", file=sys.stderr)
            return 1

    print("VB_DUMP_TEST_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
