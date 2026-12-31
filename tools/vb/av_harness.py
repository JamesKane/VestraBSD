# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Track H (Input, USB HID, & OSS Sound) 3-ISA QEMU Verification Harness (`./vb avtest`)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

from build_kernel import build_kernel_isa
from env import WorkspaceEnv
from metal_harness import (
    _base_rc_manifest,
    _boot_login_root,
    _read_until,
    _send_hmp_cmd,
    _send_line,
    _stop_vm,
)
from qemu_harness import (
    FREEBSD_CLANG_TARGET,
    _build_stock_multiuser_disk,
    prepare_edk2_flash,
    resolve_freebsd_paths,
)


def _compile_av_test(ws: WorkspaceEnv, isa: str, out_bin: Path) -> bool:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return False
    src = ws.root / "tests" / "h" / "h_av_test.c"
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
        print(f"error: compiling tests/h/h_av_test.c for {isa} failed:\n{p.stderr}", file=sys.stderr)
        return False
    return True


def _launch_av_qemu(
    ws: WorkspaceEnv,
    isa: str,
    work_dir: Path,
    root_disk: Path,
    mon_sock: Path,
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

    if mon_sock.exists():
        mon_sock.unlink()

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
        "-audiodev", "none,id=snd0",
        "-device", "virtio-keyboard-pci",
        "-device", "virtio-mouse-pci",
        "-device", "virtio-tablet-pci",
        "-device", "virtio-sound-pci,audiodev=snd0",
        "-device", "intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-device", "qemu-xhci,id=xhci0,p2=8,p3=4",
        "-device", "usb-kbd,bus=xhci0.0",
        "-device", "usb-mouse,bus=xhci0.0",
        "-device", "usb-tablet,bus=xhci0.0",
        "-device", "usb-audio,bus=xhci0.0,audiodev=snd0",
        "-net", "none",
        "-monitor", f"unix:{mon_sock},server,nowait",
        "-serial", "stdio",
    ]

    qlog = work_dir / "qemu.log"
    errf = open(qlog, "wb")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf)
    return proc, qlog


def avtest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> avtest ({isa}): building kernel and FreeBSD Track H verification binary")
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1

    work = (ws.root / "build" / isa / "qemu" / "avtest").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    av_bin = work / "h_av_test"
    if not _compile_av_test(ws, isa, av_bin):
        return 1

    inspect_sh = ws.root / "tests" / "h" / "h_av_inspect.sh"
    extra_manifest = (
        _base_rc_manifest(work)
        + f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kernel_path}\n"
        + f"./vb/h_av_test type=file uname=root gname=wheel mode=0755 contents={av_bin}\n"
        + f"./vb/h_av_inspect.sh type=file uname=root gname=wheel mode=0755 contents={inspect_sh}\n"
    )
    loader_extra = 'vestrabsd.mode="multiuser"\n'
    print(f"==> avtest ({isa}): building FreeBSD UFS2 root disk")
    disk_img = _build_stock_multiuser_disk(ws, isa, fb, work, extra_manifest, loader_extra=loader_extra)
    if disk_img is None:
        return 1

    mon_sock = work / "hmp.sock"
    print(
        f"==> avtest ({isa}): booting VestraBSD with virtio-input, USB HID, virtio-sound, "
        f"Intel HDA & USB audio"
    )
    launched = _launch_av_qemu(ws, isa, work, disk_img, mon_sock)
    if launched is None:
        return 1
    proc, qlog = launched
    buf = bytearray()
    timeout_s = 120.0 if isa == "amd64" else 240.0
    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(f"error: avtest ({isa}) failed to reach login: prompt", file=sys.stderr)
            (work / "serial.log").write_bytes(bytes(buf))
            print(buf.decode("utf-8", errors="replace")[-3000:], file=sys.stderr)
            return 1

        _read_until(proc, buf, [b"# ", b"root@"], 20.0, start_pos=max(0, len(buf) - 128))
        mark = len(buf)
        _send_line(proc, b"sh /vb/h_av_inspect.sh; printf 'TRACK_H_%s\\n' DONE\n")
        ready = _read_until(
            proc,
            buf,
            [b"TRACK_H_READY_FOR_INPUT", b"FAIL:", b"PANIC:", b"VB_BOOT_FAIL"],
            90.0,
            start_pos=mark,
        )
        if ready != b"TRACK_H_READY_FOR_INPUT":
            print(f"error: avtest ({isa}) did not reach TRACK_H_READY_FOR_INPUT (got {ready!r})", file=sys.stderr)
            (work / "serial.log").write_bytes(bytes(buf))
            print(buf.decode("utf-8", errors="replace")[-4000:], file=sys.stderr)
            return 1

        # Inject real hardware keyboard + pointer events via QEMU HMP!
        time.sleep(0.15)
        for hmp_cmd in (
            "sendkey a\n",
            "sendkey b\n",
            "mouse_move 25 15\n",
            "mouse_button 1\n",
            "mouse_button 0\n",
        ):
            _send_hmp_cmd(mon_sock, hmp_cmd)
            time.sleep(0.10)

        done = _read_until(
            proc,
            buf,
            [b"TRACK_H_DONE", b"PANIC:", b"VB_BOOT_FAIL"],
            90.0,
            start_pos=mark,
        )
        (work / "serial.log").write_bytes(bytes(buf))
        text = buf[mark:].decode("utf-8", errors="replace")
        if (
            done != b"TRACK_H_DONE"
            or "=== TRACK_H_AV_OK ===" not in text
            or "=== TRACK_H_INSPECT_OK ===" not in text
        ):
            print(f"error: avtest ({isa}) h_av_inspect.sh FAILED; see {work / 'serial.log'}", file=sys.stderr)
            print(text[-4000:], file=sys.stderr)
            return 1

        _read_until(proc, buf, [b"# ", b"root@"], 15.0, start_pos=max(0, len(buf) - 64))
        hmark = len(buf)
        _send_line(proc, b"halt -p\n")
        hfound = _read_until(proc, buf, [b"VB_BOOT_OK"], 30.0, start_pos=hmark)
        (work / "serial.log").write_bytes(bytes(buf))
        if hfound != b"VB_BOOT_OK":
            print(f"error: avtest ({isa}) did not observe clean VB_BOOT_OK on halt -p", file=sys.stderr)
            return 1

        print(
            f"  [OK] avtest ({isa}): virtio-input + USB HID + virtio-sound + Intel HDA + "
            f"USB audio, HMP live events via kqueue, OSS vchan/mixer, forced unbind PASS"
        )
        return 0
    finally:
        if mon_sock.exists():
            try:
                mon_sock.unlink()
            except OSError:
                pass
        _stop_vm(proc)
        _ = qlog
