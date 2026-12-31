# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Track K1 Loadable Kernel Module 3-ISA Verification Harness (`./vb modtest`)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from build_kernel import build_kernel_isa, build_modules_isa
from env import WorkspaceEnv
from metal_harness import (
    _base_rc_manifest,
    _boot_login_root,
    _launch_metal_qemu,
    _read_until,
    _send_line,
    _stop_vm,
)
from qemu_harness import (
    FREEBSD_CLANG_TARGET,
    _build_stock_multiuser_disk,
    resolve_freebsd_paths,
)


def _compile_mod_suite(ws: WorkspaceEnv, isa: str, out_bin: Path) -> bool:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return False
    src = ws.root / "tests" / "k" / "mod_suite.c"
    if not src.is_file():
        print(f"error: {src} missing", file=sys.stderr)
        return False
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    sysroot = fb.oracle_dir / "root"
    clang = str(ws.clang.path) if ws.clang.found else (shutil.which("clang") or "clang")
    cmd = [
        clang,
        f"--target={FREEBSD_CLANG_TARGET[isa]}",
        f"--sysroot={sysroot}",
        "-fuse-ld=lld",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-lpthread",
        str(src),
        "-o",
        str(out_bin),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print(f"error: compiling tests/k/mod_suite.c for {isa} failed:\n{p.stderr}", file=sys.stderr)
        return False
    return True


def modtest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> modtest ({isa}): building kernel + 5 zero-unsafe .ko modules")
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    modules = build_modules_isa(ws, isa)
    if modules is None or len(modules) < 5:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1

    work = (ws.root / "build" / isa / "qemu" / "modtest").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    suite_bin = work / "mod_suite"
    if not _compile_mod_suite(ws, isa, suite_bin):
        return 1

    run_sh = work / "run_modtest.sh"
    run_sh.write_text(
        "#!/bin/sh\n"
        "set -e\n"
        "echo '=== stock kldstat -v (with preloaded vb_preload_drv) ==='\n"
        "/sbin/kldstat -v\n"
        "/vb/mod_suite\n"
        "echo '=== stock kldload/kldstat/kldunload CLI check ==='\n"
        "/sbin/kldload vb_sample_drv\n"
        "/sbin/kldstat -n vb_sample_drv\n"
        "/sbin/kldunload vb_sample_drv\n"
        "/sbin/sysctl kern.module_path kern.vb.foreign_modules kern.vb.modules.loaded "
        "kern.vb.modules.preloaded kern.vb.modules.total_loads kern.vb.modules.total_unloads "
        "kern.vb.modules.abi_rejections kern.vb.modules.last_unload_ledger_rem kern.vb.modules.abi_hash\n"
        "echo VB_MODTEST_OK\n"
    )

    extra_manifest = (
        _base_rc_manifest(work)
        + f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kernel_path}\n"
        + f"./vb/mod_suite type=file uname=root gname=wheel mode=0755 contents={suite_bin}\n"
        + f"./vb/run_modtest.sh type=file uname=root gname=wheel mode=0755 contents={run_sh}\n"
    )
    for mod_name, ko_path in sorted(modules.items()):
        extra_manifest += f"./boot/kernel/{mod_name}.ko type=file uname=root gname=wheel mode=0555 contents={ko_path}\n"

    loader_extra = (
        'vestrabsd.mode="multiuser"\n'
        'vb_preload_drv_load="YES"\n'
    )
    print(f"==> modtest ({isa}): building FreeBSD UFS2 root disk with preloaded vb_preload_drv.ko")
    disk_img = _build_stock_multiuser_disk(ws, isa, fb, work, extra_manifest, loader_extra=loader_extra)
    if disk_img is None:
        return 1

    print(f"==> modtest ({isa}): booting VestraBSD in QEMU (4 CPUs, stock loader.efi)")
    launched = _launch_metal_qemu(
        ws=ws,
        isa=isa,
        work_dir=work,
        root_disk=disk_img,
        nvme2_disk=None,
        usb_disk=None,
        sd_disk=None,
        net_sock=None,
        mon_sock=None,
        iommu_mode=2,
    )
    if launched is None:
        return 1
    proc, qlog = launched
    buf = bytearray()
    timeout_s = 120.0 if isa == "amd64" else 240.0
    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(f"error: modtest ({isa}) failed to reach login: prompt", file=sys.stderr)
            (work / "serial.log").write_bytes(bytes(buf))
            print(buf.decode("utf-8", errors="replace")[-3000:], file=sys.stderr)
            return 1

        # Wait briefly for shell prompt after login, then run /vb/run_modtest.sh
        _read_until(proc, buf, [b"# ", b"root@"], 20.0, start_pos=max(0, len(buf) - 128))
        mark = len(buf)
        _send_line(proc, b"sh /vb/run_modtest.sh\n")
        found = _read_until(
            proc,
            buf,
            [b"VB_MODTEST_OK", b"MOD_SUITE_FAIL", b"PANIC:", b"VB_BOOT_FAIL"],
            timeout_s,
            start_pos=mark,
        )
        (work / "serial.log").write_bytes(bytes(buf))
        if found != b"VB_MODTEST_OK":
            print(f"error: modtest ({isa}) failed (marker={found!r}); see {work / 'serial.log'}", file=sys.stderr)
            print(buf.decode("utf-8", errors="replace")[-4000:], file=sys.stderr)
            return 1

        # Wait for shell prompt, then verify clean halt
        _read_until(proc, buf, [b"# ", b"root@"], 15.0, start_pos=max(0, len(buf) - 64))
        hmark = len(buf)
        _send_line(proc, b"halt -p\n")
        hfound = _read_until(proc, buf, [b"VB_BOOT_OK"], 30.0, start_pos=hmark)
        (work / "serial.log").write_bytes(bytes(buf))
        if hfound != b"VB_BOOT_OK":
            print(f"error: modtest ({isa}) did not observe clean VB_BOOT_OK on halt -p", file=sys.stderr)
            return 1
        text_out = buf.decode("utf-8", errors="replace")
        if "VB_MOD_SUITE_PASS" not in text_out or "vb_preload_drv" not in text_out:
            print(f"error: modtest ({isa}) missing expected output markers", file=sys.stderr)
            return 1
        print(f"  [OK] modtest ({isa}): preloaded .ko, ABI rejection, kldsym/deps, 4-thread driver & FS unload stress, stock kld* CLI PASS")
        return 0
    finally:
        _stop_vm(proc)
        _ = qlog
