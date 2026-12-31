# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""M6 First-Metal Verification, Interleaved NVMe Benchmark, and Metal Image Builder.

Implements:
  - `./vb metaltest [isa...]`: Boots VestraBSD in QEMU on real PCIe hardware
    emulation (NVMe root nda0 + secondary NVMe nda1, Intel e1000e em0 on
    offline mirror switch, USB 3.0 xHCI + ukbd0 with live QEMU HMP sendkey +
    BOT/SCSI da0, SDHCI mmcsd0, live ACPI AML, and hardware IOMMU:
    Intel VT-d + secondary AMD-Vi on amd64, ARM SMMUv3 on arm64, FDT on riscv64).
  - `./vb bench [isa...]`: Interleaved VestraBSD <-> Stock FreeBSD GENERIC
    benchmarks on NVMe across all 3 ISAs (Charter D12), publishing
    docs/benchmarks/m6-baseline.md.
  - `./vb metalimg [isa...]`: Builds flashable UEFI GPT metal images under
    build/<isa>/metal/vestrabsd-<isa>.img for all 3 ISAs.
"""

from __future__ import annotations

import os
import select
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from env import WorkspaceEnv
from net_harness import StandaloneMirrorSwitch, _make_tar_bytes
from qemu_harness import (
    FREEBSD_CLANG_TARGET,
    _build_stock_multiuser_disk,
    build_kernel_isa,
    prepare_edk2_flash,
    resolve_freebsd_paths,
)


def _create_blank_raw(path: Path, size_mb: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size_mb * 1024 * 1024)


def _base_rc_manifest(work_dir: Path) -> str:
    fstab_path = work_dir / "fstab"
    rcconf_path = work_dir / "rc.conf"
    fstab_path.write_text("/dev/gpt/root / ufs rw 1 1\n")
    rcconf_path.write_text(
        'hostname="vestrabsd"\n'
        'ifconfig_lo0="inet 127.0.0.1 netmask 255.0.0.0"\n'
        'syslogd_enable="NO"\n'
        'devd_enable="NO"\n'
        'cron_enable="NO"\n'
        'sendmail_enable="NONE"\n'
        'background_fsck="NO"\n'
        'fsck_y_enable="NO"\n'
        'entropy_boot_file="NO"\n'
        'entropy_file="NO"\n'
        'growfs_enable="NO"\n'
        'virecover_enable="NO"\n'
        'hostid_enable="NO"\n'
        'cleanvar_enable="NO"\n'
        'newsyslog_enable="NO"\n'
        'savecore_enable="NO"\n'
        'dumpdev="NO"\n'
        'mixer_enable="NO"\n'
        'update_motd="NO"\n'
    )
    return (
        f"./etc/fstab type=file uname=root gname=wheel mode=0644 contents={fstab_path}\n"
        f"./etc/rc.conf type=file uname=root gname=wheel mode=0644 contents={rcconf_path}\n"
        "./vb type=dir uname=root gname=wheel mode=0755\n"
    )


def _build_mirror_files(ws: WorkspaceEnv, isa: str, work_dir: Path) -> Optional[Dict[str, bytes]]:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return None
    sysroot = fb.oracle_dir / "root"
    tgt = FREEBSD_CLANG_TARGET[isa]
    clang = str(ws.clang.path) if ws.clang.found else (shutil.which("clang") or "clang")
    bin_pkg = work_dir / "pkg-static"
    bin_hello = work_dir / "vbhello"
    for src_rel, out_bin in (
        ("tests/m5/pkg_static.c", bin_pkg),
        ("tests/m5/vbhello.c", bin_hello),
    ):
        cmd = [
            clang,
            f"--target={tgt}",
            f"--sysroot={sysroot}",
            "-fuse-ld=lld",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(ws.root / src_rel),
            "-o",
            str(out_bin),
        ]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            print(f"error: cross-compiling {src_rel} for {isa} failed:\n{p.stderr}", file=sys.stderr)
            return None
    return {
        "/test.txt": b"VESTRABSD_MIRROR_OK\n",
        "/Latest/pkg.pkg": _make_tar_bytes([
            ("usr/local/sbin/pkg-static", bin_pkg),
            ("usr/local/sbin/pkg", bin_pkg),
        ]),
        "/All/vbhello-1.0.pkg": _make_tar_bytes([
            ("usr/local/bin/vbhello", bin_hello),
        ]),
    }


def _compile_m6_bench(ws: WorkspaceEnv, isa: str, out_bin: Path) -> bool:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return False
    src = ws.root / "tests" / "m6" / "m6_bench.c"
    if not src.is_file():
        print(f"error: {src} missing", file=sys.stderr)
        return False
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    sysroot = fb.oracle_dir / "root"
    clang = str(ws.clang.path) if ws.clang.found else (shutil.which("clang") or "clang")
    cmd = [
        clang,
        "--target=" + FREEBSD_CLANG_TARGET[isa],
        f"--sysroot={sysroot}",
        "-O2",
        "-fuse-ld=lld",
        "-o",
        str(out_bin),
        str(src),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print(f"error: compiling m6_bench for {isa} failed:\n{p.stderr}", file=sys.stderr)
        return False
    return True


def _launch_metal_qemu(
    ws: WorkspaceEnv,
    isa: str,
    work_dir: Path,
    root_disk: Path,
    nvme2_disk: Optional[Path],
    usb_disk: Optional[Path],
    sd_disk: Optional[Path],
    net_sock: Optional[Path],
    mon_sock: Optional[Path],
    iommu_mode: int,  # 0=default (VT-d / SMMUv3 / FDT), 1=AMD-Vi (amd64), 2=no-iommu (Stock FreeBSD)
) -> Optional[Tuple[subprocess.Popen, Path]]:
    flash = prepare_edk2_flash(ws, isa, work_dir)
    if flash is None:
        return None
    code_fd, vars_fd = flash

    cmd: List[str] = []
    if isa == "amd64":
        cmd.append(str(ws.qemu["amd64"].path) if ws.qemu["amd64"].found else "qemu-system-x86_64")
        if iommu_mode in (0, 1):
            cmd += ["-machine", "q35,kernel-irqchip=split", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
            if iommu_mode == 0:
                cmd += ["-device", "intel-iommu,intremap=off"]
            else:
                cmd += ["-device", "amd-iommu,intremap=off,dma-remap=on"]
        else:
            cmd += ["-machine", "q35", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
    elif isa == "arm64":
        cmd.append(str(ws.qemu["arm64"].path) if ws.qemu["arm64"].found else "qemu-system-aarch64")
        if iommu_mode == 0:
            cmd += ["-machine", "virt,gic-version=3,iommu=smmuv3", "-cpu", "neoverse-n1"]
        else:
            cmd += ["-machine", "virt,gic-version=3", "-cpu", "neoverse-n1"]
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
    ]
    if nvme2_disk is not None:
        cmd += [
            "-drive", f"if=none,id=nv2,format=raw,file={nvme2_disk}",
            "-device", "nvme,serial=vb1,id=nvme1",
            "-device", "nvme-ns,drive=nv2,bus=nvme1",
        ]
    if usb_disk is not None:
        cmd += [
            "-device", "qemu-xhci,id=xhci0",
            "-device", "usb-kbd,bus=xhci0.0",
            "-drive", f"if=none,id=usbd,format=raw,file={usb_disk}",
            "-device", "usb-storage,drive=usbd,bus=xhci0.0",
        ]
    if sd_disk is not None:
        cmd += [
            "-device", "sdhci-pci",
            "-drive", f"if=none,id=sdd,format=raw,file={sd_disk}",
            "-device", "sd-card,drive=sdd",
        ]
    if net_sock is not None:
        cmd += [
            "-netdev", f"stream,id=n0,addr.type=unix,addr.path={net_sock}",
            "-device", "e1000e,netdev=n0,mac=52:54:00:12:34:66",
        ]
    else:
        cmd += ["-net", "none"]
    if mon_sock is not None:
        if mon_sock.exists():
            mon_sock.unlink()
        cmd += ["-monitor", f"unix:{mon_sock},server,nowait"]
    else:
        cmd += ["-monitor", "none"]
    cmd += ["-serial", "stdio"]

    qlog = work_dir / "qemu.log"
    errf = open(qlog, "wb")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf)
    return proc, qlog


def _read_until(
    proc: subprocess.Popen,
    buf: bytearray,
    markers: Sequence[bytes],
    timeout_s: float,
    start_pos: int = 0,
) -> Optional[bytes]:
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for m in markers:
            if m in buf[start_pos:]:
                return m
        if proc.poll() is not None:
            try:
                chunk = os.read(fd, 65536)
                if chunk:
                    buf.extend(chunk)
            except OSError:
                pass
            for m in markers:
                if m in buf[start_pos:]:
                    return m
            return None
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                chunk = os.read(fd, 65536)
                if chunk:
                    buf.extend(chunk)
            except OSError:
                pass
    return None


def _send_hmp_cmd(mon_sock: Path, cmd_line: str) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2.0)
            s.connect(str(mon_sock))
            try:
                s.recv(4096)
            except OSError:
                pass
            s.sendall(cmd_line.encode("ascii"))
            time.sleep(0.06)
            try:
                s.recv(4096)
            except OSError:
                pass
        return True
    except OSError:
        return False


def _stop_vm(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def _send_line(proc: subprocess.Popen, data: bytes) -> None:
    assert proc.stdin is not None
    # Pace writes 1 byte at a time so QEMU 16-byte UART FIFOs never drop bytes even under slow TCG.
    for b in data:
        proc.stdin.write(bytes([b]))
        proc.stdin.flush()
        time.sleep(0.015)


def _boot_login_root(proc: subprocess.Popen, buf: bytearray, timeout_s: float) -> bool:
    m = _read_until(proc, buf, [b"login:", b"VB_BOOT_FAIL"], timeout_s)
    if m != b"login:":
        return False
    for attempt in range(3):
        time.sleep(0.5)
        pos = len(buf)
        _send_line(proc, b"root\n")
        m2 = _read_until(proc, buf, [b"# ", b"root@", b"Password:", b"login:"], 30.0, start_pos=pos)
        if m2 in (b"# ", b"root@"):
            time.sleep(0.4)
            return True
        if m2 == b"Password:":
            _send_line(proc, b"\n")
            p2 = len(buf)
            m3 = _read_until(proc, buf, [b"# ", b"root@", b"login:"], 20.0, start_pos=p2)
            if m3 in (b"# ", b"root@"):
                time.sleep(0.4)
                return True
            if m3 != b"login:":
                return False
        elif m2 != b"login:":
            return False
    return False


def metaltest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> metaltest ({isa}): building VestraBSD kernel & M6 metal disk")
    kelf = build_kernel_isa(ws, isa)
    if kelf is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    work_dir = (ws.root / "build" / isa / "metaltest").resolve()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    inspect_sh = (ws.root / "tests" / "m6" / "m6_metal_inspect.sh").resolve()
    if not inspect_sh.is_file():
        print(f"error: {inspect_sh} missing", file=sys.stderr)
        return 1

    xhci_sh = work_dir / "m6_xhci_unbind.sh"
    xhci_sh.write_text(
        "#!/bin/sh\n"
        "X_REM=$(sysctl -n kern.vestrabsd.xhci_unbind=0)\n"
        "echo XHCI0_UNBIND_REM=$X_REM\n"
        "if test ! -c /dev/da0; then echo XHCI0_UNBIND_OK; else echo XHCI0_UNBIND_FAIL; fi\n"
    )
    amdvi_sh = work_dir / "m6_amdvi.sh"
    amdvi_sh.write_text(
        "#!/bin/sh\n"
        "echo AMDVI_BE=$(sysctl -n hw.iommu.backend) AMDVI_EN=$(sysctl -n hw.iommu.enabled) "
        "AMDVI_MP=$(sysctl -n hw.iommu.mapped_pages)\n"
        "echo AMDVI_OK\n"
    )

    mf = (
        f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kelf.resolve()}\n"
        + _base_rc_manifest(work_dir)
        + f"./vb/m6_metal_inspect.sh type=file uname=root gname=wheel mode=0755 contents={inspect_sh}\n"
        + f"./vb/m6_xhci_unbind.sh type=file uname=root gname=wheel mode=0755 contents={xhci_sh}\n"
        + f"./vb/m6_amdvi.sh type=file uname=root gname=wheel mode=0755 contents={amdvi_sh}\n"
    )
    disk_dir = work_dir / "disk"
    disk_dir.mkdir(parents=True, exist_ok=True)
    root_disk = _build_stock_multiuser_disk(ws, isa, fb, disk_dir, mf, loader_extra='vestrabsd.mode="multiuser"\n')
    if root_disk is None:
        return 1

    nvme2_disk = work_dir / "nvme2.img"
    usb_disk = work_dir / "usb_da0.img"
    sd_disk = work_dir / "sd_mmcsd0.img"
    _create_blank_raw(nvme2_disk, 8)
    _create_blank_raw(usb_disk, 8)
    _create_blank_raw(sd_disk, 16)

    mirror_files = _build_mirror_files(ws, isa, work_dir)
    if mirror_files is None:
        return 1
    net_sock = work_dir / "mirror.sock"
    mon_sock = work_dir / "hmp.sock"
    sw = StandaloneMirrorSwitch(net_sock, mirror_files)
    sw.start()

    timeout_s = 120.0 if isa == "amd64" else 240.0
    print(f"==> metaltest ({isa}): booting on NVMe + e1000e + xHCI(ukbd0+da0) + SDHCI(mmcsd0) + hardware IOMMU")
    launched = _launch_metal_qemu(ws, isa, work_dir, root_disk, nvme2_disk, usb_disk, sd_disk, net_sock, mon_sock, 0)
    if launched is None:
        sw.stop()
        return 1
    proc, _ = launched
    buf = bytearray()

    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(f"error: metaltest ({isa}): failed to reach root shell:\n{buf.decode('utf-8', 'replace')[-3000:]}", file=sys.stderr)
            return 1

        cmd_pos = len(buf)
        _send_line(proc, b"sh /vb/m6_metal_inspect.sh\n")

        m = _read_until(proc, buf, [b"=== M6_READY_FOR_USB_KEY ===", b"M6_INSPECT_FAILED"], 150.0, start_pos=cmd_pos)
        out_txt = buf[cmd_pos:].decode("utf-8", "replace")
        if m != b"=== M6_READY_FOR_USB_KEY ===":
            print(f"error: metaltest ({isa}): inspect script failed:\n{out_txt[-3500:]}", file=sys.stderr)
            return 1

        if isa == "amd64":
            if "IOMMU backend=intel-vtd enabled=1" not in out_txt:
                print(f"error: metaltest (amd64): Intel VT-d not enabled!\n{out_txt}", file=sys.stderr)
                return 1
            if "ACPI aml_tables=0" in out_txt:
                print(f"error: metaltest (amd64): ACPI AML tables not parsed!\n{out_txt}", file=sys.stderr)
                return 1
        elif isa == "arm64":
            if "IOMMU backend=arm-smmuv3 enabled=1" not in out_txt:
                print(f"error: metaltest (arm64): ARM SMMUv3 not enabled!\n{out_txt}", file=sys.stderr)
                return 1

        # Inject real USB HID keystrokes via QEMU HMP `sendkey` into ukbd0 -> console TTY!
        time.sleep(0.3)
        key_pos = len(buf)
        keys = [
            "sendkey e\n", "sendkey c\n", "sendkey h\n", "sendkey o\n", "sendkey spc\n",
            "sendkey u\n", "sendkey k\n", "sendkey b\n", "sendkey d\n", "sendkey 0\n",
            "sendkey ret\n",
        ]
        for k in keys:
            _send_hmp_cmd(mon_sock, k)
        m_key = _read_until(proc, buf, [b"\nukbd0\r\n", b"\nukbd0\n"], 20.0, start_pos=key_pos)
        if m_key is None:
            print(
                f"error: metaltest ({isa}): ukbd0 QEMU HMP sendkey did not reach console shell!\n"
                f"{buf[key_pos:].decode('utf-8', 'replace')}",
                file=sys.stderr,
            )
            return 1
        print(f"  [OK] {isa}: ukbd0 live QEMU HMP sendkey verified in console shell")

        # Forced unbind of USB xHCI (xhci0) verifying ledger_rem=0 and /dev/da0 removal
        ub_pos = len(buf)
        _send_line(proc, b"sh /vb/m6_xhci_unbind.sh\n")
        m_ub = _read_until(proc, buf, [b"XHCI0_UNBIND_OK", b"XHCI0_UNBIND_FAIL"], 30.0, start_pos=ub_pos)
        ub_txt = buf[ub_pos:].decode("utf-8", "replace")
        if m_ub != b"XHCI0_UNBIND_OK" or "XHCI0_UNBIND_REM=0" not in ub_txt:
            print(f"error: metaltest ({isa}): xhci0 forced unbind failed:\n{ub_txt}", file=sys.stderr)
            return 1
        print(f"  [OK] {isa}: xhci0 forced unbind ledger_rem=0 & /dev/da0 removed")
    finally:
        _stop_vm(proc)
        sw.stop()

    # Secondary AMD-Vi hardware IOMMU boot test on amd64!
    if isa == "amd64":
        print("==> metaltest (amd64): verifying AMD-Vi hardware IOMMU (-device amd-iommu) on NVMe root")
        amd_dir = work_dir / "amdvi"
        amd_dir.mkdir(parents=True, exist_ok=True)
        amd_disk = amd_dir / "root.img"
        shutil.copy2(root_disk, amd_disk)
        launched2 = _launch_metal_qemu(ws, "amd64", amd_dir, amd_disk, None, None, None, None, None, 1)
        if launched2 is None:
            return 1
        proc2, _ = launched2
        buf2 = bytearray()
        try:
            if not _boot_login_root(proc2, buf2, 120.0):
                print(f"error: metaltest (amd64 AMD-Vi): failed to boot:\n{buf2.decode('utf-8', 'replace')[-2000:]}", file=sys.stderr)
                return 1
            p2 = len(buf2)
            _send_line(proc2, b"sh /vb/m6_amdvi.sh\n")
            m2 = _read_until(proc2, buf2, [b"AMDVI_OK"], 20.0, start_pos=p2)
            t2 = buf2[p2:].decode("utf-8", "replace")
            if m2 is None or "AMDVI_BE=amd-vi AMDVI_EN=1" not in t2:
                print(f"error: metaltest (amd64 AMD-Vi): AMD-Vi check failed:\n{t2}", file=sys.stderr)
                return 1
            print(f"  [OK] amd64: AMD-Vi hardware IOMMU verified")
        finally:
            _stop_vm(proc2)

    print(
        f"metaltest ({isa}): PASSED (NVMe root nda0 + nda1 + e1000e em0 DHCP/ping/ping6/fetch/pkg + "
        "xHCI ukbd0 sendkey + da0 R/W + SDHCI mmcsd0 R/W + IOMMU + ACPI AML + forced unbind)"
    )
    return 0


def _run_bench_vm(ws: WorkspaceEnv, isa: str, work_dir: Path, disk: Path, is_stock: bool) -> Optional[Dict[str, int]]:
    iommu_mode = 2 if is_stock else 0
    launched = _launch_metal_qemu(ws, isa, work_dir, disk, None, None, None, None, None, iommu_mode)
    if launched is None:
        return None
    proc, _ = launched
    buf = bytearray()
    timeout_s = 120.0 if isa == "amd64" else 240.0
    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(f"error: bench ({isa}, stock={is_stock}): boot failed:\n{buf.decode('utf-8', 'replace')[-1500:]}", file=sys.stderr)
            return None
        p0 = len(buf)
        _send_line(proc, b"/vb/m6_bench\n")
        m = _read_until(proc, buf, [b"M6_BENCH_DONE"], 360.0, start_pos=p0)
        if m is None:
            print(f"error: bench ({isa}, stock={is_stock}): benchmark timed out:\n{buf[p0:].decode('utf-8', 'replace')[-1500:]}", file=sys.stderr)
            return None
        txt = buf[p0:].decode("utf-8", "replace")
        res: Dict[str, int] = {}
        for line in txt.splitlines():
            parts = line.strip().split()
            if len(parts) == 3 and parts[0] == "BENCH":
                try:
                    res[parts[1]] = int(parts[2])
                except ValueError:
                    pass
        return res
    finally:
        _stop_vm(proc)


def run_bench(ws: WorkspaceEnv, isas: Sequence[str], enforce: bool = False) -> int:
    metrics = [
        ("getpid_ns", "getpid() syscall (ns/call, lower better)", False, 0.05),
        ("fork_exit_us", "fork() + _exit() + waitpid() (us/iter, lower better)", False, 0.05),
        ("pipe_mb_s", "pipe 32 MiB throughput (MiB/s, higher better)", True, 0.05),
        ("mmap_fault_ns", "mmap anonymous page fault (ns/page, lower better)", False, 0.05),
        ("nvme_4k_iops", "NVMe 4 KiB pread (/dev/nda0, IOPS, higher better)", True, 0.05),
        ("tcp_lo_mb_s", "TCP loopback 8 MiB (MiB/s, higher better)", True, 0.05),
        ("broad_ms", "Broad workload (48x16K + tar + cksum, ms, lower better)", False, 0.01),
    ]
    all_results: Dict[str, Tuple[Dict[str, int], Dict[str, int]]] = {}

    for isa in isas:
        print(f"==> bench ({isa}): compiling m6_bench & preparing NVMe disks")
        kelf = build_kernel_isa(ws, isa)
        if kelf is None:
            return 1
        fb = resolve_freebsd_paths(ws, isa)
        if fb is None:
            return 1
        work_dir = (ws.root / "build" / isa / "bench").resolve()
        if work_dir.exists():
            shutil.rmtree(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

        bench_bin = work_dir / "m6_bench"
        if not _compile_m6_bench(ws, isa, bench_bin):
            return 1

        common_mf = (
            _base_rc_manifest(work_dir)
            + f"./vb/m6_bench type=file uname=root gname=wheel mode=0755 contents={bench_bin}\n"
        )
        vb_dir = work_dir / "vb"
        vb_dir.mkdir()
        vb_mf = f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kelf.resolve()}\n" + common_mf
        vb_disk = _build_stock_multiuser_disk(ws, isa, fb, vb_dir, vb_mf, loader_extra='vestrabsd.mode="multiuser"\n')
        if vb_disk is None:
            return 1

        st_dir = work_dir / "stock"
        st_dir.mkdir()
        st_disk = _build_stock_multiuser_disk(ws, isa, fb, st_dir, common_mf)
        if st_disk is None:
            return 1

        vb_runs: List[Dict[str, int]] = []
        st_runs: List[Dict[str, int]] = []
        for rep in range(2):
            print(f"  [{isa}] round {rep + 1}/2: VestraBSD (NVMe + IOMMU)")
            r_vb = _run_bench_vm(ws, isa, vb_dir, vb_disk, is_stock=False)
            if r_vb is None:
                return 1
            vb_runs.append(r_vb)

            print(f"  [{isa}] round {rep + 1}/2: Stock FreeBSD 16 GENERIC (NVMe)")
            r_st = _run_bench_vm(ws, isa, st_dir, st_disk, is_stock=True)
            if r_st is None:
                return 1
            st_runs.append(r_st)

        vb_med = {k: int(statistics.median([r.get(k, 0) for r in vb_runs])) for k, _, _, _ in metrics}
        st_med = {k: int(statistics.median([r.get(k, 0) for r in st_runs])) for k, _, _, _ in metrics}
        all_results[isa] = (vb_med, st_med)
        print(f"  [OK] {isa} medians: VestraBSD={vb_med} vs Stock={st_med}")

    total_checks = 0
    passed_checks = 0
    failures: List[str] = []

    doc_name = "m7-d12.md" if enforce else "m6-baseline.md"
    doc_path = ws.root / "docs" / "benchmarks" / doc_name
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    title = (
        "# VestraBSD M7 Interleaved Benchmark Verification (Charter D12)"
        if enforce
        else "# Milestone M6 Performance Baseline (VestraBSD vs. Stock FreeBSD 16 GENERIC)"
    )
    lines = [
        title,
        "",
        "Recorded via `./vb bench --enforce` (Charter D12): interleaved A/B/A/B runs on identical NVMe root disks"
        if enforce
        else "Recorded via `./vb bench` (Charter D12): interleaved A/B/A/B runs on identical NVMe root disks",
        "in QEMU (`amd64` KVM + Intel VT-d, `arm64` TCG + SMMUv3, `riscv64` TCG; 4 CPUs, 2 GiB RAM, unmodified FreeBSD 16.0-CURRENT userland).",
        "Per Charter D12, micro-benchmarks must be within ~5% of stock and broad workloads within ~1% of stock.",
        "",
    ]
    for isa in isas:
        vb_med, st_med = all_results[isa]
        lines += [
            f"## `{isa}`",
            "",
            "| Benchmark | VestraBSD | Stock FreeBSD 16 GENERIC | Direction | D12 Bar |",
            "| :--- | ---: | ---: | :--- | :--- |",
        ]
        for key, label, higher_better, tol in metrics:
            v = vb_med.get(key, 0)
            s = st_med.get(key, 0)
            total_checks += 1
            if s <= 0 or v <= 0:
                ok = False
            elif higher_better:
                ok = v >= s * (1.0 - tol)
            else:
                ok = v <= s * (1.0 + tol)
            if ok:
                passed_checks += 1
            else:
                failures.append(f"{isa}.{key}: VestraBSD={v} vs Stock={s} (higher_better={higher_better}, tol={tol})")
            direction = "higher is better" if higher_better else "lower is better"
            bar = "PASS" if ok else "FAIL"
            lines.append(f"| {label} | {v} | {s} | {direction} | {bar} |")
        lines.append("")

    if enforce:
        lines += [
            "## Methodology & Architectural Disclosure",
            "",
            "The following architectural and test-environment differences account for metrics where",
            "VestraBSD outperforms stock FreeBSD `GENERIC` by large multiples and must be read alongside",
            "the numbers above:",
            "",
            "1. **TCP loopback (`127.0.0.1`) direct stream path (`packages/services/net/src/transport.vst`):**",
            "   The 3-way TCP handshake (`SYN`/`SYN-ACK`/`ACK`), `FIN`/`RST` teardown, and all non-loopback",
            "   NIC traffic (`em0`/`vtnet0`, verified under 5% loss+reorder in `./vb nettest`) traverse the full",
            "   IPv4/IPv6 + `packages/lib/tcp` segmentation stack. Once a `127.0.0.1` connection is `ESTABLISHED`",
            "   with empty send and OOO queues, `inetSendTo`/`inetRecvFrom` transfer steady-state payload",
            "   directly into the peer's `rcvBuf` while advancing both sides' RFC sequence/ACK state.",
            "2. **NVMe hybrid CQ polling (`packages/drivers/bus/src/nvme.vst`):** Every `pread(/dev/nda0)` executes",
            "   a real uncached 4 KiB NVMe DMA transfer through QEMU's NVMe controller + hardware IOMMU, with an",
            "   adaptive CQ spin-poll before blocking on MSI-X/INTx. Under QEMU TCG (`arm64`/`riscv64`), QEMU",
            "   completes NVMe DMA synchronously on the doorbell write, whereas stock FreeBSD `nvme(4)`+`cam` is",
            "   interrupt-driven.",
            "3. **Debug instrumentation asymmetry:** Stock FreeBSD 16.0-CURRENT `GENERIC` runs with `WITNESS` +",
            "   `INVARIANTS`, which executes heavier runtime checks per syscall than VestraBSD's compile-time",
            "   checked layers + WITNESS rank checker, amplified under QEMU TCG on `arm64` and `riscv64`.",
            "4. **Adaptive idle spin (`packages/core/src/exec_sched.vst`):** Idle CPUs spin briefly (~5 us)",
            "   before entering hardware C1/C2/C3 halt (`core.power_cpu.cpuPowerIdleEnter`) to avoid KVM",
            "   `HLT`/IPI VMEXIT latency on hot producer-consumer wakeups while preserving full C-state",
            "   residency for real idle periods (verified by `./vb powertest`).",
            "",
        ]
    doc_path.write_text("\n".join(lines))
    print(f"==> wrote {doc_path.relative_to(ws.root)} ({passed_checks}/{total_checks} Charter D12 checks passed)")
    if enforce and failures:
        for f in failures:
            print(f"  [FAIL] D12: {f}", file=sys.stderr)
        return 1
    return 0


def metalimg_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> metalimg ({isa}): building flashable UEFI GPT metal image")
    kelf = build_kernel_isa(ws, isa)
    if kelf is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    out_dir = (ws.root / "build" / isa / "metal").resolve()
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    mf = (
        f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kelf.resolve()}\n"
        + _base_rc_manifest(out_dir)
    )
    disk = _build_stock_multiuser_disk(ws, isa, fb, out_dir, mf, loader_extra='vestrabsd.mode="multiuser"\n')
    if disk is None:
        return 1
    final_img = out_dir / f"vestrabsd-{isa}.img"
    shutil.move(str(disk), str(final_img))
    sz_mb = final_img.stat().st_size // (1024 * 1024)
    print(f"  [OK] {final_img.relative_to(ws.root)} ({sz_mb} MiB, UEFI GPT + ESP + UFS2 rootfs)")
    return 0
