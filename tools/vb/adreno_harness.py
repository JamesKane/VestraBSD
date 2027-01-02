# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Track G6 (Qualcomm Adreno 690 `msm.ko` & SC8280XP MDSS v8.1 Display)
3-ISA QEMU Verification Harness (`./vb adrentest`)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from build_kernel import build_kernel_isa, build_modules_isa
from env import WorkspaceEnv
from metal_harness import (
    _base_rc_manifest,
    _boot_login_root,
    _read_until,
    _send_line,
    _stop_vm,
)
from qemu_harness import (
    FREEBSD_CLANG_TARGET,
    _build_stock_multiuser_disk,
    prepare_edk2_flash,
    resolve_freebsd_paths,
)


def _compile_adren_job(ws: WorkspaceEnv, isa: str, out_bin: Path) -> bool:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return False
    src = ws.root / "tests" / "g6" / "adren_job.c"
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
        str(src),
        "-o",
        str(out_bin),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print(f"error: compiling tests/g6/adren_job.c for {isa} failed:\n{p.stderr}", file=sys.stderr)
        return False
    return True


def _launch_adreno_qemu(
    ws: WorkspaceEnv,
    isa: str,
    work_dir: Path,
    root_disk: Path,
) -> Optional[Tuple[subprocess.Popen, Path]]:
    flash = prepare_edk2_flash(ws, isa, work_dir)
    if flash is None:
        return None
    code_fd, vars_fd = flash

    cmd: List[str] = []
    if isa == "amd64":
        cmd.append(str(ws.qemu["amd64"].path) if ws.qemu["amd64"].found else "qemu-system-x86_64")
        cmd += ["-machine", "q35,kernel-irqchip=split", "-accel", "kvm", "-accel", "tcg", "-cpu", "max", "-device", "intel-iommu,intremap=off"]
    elif isa == "arm64":
        cmd.append(str(ws.qemu["arm64"].path) if ws.qemu["arm64"].found else "qemu-system-aarch64")
        cmd += ["-machine", "virt,gic-version=3,iommu=smmuv3", "-cpu", "neoverse-n1"]
    elif isa == "riscv64":
        cmd.append(str(ws.qemu["riscv64"].path) if ws.qemu["riscv64"].found else "qemu-system-riscv64")
        cmd += ["-machine", "virt,acpi=off", "-cpu", "max", "-boot", "menu=on,splash-time=0"]
    else:
        return None

    cmd += [
        "-smp", "4",
        "-m", "2G",
        "-display", "none",
        "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code_fd}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-drive", f"if=none,id=disk,format=raw,file={root_disk}",
        "-device", "nvme,serial=vb0,id=nvme0",
        "-device", "nvme-ns,drive=disk,bus=nvme0,bootindex=0",
        "-device", "virtio-rng-pci",
        "-device", "virtio-gpu-pci,iommu_platform=on" if isa in ("amd64", "arm64") else "virtio-gpu-pci",
        "-net", "none",
        "-serial", "stdio",
    ]

    qlog = work_dir / "qemu.log"
    errf = open(qlog, "wb")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf)
    return proc, qlog


def adrentest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> adrentest ({isa}): building kernel, msm.ko, and FreeBSD adren_job binary")
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    mods = build_modules_isa(ws, isa)
    if mods is None or "msm" not in mods:
        print(f"error: msm.ko missing for {isa}", file=sys.stderr)
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1

    work = (ws.root / "build" / isa / "qemu" / "adrentest").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    adren_bin = work / "adren_job"
    if not _compile_adren_job(ws, isa, adren_bin):
        return 1

    inspect_sh = ws.root / "tests" / "g6" / "g6_adreno_inspect.sh"
    extra_manifest = (
        _base_rc_manifest(work)
        + f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kernel_path}\n"
        + f"./boot/kernel/msm.ko type=file uname=root gname=wheel mode=0555 contents={mods['msm']}\n"
        + f"./vb/adren_job type=file uname=root gname=wheel mode=0755 contents={adren_bin}\n"
        + f"./vb/g6_adreno_inspect.sh type=file uname=root gname=wheel mode=0755 contents={inspect_sh}\n"
    )
    loader_extra = 'vestrabsd.mode="multiuser"\n'
    print(f"==> adrentest ({isa}): building FreeBSD UFS2 root disk")
    disk_img = _build_stock_multiuser_disk(ws, isa, fb, work, extra_manifest, loader_extra=loader_extra)
    if disk_img is None:
        return 1

    print(f"==> adrentest ({isa}): booting VestraBSD with Adreno 690 + MDSS v8.1 (4 CPUs)")
    launched = _launch_adreno_qemu(ws, isa, work, disk_img)
    if launched is None:
        return 1
    proc, qlog = launched
    buf = bytearray()
    timeout_s = 120.0 if isa == "amd64" else 240.0
    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(f"error: adrentest ({isa}) failed to reach login: prompt", file=sys.stderr)
            (work / "serial.log").write_bytes(bytes(buf))
            print(buf.decode("utf-8", errors="replace")[-3000:], file=sys.stderr)
            return 1

        _read_until(proc, buf, [b"# ", b"root@"], 20.0, start_pos=max(0, len(buf) - 128))
        mark = len(buf)
        _send_line(proc, b"sh /vb/g6_adreno_inspect.sh; printf 'TRACK_G6_%s\\n' DONE\n")
        done = _read_until(
            proc,
            buf,
            [b"TRACK_G6_DONE", b"PANIC:", b"VB_BOOT_FAIL"],
            150.0,
            start_pos=mark,
        )
        out_s = buf[mark:].decode("utf-8", errors="replace")
        if done != b"TRACK_G6_DONE" or "TRACK_G6_ALL_PASS" not in out_s or "VB_G6_ADRENO_TEST_OK" not in out_s:
            print(f"error: adrentest ({isa}) g6_adreno_inspect.sh FAILED; see {work / 'serial.log'}", file=sys.stderr)
            (work / "serial.log").write_bytes(bytes(buf))
            print(out_s[-4000:], file=sys.stderr)
            return 1

        _read_until(proc, buf, [b"# "], 15.0, start_pos=max(0, len(buf) - 32))
        hmark = len(buf)
        _send_line(proc, b"halt -p\n")
        hres = _read_until(proc, buf, [b"VB_BOOT_OK", b"PANIC:"], 45.0, start_pos=hmark)
        (work / "serial.log").write_bytes(bytes(buf))
        if hres != b"VB_BOOT_OK":
            print(f"error: adrentest ({isa}) did not observe clean VB_BOOT_OK on halt -p", file=sys.stderr)
            return 1

        print(
            f"  [OK] adrentest ({isa}): msm.ko, dynamic sysctls, IFPC wake, msm 1.13 UAPI/VM_BIND/PM4/sync_file/timeline, "
            f"2-FD CB0 isolation, PRIME, MDSS atomic flip, hang recovery, kldunload(ledger_rem=0) PASS"
        )
        return 0
    finally:
        _stop_vm(proc)
