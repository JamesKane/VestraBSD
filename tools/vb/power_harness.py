# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""M7 Power Proof Verification Harness (`./vb powertest [isa...]`).

Boots VestraBSD on NVMe + hardware IOMMU across amd64, arm64, and riscv64,
verifies idle power-island gating, demand wake & break-even auto power-down,
step-2 failure reverse rollback & recovery, unified multi-engine thermal
budgeting (`allocated_mw <= budget_mw`, adaptive 25 ms poll, fan ramp,
scheduler thermal ceiling), 97 C critical emergency trip, `/dev/acpi`,
C1/C2/C3 residency, live unmodified stock FreeBSD `powerd(8)`, and clean
`halt -p` island quiescing.
"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

from env import WorkspaceEnv
from metal_harness import (
    _base_rc_manifest,
    _boot_login_root,
    _launch_metal_qemu,
    _read_until,
    _send_line,
    _stop_vm,
)
from qemu_harness import _build_stock_multiuser_disk, build_kernel_isa, resolve_freebsd_paths


def powertest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> powertest ({isa}): building VestraBSD kernel & M7 power test disk")
    kelf = build_kernel_isa(ws, isa)
    if kelf is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1

    work_dir = (ws.root / "build" / isa / "powertest").resolve()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    inspect_sh = (ws.root / "tests" / "m7" / "m7_power_inspect.sh").resolve()
    if not inspect_sh.is_file():
        print(f"error: {inspect_sh} missing", file=sys.stderr)
        return 1

    mf = (
        f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kelf.resolve()}\n"
        + _base_rc_manifest(work_dir)
        + f"./vb/m7_power_inspect.sh type=file uname=root gname=wheel mode=0755 contents={inspect_sh}\n"
    )
    disk_dir = work_dir / "disk"
    disk_dir.mkdir(parents=True, exist_ok=True)
    root_disk = _build_stock_multiuser_disk(ws, isa, fb, disk_dir, mf, loader_extra='vestrabsd.mode="multiuser"\n')
    if root_disk is None:
        return 1

    timeout_s = 120.0 if isa == "amd64" else 240.0
    print(f"==> powertest ({isa}): booting VestraBSD for M7 power/thermal/powerd verification")
    launched = _launch_metal_qemu(ws, isa, work_dir, root_disk, None, None, None, None, None, 0)
    if launched is None:
        return 1
    proc, _ = launched
    buf = bytearray()

    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(
                f"error: powertest ({isa}): failed to reach root shell:\n{buf.decode('utf-8', 'replace')[-3000:]}",
                file=sys.stderr,
            )
            return 1

        cmd_pos = len(buf)
        _send_line(proc, b"sh /vb/m7_power_inspect.sh\n")
        m = _read_until(proc, buf, [b"=== M7_POWER_OK ===", b"FAIL:"], 150.0, start_pos=cmd_pos)
        out_txt = buf[cmd_pos:].decode("utf-8", "replace")
        if m != b"=== M7_POWER_OK ===":
            print(f"error: powertest ({isa}): inspect script failed:\n{out_txt[-3500:]}", file=sys.stderr)
            return 1

        for line in out_txt.splitlines():
            s = line.strip()
            if s.startswith(
                (
                    "ISLANDS_",
                    "THERMAL_",
                    "DOMAINS ",
                    "ACPI_CPU ",
                    "CPU_SCALING ",
                    "POWERD_LIVE ",
                )
            ):
                print(f"  [{isa}] {s}")

        # Sync on shell prompt before issuing clean `halt -p` so we verify island quiescing!
        _read_until(proc, buf, [b"# "], 15.0, start_pos=len(buf) - 16)
        time.sleep(0.2)
        halt_pos = len(buf)
        _send_line(proc, b"halt -p\n")
        mh = _read_until(proc, buf, [b"VB_BOOT_OK"], 45.0, start_pos=halt_pos)
        halt_txt = buf[halt_pos:].decode("utf-8", "replace")
        if mh != b"VB_BOOT_OK" or "power: shutdown quiesced" not in halt_txt:
            print(f"error: powertest ({isa}): clean halt/quiesce check failed:\n{halt_txt[-1500:]}", file=sys.stderr)
            return 1
        print(f"  [OK] {isa}: clean halt -p island quiesce verified")
    finally:
        _stop_vm(proc)

    print(f"powertest ({isa}): PASSED (islands + rollback + thermal budget + emergency trip + C-states + powerd + quiesce)")
    return 0
