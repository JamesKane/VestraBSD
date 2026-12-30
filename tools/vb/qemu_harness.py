# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""QEMU UEFI boot, FreeBSD loader/oracle cache resolver, and differential harness (`./vb boot`, `oracle`, `compare`)."""

from __future__ import annotations

import difflib
import io
import os
import random
import re
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from build_kernel import build_kernel_isa
from env import ALL_ISAS, WorkspaceEnv, git_head_full

EFI_BOOT_FILENAME: Dict[str, str] = {
    "amd64": "BOOTX64.EFI",
    "arm64": "BOOTAA64.EFI",
    "riscv64": "BOOTRISCV64.EFI",
}

FREEBSD_TARGET_PAIR: Dict[str, Tuple[str, str]] = {
    "amd64": ("amd64", "amd64"),
    "arm64": ("arm64", "aarch64"),
    "riscv64": ("riscv", "riscv64"),
}


@dataclass
class FreeBSDPaths:
    base_dir: Path
    loader_dir: Path
    oracle_dir: Path
    host_tools_dir: Path
    revision: str
    is_shared_cache: bool


def _stamp_matches(path: Path, rev: str) -> bool:
    return path.is_file() and path.read_text(errors="replace").startswith(rev)


def resolve_freebsd_paths(ws: WorkspaceEnv, isa: str) -> Optional[FreeBSDPaths]:
    rev_file = ws.root / ".freebsd-revision"
    if not rev_file.is_file():
        print("error: missing .freebsd-revision", file=sys.stderr)
        return None
    rev = rev_file.read_text().strip()

    if not ws.freebsd_src:
        print("error: freebsd-src not found (set FREEBSD_SRC or run `./vb setup --freebsd <dir>`)", file=sys.stderr)
        return None
    head = git_head_full(ws.freebsd_src)
    if head != rev:
        print(f"error: freebsd-src is at {head}, expected {rev}", file=sys.stderr)
        return None

    machine, arch = FREEBSD_TARGET_PAIR[isa]
    src_real = ws.freebsd_src.resolve()

    def _make(base: Path, shared: bool) -> FreeBSDPaths:
        return FreeBSDPaths(
            base_dir=base,
            loader_dir=base / "loader" / isa,
            oracle_dir=base / "oracle" / isa,
            host_tools_dir=base / "obj" / str(src_real).lstrip("/") / f"{machine}.{arch}" / "tmp" / "legacy" / "bin",
            revision=rev,
            is_shared_cache=shared,
        )

    env_dir = os.environ.get("VB_FREEBSD_DIR") or ws.config.get("VB_FREEBSD_DIR")
    if env_dir:
        return _make(Path(env_dir).expanduser().resolve(), True)

    local_base = ws.root / "build" / "freebsd"
    if _stamp_matches(local_base / "loader" / isa / "made-from", rev):
        return _make(local_base, False)

    # Check read-only sibling caches (ModernBSD or KaneBSD) matching .freebsd-revision
    for sib in ("ModernBSD", "KaneBSD"):
        cand = ws.root.parent / sib / "build" / "freebsd"
        if _stamp_matches(cand / "loader" / isa / "made-from", rev):
            return _make(cand.resolve(), True)

    return _make(local_base, False)


def prepare_edk2_flash(ws: WorkspaceEnv, isa: str, work_dir: Path) -> Optional[Tuple[Path, Path]]:
    if ws.host.is_macos:
        prefixes = [Path("/opt/homebrew/share/qemu"), Path("/usr/local/share/qemu")]
        pairs: Dict[str, Tuple[str, str]] = {
            "amd64": ("edk2-x86_64-code.fd", "edk2-i386-vars.fd"),
            "arm64": ("edk2-aarch64-code.fd", "edk2-arm-vars.fd"),
            "riscv64": ("edk2-riscv-code.fd", "edk2-riscv-vars.fd"),
        }
        c_name, v_name = pairs[isa]
        src_code = next((p / c_name for p in prefixes if (p / c_name).is_file()), None)
        src_vars = next((p / v_name for p in prefixes if (p / v_name).is_file()), None)
    else:
        linux_pairs: Dict[str, Tuple[Path, Path]] = {
            "amd64": (Path("/usr/share/edk2/ovmf/OVMF_CODE.fd"), Path("/usr/share/edk2/ovmf/OVMF_VARS.fd")),
            "arm64": (
                Path("/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw"),
                Path("/usr/share/edk2/aarch64/vars-template-pflash.raw"),
            ),
            "riscv64": (
                Path("/usr/share/edk2/riscv/RISCV_VIRT_CODE.fd"),
                Path("/usr/share/edk2/riscv/RISCV_VIRT_VARS.fd"),
            ),
        }
        src_code, src_vars = linux_pairs[isa]
        if not src_code.is_file() or not src_vars.is_file():
            src_code = None
            src_vars = None

    if not src_code or not src_vars:
        print(f"error: missing EDK2 firmware for {isa}", file=sys.stderr)
        return None

    code_dst = work_dir / "code.fd"
    vars_dst = work_dir / "vars.fd"
    shutil.copyfile(src_code, code_dst)
    shutil.copyfile(src_vars, vars_dst)
    if isa == "riscv64":
        os.truncate(code_dst, 32 * 1024 * 1024)
        os.truncate(vars_dst, 32 * 1024 * 1024)
    return code_dst, vars_dst


def run_qemu_until(
    ws: WorkspaceEnv,
    isa: str,
    work_dir: Path,
    drive_opt: str,
    sentinel: str,
    timeout_sec: int,
    extra_args: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    qtool = ws.qemu[isa]
    if not qtool.found:
        print(f"error: {qtool.name} not found", file=sys.stderr)
        return False, ""

    flash = prepare_edk2_flash(ws, isa, work_dir)
    if flash is None:
        return False, ""
    code_fd, vars_fd = flash

    serial_path = work_dir / "serial.log"
    qlog_path = work_dir / "qemu.log"
    serial_path.write_text("")
    qlog_path.write_text("")

    if isa == "amd64":
        mach_args = ["-machine", "q35", "-cpu", "max"]
        if not ws.host.is_macos and Path("/dev/kvm").exists():
            mach_args = ["-machine", "q35", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
        elif ws.host.is_macos:
            mach_args = ["-machine", "q35", "-accel", "tcg", "-cpu", "max"]
    elif isa == "arm64":
        mach_args = ["-machine", "virt,gic-version=3", "-cpu", "neoverse-n1"]
    else:
        mach_args = ["-machine", "virt,acpi=off", "-cpu", "max", "-boot", "menu=on,splash-time=0"]

    argv = [
        str(qtool.path),
        *mach_args,
        "-smp", "4",
        "-m", "2G",
        "-display", "none",
        "-monitor", "none",
        "-no-reboot",
        "-net", "none",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code_fd}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-drive", f"if=none,id=disk,format=raw,{drive_opt}",
        "-device", "virtio-blk-pci,drive=disk,bootindex=0",
        "-device", "virtio-rng-pci",
        "-serial", f"file:{serial_path}",
    ]
    if extra_args:
        argv.extend(extra_args)

    with qlog_path.open("wb") as qerr:
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=qerr)

    deadline = time.monotonic() + timeout_sec
    found = False
    content = ""
    fail_markers = ("VB_BOOT_FAIL", "PANIC:", "panic:", "db>", "No bootable option", "Fatal error '")
    if sentinel == "VB_BOOT_OK":
        fail_markers = fail_markers + ("Enter full pathname of shell",)

    try:
        while time.monotonic() < deadline:
            exited = proc.poll() is not None
            if serial_path.is_file():
                content = serial_path.read_bytes().decode("utf-8", errors="replace")
                if sentinel in content:
                    found = True
                    break
                if any(m in content for m in fail_markers):
                    break
            if exited:
                break
            time.sleep(0.1)
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait()

    if not found:
        print(f"error: {isa} QEMU did not reach '{sentinel}' within {timeout_sec}s (logs in {work_dir})", file=sys.stderr)
        if qlog_path.is_file():
            qtxt = qlog_path.read_text(errors="replace").strip()
            if qtxt:
                print(f"  qemu stderr: {qtxt}", file=sys.stderr)
    return found, content


def boot_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1

    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    loader_efi = fb.loader_dir / "loader.efi"
    if not loader_efi.is_file():
        print(f"error: missing {loader_efi} (build loader.efi or point VB_FREEBSD_DIR to FreeBSD cache)", file=sys.stderr)
        return 1

    work = ws.root / "build" / isa / "qemu" / "boot"
    if work.exists():
        shutil.rmtree(work)
    esp = work / "esp"
    (esp / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)
    (esp / "boot" / "kernel").mkdir(parents=True, exist_ok=True)

    shutil.copy2(loader_efi, esp / "EFI" / "BOOT" / EFI_BOOT_FILENAME[isa])
    shutil.copytree(fb.loader_dir / "boot", esp / "boot", dirs_exist_ok=True)
    shutil.copy2(kernel_path, esp / "boot" / "kernel" / "kernel")
    (esp / "boot" / "loader.conf").write_text(
        'autoboot_delay="-1"\n'
        'beastie_disable="YES"\n'
        'loader_color="NO"\n'
        'boot_serial="YES"\n'
    )

    print(f"==> booting VestraBSD on {isa} via FreeBSD loader.efi{' (cached)' if fb.is_shared_cache else ''}")
    timeout = 60 if isa == "amd64" else 120
    ok, serial = run_qemu_until(ws, isa, work, f"read-only=on,file=fat:{esp}", "VB_BOOT_OK", timeout)
    pos = serial.find("VestraBSD M")
    if pos < 0:
        pos = serial.find("VestraBSD M2")
    if pos < 0:
        pos = serial.find("VestraBSD M1")
    if pos < 0:
        pos = serial.find("VestraBSD M0")
    print((serial[pos:] if pos >= 0 else serial).strip())

    if not ok:
        return 1
    if "VB_FOUNDATION_OK" not in serial:
        print(f"error: {isa} reached VB_BOOT_OK without VB_FOUNDATION_OK", file=sys.stderr)
        return 1
    if "VB_M1_OK" not in serial:
        print(f"error: {isa} reached VB_BOOT_OK without VB_M1_OK", file=sys.stderr)
        return 1
    return 0


def _write_dedup_manifest(metalog_src: Path, extra_lines: str, manifest_dst: Path) -> None:
    entries: Dict[str, str] = {}
    for raw in (metalog_src.read_text(errors="replace") + "\n" + extra_lines).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or " " not in line:
            continue
        key = line.split(" ", 1)[0]
        entries[key] = line
    out_lines = ["#mtree 2.0"] + [entries[k] for k in sorted(entries)]
    manifest_dst.write_text("\n".join(out_lines) + "\n")


def _extract_transcript(serial: str) -> Optional[Tuple[str, int]]:
    b_marker = "===VB_BEGIN==="
    e_marker = "===VB_END "
    b = serial.find(b_marker)
    if b < 0:
        return None
    b += len(b_marker)
    while b < len(serial) and serial[b] == "\r":
        b += 1
    if b < len(serial) and serial[b] == "\n":
        b += 1
    e = serial.find(e_marker, b)
    if e < 0:
        return None
    rest = serial[e + len(e_marker) :]
    end_idx = rest.find("===")
    status = int(rest[:end_idx].strip()) if end_idx >= 0 else -1
    body = serial[b:e].replace("\r", "")
    return body, status


def run_oracle_one(
    ws: WorkspaceEnv,
    isa: str,
    script_path: Path,
    extra_disk: Optional[Path] = None,
    work_subdir: str = "oracle",
) -> Optional[Tuple[str, int]]:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return None
    metalog = fb.oracle_dir / "METALOG"
    makefs = fb.host_tools_dir / "makefs"
    mkimg = fb.host_tools_dir / "mkimg"
    if not metalog.is_file() or not makefs.is_file() or not mkimg.is_file():
        print(f"error: oracle image or host tools missing in {fb.base_dir}", file=sys.stderr)
        return None

    work = (ws.root / "build" / isa / "qemu" / work_subdir).resolve()
    if work.exists():
        shutil.rmtree(work)
    (work / "esp" / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)

    shutil.copy2(fb.oracle_dir / "root" / "boot" / "loader.efi", work / "esp" / "EFI" / "BOOT" / EFI_BOOT_FILENAME[isa])

    runner_path = work / "run.sh"
    runner_path.write_text(
        "#!/rescue/sh\n"
        "export PATH=/rescue:/sbin:/bin:/usr/sbin:/usr/bin\n"
        "mount -u -w / 2>/dev/null || true\n"
        "sysctl -q kern.consmute=1 2>/dev/null || true\n"
        "printf '===VB_BEGIN===\\n'\n"
        "/rescue/sh /vb/script 2>&1\n"
        "rc=$?\n"
        "printf '===VB_END %d===\\n' \"$rc\"\n"
        "sysctl -q kern.consmute=0 2>/dev/null || true\n"
        "exit 0\n"
    )
    os.chmod(runner_path, 0o755)

    lconf_path = work / "loader.conf"
    lconf_path.write_text(
        'autoboot_delay="-1"\n'
        'beastie_disable="YES"\n'
        'loader_color="NO"\n'
        'boot_serial="YES"\n'
        'vfs.root.mountfrom="ufs:/dev/gpt/root"\n'
        'init_script="/vb/run"\n'
        'init_shell="/rescue/sh"\n'
    )

    extra = (
        "./vb type=dir uname=root gname=wheel mode=0755\n"
        f"./vb/run type=file uname=root gname=wheel mode=0755 contents={runner_path}\n"
        f"./vb/script type=file uname=root gname=wheel mode=0644 contents={script_path.resolve()}\n"
        f"./boot/loader.conf type=file uname=root gname=wheel mode=0644 contents={lconf_path}\n"
    )
    manifest = work / "manifest"
    _write_dedup_manifest(metalog, extra, manifest)

    img_log = work / "image.log"
    esp_img = work / "esp.img"
    root_img = work / "root.img"
    disk_img = work / "disk.img"
    with img_log.open("wb") as logf:
        for cmd in (
            [str(makefs), "-t", "msdos", "-o", "fat_type=16,sectors_per_cluster=1", "-s", "32m", str(esp_img), str(work / "esp")],
            [str(makefs), "-t", "ffs", "-B", "little", "-Z", "-o", "version=2,label=root", "-b", "10%", "-N", str(fb.oracle_dir / "root" / "etc"), str(root_img), str(manifest)],
            [str(mkimg), "-s", "gpt", "-f", "raw", "-p", f"efi/esp:={esp_img}", "-p", f"freebsd-ufs/root:={root_img}", "-o", str(disk_img)],
        ):
            rc = subprocess.run(cmd, cwd=str(fb.oracle_dir / "root"), stdout=logf, stderr=subprocess.STDOUT).returncode
            if rc != 0:
                print(f"error: failed constructing oracle disk image (see {img_log})", file=sys.stderr)
                return None
    esp_img.unlink(missing_ok=True)
    root_img.unlink(missing_ok=True)

    extra_args: Optional[List[str]] = None
    if extra_disk is not None:
        extra_args = [
            "-drive", f"if=none,id=testdisk,format=raw,file={extra_disk.resolve()}",
            "-device", "virtio-blk-pci,drive=testdisk",
        ]

    print(f"==> running stock FreeBSD oracle ({isa}) on {script_path}{' (cached)' if fb.is_shared_cache else ''}")
    timeout = 120 if isa == "amd64" else 240
    ok, serial = run_qemu_until(ws, isa, work, f"snapshot=on,file={disk_img}", "===VB_END ", timeout, extra_args=extra_args)
    if not ok:
        return None
    parsed = _extract_transcript(serial)
    if parsed is None:
        print(f"error: failed to parse oracle transcript on {isa}", file=sys.stderr)
        return None
    return parsed


RESCUE_LINKS: Tuple[str, ...] = (
    "init", "sh", "sed", "ls", "cat", "id", "sleep", "kill", "echo", "test", "[",
    "cp", "rm", "mv", "mkdir", "rmdir", "ln", "chmod", "stty", "dd", "head", "tail",
    "ps", "sync", "halt", "reboot", "pwd", "expr", "realpath", "chown", "df",
    "hostname", "date", "kenv", "sysctl", "tee", "chgrp",
)

DYNAMIC_USER_FILES: Tuple[Tuple[str, int], ...] = (
    ("libexec/ld-elf.so.1", 0o755),
    ("lib/libc.so.7", 0o644),
    ("lib/libsys.so.7", 0o644),
    ("usr/lib/libregex.so.1", 0o644),
    ("usr/bin/uname", 0o755),
    ("usr/bin/grep", 0o755),
)


def _pack_m2_rootfs_tar(fb: FreeBSDPaths, tar_path: Path, script_path: Optional[Path]) -> bool:
    root = fb.oracle_dir / "root"
    rescue_bin = root / "rescue" / "rescue"
    shells_file = root / "etc" / "shells"
    if not rescue_bin.is_file() or not shells_file.is_file():
        print(f"error: missing FreeBSD /rescue/rescue or /etc/shells in {root}", file=sys.stderr)
        return False

    with tarfile.open(tar_path, "w", format=tarfile.USTAR_FORMAT) as tf:
        def _add_dir(name: str, mode: int = 0o755) -> None:
            ti = tarfile.TarInfo(name=name)
            ti.type = tarfile.DIRTYPE
            ti.mode = mode
            tf.addfile(ti)

        def _add_bytes(name: str, data: bytes, mode: int) -> None:
            ti = tarfile.TarInfo(name=name)
            ti.type = tarfile.REGTYPE
            ti.mode = mode
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))

        def _add_file(arcname: str, src: Path, mode: int) -> None:
            data = src.read_bytes()
            _add_bytes(arcname, data, mode)

        for d in ("rescue", "bin", "sbin", "etc", "dev", "tmp", "mnt", "vb", "libexec", "lib", "usr", "usr/lib", "usr/bin"):
            _add_dir(d, 0o1777 if d == "tmp" else 0o755)

        _add_file("rescue/rescue", rescue_bin, 0o755)
        for name in RESCUE_LINKS:
            ti = tarfile.TarInfo(name=f"rescue/{name}")
            ti.type = tarfile.LNKTYPE
            ti.linkname = "rescue/rescue"
            ti.mode = 0o755
            tf.addfile(ti)

        for rel, mode in DYNAMIC_USER_FILES:
            src = root / rel
            if not src.is_file():
                print(f"error: missing FreeBSD file {src}", file=sys.stderr)
                return False
            _add_file(rel, src, mode)

        ti_sh = tarfile.TarInfo(name="bin/sh")
        ti_sh.type = tarfile.SYMTYPE
        ti_sh.linkname = "/rescue/sh"
        ti_sh.mode = 0o777
        tf.addfile(ti_sh)

        _add_file("etc/shells", shells_file, 0o644)

        if script_path is not None:
            _add_bytes("vb/script", script_path.read_bytes(), 0o644)
            rc_body = (
                "#!/rescue/sh\n"
                "export PATH=/rescue:/sbin:/bin:/usr/sbin:/usr/bin\n"
                "printf '===VB_BEGIN===\\n'\n"
                "/rescue/sh /vb/script 2>&1\n"
                "rc=$?\n"
                "printf '===VB_END %d===\\n' \"$rc\"\n"
                "exit 0\n"
            ).encode()
            _add_bytes("etc/rc", rc_body, 0o755)

    return True


def _build_m2_esp_image(
    ws: WorkspaceEnv,
    isa: str,
    fb: FreeBSDPaths,
    kernel_path: Path,
    work: Path,
    script_path: Optional[Path],
    interactive: bool,
) -> Optional[Path]:
    esp = work / "esp"
    (esp / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)
    (esp / "boot" / "kernel").mkdir(parents=True, exist_ok=True)

    shutil.copy2(fb.loader_dir / "loader.efi", esp / "EFI" / "BOOT" / EFI_BOOT_FILENAME[isa])
    shutil.copytree(fb.loader_dir / "boot", esp / "boot", dirs_exist_ok=True)
    shutil.copy2(kernel_path, esp / "boot" / "kernel" / "kernel")

    rootfs_tar = esp / "boot" / "rootfs.tar"
    if not _pack_m2_rootfs_tar(fb, rootfs_tar, script_path):
        return None

    extra = 'vestrabsd.interactive="1"\n' if interactive else ""
    (esp / "boot" / "loader.conf").write_text(
        'autoboot_delay="-1"\n'
        'beastie_disable="YES"\n'
        'loader_color="NO"\n'
        'boot_serial="YES"\n'
        'mfsroot_load="YES"\n'
        'mfsroot_type="mfs_root"\n'
        'mfsroot_name="/boot/rootfs.tar"\n'
        + extra
    )

    makefs = fb.host_tools_dir / "makefs"
    disk_img = work / "esp.img"
    if makefs.is_file():
        img_log = work / "esp.log"
        with img_log.open("wb") as logf:
            rc = subprocess.run(
                [str(makefs), "-t", "msdos", "-o", "fat_type=32,sectors_per_cluster=1", "-s", "64m", str(disk_img), str(esp)],
                stdout=logf,
                stderr=subprocess.STDOUT,
            ).returncode
        if rc != 0:
            print(f"error: makefs failed building M2 ESP image (see {img_log})", file=sys.stderr)
            return None
        return disk_img

    return esp


def run_vestrabsd_script(ws: WorkspaceEnv, isa: str, script_path: Path) -> Optional[Tuple[str, int]]:
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return None
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return None

    work = (ws.root / "build" / isa / "qemu" / "vestrabsd").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    disk_or_esp = _build_m2_esp_image(ws, isa, fb, kernel_path, work, script_path=script_path, interactive=False)
    if disk_or_esp is None:
        return None
    drive_opt = f"read-only=on,file={disk_or_esp}" if disk_or_esp.is_file() else f"read-only=on,file=fat:{disk_or_esp}"

    print(f"==> running VestraBSD ({isa}) on {script_path}{' (cached)' if fb.is_shared_cache else ''}")
    timeout = 90 if isa == "amd64" else 180
    ok, serial = run_qemu_until(ws, isa, work, drive_opt, "===VB_END ", timeout)
    if not ok:
        pos = serial.find("VestraBSD M")
        print((serial[pos:] if pos >= 0 else serial)[-4000:], file=sys.stderr)
        return None
    parsed = _extract_transcript(serial)
    if parsed is None:
        print(f"error: failed to parse VestraBSD transcript on {isa}", file=sys.stderr)
        return None
    return parsed


def compare_one_isa(ws: WorkspaceEnv, isa: str, script_path: Path) -> int:
    vb_res = run_vestrabsd_script(ws, isa, script_path)
    if vb_res is None:
        return 1
    ora_res = run_oracle_one(ws, isa, script_path)
    if ora_res is None:
        return 1

    vb_body, vb_status = vb_res
    ora_body, ora_status = ora_res

    if vb_status != ora_status or vb_body != ora_body:
        print(f"FAIL: compare mismatch on {isa} for {script_path}", file=sys.stderr)
        print(f"  status: VestraBSD={vb_status} vs FreeBSD oracle={ora_status}", file=sys.stderr)
        diff = difflib.unified_diff(
            ora_body.splitlines(keepends=True),
            vb_body.splitlines(keepends=True),
            fromfile=f"oracle-{isa}",
            tofile=f"vestrabsd-{isa}",
        )
        sys.stderr.writelines(diff)
        return 1

    print(f"  [OK] compare ({isa}) {script_path.name}: EXACT MATCH (exit {vb_status}, {len(vb_body.splitlines())} lines)")
    return 0


def interactive_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    qtool = ws.qemu[isa]
    if not qtool.found:
        print(f"error: {qtool.name} not found", file=sys.stderr)
        return 1

    work = (ws.root / "build" / isa / "qemu" / "interactive").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    disk_or_esp = _build_m2_esp_image(ws, isa, fb, kernel_path, work, script_path=None, interactive=True)
    if disk_or_esp is None:
        return 1
    drive_opt = f"read-only=on,file={disk_or_esp}" if disk_or_esp.is_file() else f"read-only=on,file=fat:{disk_or_esp}"

    flash = prepare_edk2_flash(ws, isa, work)
    if flash is None:
        return 1
    code_fd, vars_fd = flash

    if isa == "amd64":
        mach_args = ["-machine", "q35", "-cpu", "max"]
        if not ws.host.is_macos and Path("/dev/kvm").exists():
            mach_args = ["-machine", "q35", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
        elif ws.host.is_macos:
            mach_args = ["-machine", "q35", "-accel", "tcg", "-cpu", "max"]
    elif isa == "arm64":
        mach_args = ["-machine", "virt,gic-version=3", "-cpu", "neoverse-n1"]
    else:
        mach_args = ["-machine", "virt,acpi=off", "-cpu", "max", "-boot", "menu=on,splash-time=0"]

    argv = [
        str(qtool.path),
        *mach_args,
        "-smp", "4",
        "-m", "2G",
        "-display", "none",
        "-monitor", "none",
        "-no-reboot",
        "-net", "none",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code_fd}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-drive", f"if=none,id=disk,format=raw,{drive_opt}",
        "-device", "virtio-blk-pci,drive=disk,bootindex=0",
        "-device", "virtio-rng-pci",
        "-serial", "stdio",
    ]

    print(f"==> running interactive typed session on VestraBSD ({isa})")
    qlog = work / "qemu.log"
    with qlog.open("wb") as qerr:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=qerr, bufsize=0)

    assert proc.stdin is not None and proc.stdout is not None
    log_buf = bytearray()

    def _wait_for(needle: str, start_pos: int, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        nbytes = needle.encode()
        while time.monotonic() < deadline:
            if nbytes in log_buf[start_pos:]:
                return True
            if proc.poll() is not None:
                break
            r, _, _ = select.select([proc.stdout], [], [], 0.05)
            if r:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                log_buf.extend(chunk)
        return nbytes in log_buf[start_pos:]

    ok = False
    try:
        boot_to = 60.0 if isa == "amd64" else 120.0
        if not _wait_for("Enter full pathname of shell", 0, boot_to):
            print(f"interactive ({isa}): did not see init single-user prompt", file=sys.stderr)
        else:
            mark = len(log_buf)
            proc.stdin.write(b"\n")
            proc.stdin.flush()
            if not _wait_for("# ", mark, 30.0):
                print(f"interactive ({isa}): did not see # shell prompt", file=sys.stderr)
            else:
                time.sleep(0.08)
                mark = len(log_buf)
                proc.stdin.write(b'echo "OK:$(uname -s):$((21 * 2))"\n')
                proc.stdin.flush()
                if not (_wait_for("OK:FreeBSD:42", mark, 20.0) and _wait_for("# ", mark, 20.0)):
                    print(f"interactive ({isa}): command 1 failed", file=sys.stderr)
                else:
                    time.sleep(0.08)
                    mark = len(log_buf)
                    proc.stdin.write(b"echo heX\x7fllo\n")
                    proc.stdin.flush()
                    if not (_wait_for("\nhello", mark, 20.0) and _wait_for("# ", mark, 20.0)):
                        print(f"interactive ({isa}): backspace editing failed", file=sys.stderr)
                    else:
                        time.sleep(0.08)
                        mark = len(log_buf)
                        proc.stdin.write(b"sleep 30\n")
                        proc.stdin.flush()
                        time.sleep(0.6)
                        proc.stdin.write(b"\x03")
                        proc.stdin.flush()
                        if not _wait_for("^C", mark, 20.0):
                            print(f"interactive ({isa}): Ctrl-C SIGINT did not interrupt sleep", file=sys.stderr)
                        else:
                            sig_pos = log_buf.find(b"^C", mark)
                            after_sig = (sig_pos + 2) if sig_pos >= 0 else len(log_buf)
                            if not _wait_for("# ", after_sig, 20.0):
                                print(f"interactive ({isa}): shell did not return to # prompt after SIGINT", file=sys.stderr)
                            else:
                                time.sleep(0.08)
                                mark = len(log_buf)
                                proc.stdin.write(b"echo AFTER_SIGINT_OK\n")
                                proc.stdin.flush()
                                if _wait_for("AFTER_SIGINT_OK", mark, 20.0):
                                    ok = True
                                    print(f"  [OK] interactive ({isa}): PASSED (init -s, /rescue/sh prompt, echo, backspace, Ctrl-C SIGINT)")
                                else:
                                    print(f"interactive ({isa}): post-SIGINT command failed", file=sys.stderr)
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait()

    slog = work / "session.log"
    slog.write_bytes(bytes(log_buf))
    if not ok:
        print(f"--- interactive {isa} session log ---\n{log_buf.decode(errors='replace')[-4000:]}", file=sys.stderr)
    return 0 if ok else 1


def _build_m3_gpt_disk_image(
    ws: WorkspaceEnv,
    isa: str,
    fb: FreeBSDPaths,
    kernel_path: Path,
    work: Path,
    rc_script: str,
    loader_extra: str = "",
) -> Optional[Path]:
    makefs = fb.host_tools_dir / "makefs"
    mkimg = fb.host_tools_dir / "mkimg"
    root_src = fb.oracle_dir / "root"
    rescue_bin = root_src / "rescue" / "rescue"
    shells_file = root_src / "etc" / "shells"
    if not makefs.is_file() or not mkimg.is_file():
        print(f"error: host makefs/mkimg missing in {fb.host_tools_dir}", file=sys.stderr)
        return None
    if not rescue_bin.is_file() or not shells_file.is_file():
        print(f"error: missing FreeBSD /rescue/rescue or /etc/shells in {root_src}", file=sys.stderr)
        return None

    loader_conf = (
        'autoboot_delay="-1"\n'
        'beastie_disable="YES"\n'
        'loader_color="NO"\n'
        'boot_serial="YES"\n'
        + loader_extra
    )

    # 1. Stage EFI System Partition (FAT16)
    esp = work / "esp"
    (esp / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)
    (esp / "boot" / "kernel").mkdir(parents=True, exist_ok=True)
    shutil.copy2(fb.loader_dir / "loader.efi", esp / "EFI" / "BOOT" / EFI_BOOT_FILENAME[isa])
    shutil.copytree(fb.loader_dir / "boot", esp / "boot", dirs_exist_ok=True)
    shutil.copy2(kernel_path, esp / "boot" / "kernel" / "kernel")
    (esp / "boot" / "loader.conf").write_text(loader_conf)
    (esp / "HELLO.TXT").write_text("HELLO_FROM_ESP_FAT\n")

    # 2. Stage UFS2 root filesystem
    ufs = work / "ufs_root"
    for d in (
        "boot/kernel", "boot/efi", "rescue", "bin", "sbin", "etc", "dev", "tmp",
        "mnt", "var", "libexec", "lib", "usr/lib", "usr/bin",
    ):
        (ufs / d).mkdir(parents=True, exist_ok=True)
    os.chmod(ufs / "tmp", 0o1777)

    shutil.copytree(fb.loader_dir / "boot", ufs / "boot", dirs_exist_ok=True)
    shutil.copy2(kernel_path, ufs / "boot" / "kernel" / "kernel")
    (ufs / "boot" / "loader.conf").write_text(loader_conf)

    rescue_dst = ufs / "rescue" / "rescue"
    shutil.copy2(rescue_bin, rescue_dst)
    os.chmod(rescue_dst, 0o755)
    for name in RESCUE_LINKS:
        os.link(rescue_dst, ufs / "rescue" / name)
    for rel, mode in DYNAMIC_USER_FILES:
        src = root_src / rel
        if not src.is_file():
            print(f"error: missing FreeBSD file {src}", file=sys.stderr)
            return None
        dst = ufs / rel
        shutil.copy2(src, dst)
        os.chmod(dst, mode)

    os.symlink("/rescue/sh", ufs / "bin" / "sh")
    shutil.copy2(shells_file, ufs / "etc" / "shells")
    rc_path = ufs / "etc" / "rc"
    rc_path.write_text(rc_script)
    os.chmod(rc_path, 0o755)

    esp_img = work / "esp.img"
    root_img = work / "root.img"
    disk_img = work / "disk.img"
    img_log = work / "image.log"
    with img_log.open("wb") as logf:
        for cmd in (
            [str(makefs), "-t", "msdos", "-o", "fat_type=16,sectors_per_cluster=1", "-s", "32m", str(esp_img), str(esp)],
            [str(makefs), "-t", "ffs", "-B", "little", "-Z", "-o", "version=2,label=rootfs", "-s", "64m", "-f", "2048", str(root_img), str(ufs)],
            [str(mkimg), "-s", "gpt", "-f", "raw", "-p", f"efi/esp:={esp_img}", "-p", f"freebsd-ufs/rootfs:={root_img}", "-o", str(disk_img)],
        ):
            rc = subprocess.run(cmd, stdout=logf, stderr=subprocess.STDOUT).returncode
            if rc != 0:
                print(f"error: failed building M3 GPT image (see {img_log})", file=sys.stderr)
                return None

    esp_img.unlink(missing_ok=True)
    root_img.unlink(missing_ok=True)
    return disk_img


def _qemu_argv(ws: WorkspaceEnv, isa: str, code_fd: Path, vars_fd: Path, drive_opt: str, serial_path: Path) -> List[str]:
    qtool = ws.qemu[isa]
    if isa == "amd64":
        mach_args = ["-machine", "q35", "-cpu", "max"]
        if not ws.host.is_macos and Path("/dev/kvm").exists():
            mach_args = ["-machine", "q35", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
        elif ws.host.is_macos:
            mach_args = ["-machine", "q35", "-accel", "tcg", "-cpu", "max"]
    elif isa == "arm64":
        mach_args = ["-machine", "virt,gic-version=3", "-cpu", "neoverse-n1"]
    else:
        mach_args = ["-machine", "virt,acpi=off", "-cpu", "max", "-boot", "menu=on,splash-time=0"]

    return [
        str(qtool.path),
        *mach_args,
        "-smp", "4",
        "-m", "2G",
        "-display", "none",
        "-monitor", "none",
        "-no-reboot",
        "-net", "none",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code_fd}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-drive", f"if=none,id=disk,format=raw,{drive_opt}",
        "-device", "virtio-blk-pci,drive=disk,bootindex=0",
        "-device", "virtio-rng-pci",
        "-serial", f"file:{serial_path}",
    ]


def _disktest_stage1_unbind(ws: WorkspaceEnv, isa: str, fb: FreeBSDPaths, kernel_path: Path) -> int:
    work = (ws.root / "build" / isa / "qemu" / "disktest_unbind").resolve()
    if work.exists():
        shutil.rmtree(work)
    esp = work / "esp"
    (esp / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)
    (esp / "boot" / "kernel").mkdir(parents=True, exist_ok=True)

    shutil.copy2(fb.loader_dir / "loader.efi", esp / "EFI" / "BOOT" / EFI_BOOT_FILENAME[isa])
    shutil.copytree(fb.loader_dir / "boot", esp / "boot", dirs_exist_ok=True)
    shutil.copy2(kernel_path, esp / "boot" / "kernel" / "kernel")
    (esp / "boot" / "loader.conf").write_text(
        'autoboot_delay="-1"\n'
        'beastie_disable="YES"\n'
        'loader_color="NO"\n'
        'boot_serial="YES"\n'
        'vestrabsd.mode="m3_unbind"\n'
    )

    makefs = fb.host_tools_dir / "makefs"
    esp_img = work / "esp.img"
    if makefs.is_file():
        rc = subprocess.run(
            [str(makefs), "-t", "msdos", "-o", "fat_type=16,sectors_per_cluster=1", "-s", "32m", str(esp_img), str(esp)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        drive_opt = f"read-only=on,file={esp_img}" if rc == 0 else f"read-only=on,file=fat:{esp}"
    else:
        drive_opt = f"read-only=on,file=fat:{esp}"

    print(f"==> [M3 Stage 1/{isa}] forced vtbd0 unbind under 4-CPU load + virtio-rng + md0 + confxml + shrinker")
    timeout = 60 if isa == "amd64" else 120
    ok, serial = run_qemu_until(ws, isa, work, drive_opt, "VB_BOOT_OK", timeout)
    pos = serial.find("VestraBSD M")
    print((serial[pos:] if pos >= 0 else serial).strip())
    if not ok or "VB_M3_UNBIND_OK" not in serial:
        print(f"FAIL: Stage 1 ({isa}) did not print VB_M3_UNBIND_OK", file=sys.stderr)
        return 1
    print(f"  [OK] Stage 1 ({isa}): VB_M3_UNBIND_OK")
    return 0


def _disktest_stage2_roundtrip(ws: WorkspaceEnv, isa: str, fb: FreeBSDPaths, kernel_path: Path) -> int:
    work = (ws.root / "build" / isa / "qemu" / "disktest_roundtrip").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    rc_script = (
        "#!/rescue/sh\n"
        "set -e\n"
        "export PATH=/rescue:/sbin:/bin:/usr/sbin:/usr/bin\n"
        "if [ -f /stock_note.txt ]; then\n"
        "  echo '===VB_M3_READBACK_START==='\n"
        "  cat /stock_note.txt\n"
        "  cat /stock_dir/from_stock.txt\n"
        "  cat /boot/efi/STOCKESP.TXT\n"
        "  echo '===VB_M3_READBACK_OK==='\n"
        "  sync\n"
        "  /rescue/halt -q\n"
        "  exit 0\n"
        "fi\n"
        "echo '===VB_M3_WRITE_START==='\n"
        "test -e /dev/vtbd0\n"
        "test -e /dev/vtbd0p1\n"
        "test -e /dev/vtbd0p2\n"
        "test -e /dev/gpt/rootfs\n"
        "sysctl -n kern.geom.confxml | /usr/bin/grep -q 'vtbd0'\n"
        "sysctl -n kern.geom.confxml | /usr/bin/grep -q 'rootfs'\n"
        "dd if=/dev/random of=/tmp/rnd.bin bs=32 count=1\n"
        "esp_hi=$(cat /boot/efi/HELLO.TXT)\n"
        "test \"$esp_hi\" = \"HELLO_FROM_ESP_FAT\"\n"
        "printf 'WRITTEN_BY_VESTRABSD_ESP\\n' > /boot/efi/M3TEST.TXT\n"
        "mkdir -p /m3/sub/deep\n"
        "mkdir -p /m3/sub/empty\n"
        "printf 'small-frag-payload\\n' > /m3/small.txt\n"
        "ln /m3/small.txt /m3/link.txt\n"
        "ln -s /m3/small.txt /m3/sym.txt\n"
        "printf 'to-be-renamed\\n' > /m3/ren_src.txt\n"
        "mv /m3/ren_src.txt /m3/ren_dst.txt\n"
        "printf 'ephemeral\\n' > /m3/tmp_del.txt\n"
        "rm /m3/tmp_del.txt\n"
        "rmdir /m3/sub/empty\n"
        "printf 'longer-content-before-trunc\\n' > /m3/trunc.txt\n"
        "printf 'short\\n' > /m3/trunc.txt\n"
        "dd if=/rescue/rescue of=/m3/direct.bin bs=4096 count=10 2>/dev/null\n"
        "dd if=/rescue/rescue of=/m3/indirect.bin bs=4096 count=108 2>/dev/null\n"
        "echo '===VB_M3_WRITE_OK==='\n"
        "sync\n"
        "/rescue/halt -q\n"
    )

    disk_img = _build_m3_gpt_disk_image(ws, isa, fb, kernel_path, work, rc_script=rc_script)
    if disk_img is None:
        return 1

    print(f"==> [M3 Stage 2a/{isa}] VestraBSD root-on-UFS2 + ESP msdosfs mutations & clean unmount")
    timeout = 90 if isa == "amd64" else 180
    ok, serial = run_qemu_until(ws, isa, work, f"file={disk_img}", "VB_BOOT_OK", timeout)
    if not ok or "===VB_M3_WRITE_OK===" not in serial:
        pos = serial.find("VestraBSD M")
        print((serial[pos:] if pos >= 0 else serial)[-4000:], file=sys.stderr)
        print(f"FAIL: Stage 2a ({isa}) VestraBSD root-on-UFS2 write phase failed", file=sys.stderr)
        return 1
    print(f"  [OK] Stage 2a ({isa}): VestraBSD UFS2+ESP mutations & clean unmount succeeded")

    # Stage 2b: Stock FreeBSD 16.0-CURRENT oracle runs fsck_ffs -f -n, verifies files, writes back
    oracle_script = work / "oracle_verify.sh"
    oracle_script.write_text(
        "#!/rescue/sh\n"
        "set -e\n"
        "echo '--- fsck_ffs -p /dev/vtbd1p2 ---'\n"
        "fsck_ffs -p /dev/vtbd1p2\n"
        "echo '--- fsck_ffs -f -n /dev/vtbd1p2 ---'\n"
        "fsck_ffs -f -n /dev/vtbd1p2\n"
        "mkdir -p /mnt/u /mnt/e\n"
        "mount /dev/vtbd1p2 /mnt/u\n"
        "test \"$(cat /mnt/u/m3/small.txt)\" = \"small-frag-payload\"\n"
        "test \"$(cat /mnt/u/m3/link.txt)\" = \"small-frag-payload\"\n"
        "test \"$(readlink /mnt/u/m3/sym.txt)\" = \"/m3/small.txt\"\n"
        "test \"$(cat /mnt/u/m3/ren_dst.txt)\" = \"to-be-renamed\"\n"
        "test ! -e /mnt/u/m3/ren_src.txt\n"
        "test ! -e /mnt/u/m3/tmp_del.txt\n"
        "test ! -e /mnt/u/m3/sub/empty\n"
        "test -d /mnt/u/m3/sub/deep\n"
        "test \"$(cat /mnt/u/m3/trunc.txt)\" = \"short\"\n"
        "dd if=/mnt/u/rescue/rescue bs=4096 count=10 2>/dev/null | cmp - /mnt/u/m3/direct.bin\n"
        "dd if=/mnt/u/rescue/rescue bs=4096 count=108 2>/dev/null | cmp - /mnt/u/m3/indirect.bin\n"
        "printf 'FROM_STOCK_FREEBSD_16\\n' > /mnt/u/stock_note.txt\n"
        "mkdir -p /mnt/u/stock_dir\n"
        "printf 'STOCK_NESTED_OK\\n' > /mnt/u/stock_dir/from_stock.txt\n"
        "umount /mnt/u\n"
        "fsck_ffs -f -n /dev/vtbd1p2\n"
        "mount -t msdosfs /dev/vtbd1p1 /mnt/e\n"
        "test \"$(cat /mnt/e/M3TEST.TXT)\" = \"WRITTEN_BY_VESTRABSD_ESP\"\n"
        "printf 'FROM_STOCK_ESP_OK\\n' > /mnt/e/STOCKESP.TXT\n"
        "umount /mnt/e\n"
        "sync\n"
        "echo '===VB_ORACLE_VERIFY_OK==='\n"
    )
    print(f"==> [M3 Stage 2b/{isa}] Stock FreeBSD 16 fsck_ffs -f -n + bidirectional write-back")
    ora_res = run_oracle_one(ws, isa, oracle_script, extra_disk=disk_img, work_subdir="disktest_oracle_rt")
    if ora_res is None:
        return 1
    body, status = ora_res
    bad_fsck = ("UNREF", "BAD ", "INCORRECT", "MISSING", "WRONG", "SALVAGE", "RECONNECT", "MARK FILE SYSTEM CLEAN")
    if (
        status != 0
        or "FILE SYSTEM CLEAN" not in body
        or "Phase 5 - Check Cyl groups" not in body
        or "===VB_ORACLE_VERIFY_OK===" not in body
        or any(b in body for b in bad_fsck)
    ):
        print(f"FAIL: Stage 2b ({isa}) stock FreeBSD fsck_ffs/verify failed (exit {status}):\n{body}", file=sys.stderr)
        return 1
    print(f"  [OK] Stage 2b ({isa}): stock FreeBSD 16 fsck_ffs -f -n FILE SYSTEM IS CLEAN + write-back verified")

    # Stage 2c: Re-boot VestraBSD to read back stock FreeBSD's writes on UFS2 and ESP
    work_rb = work / "readback"
    work_rb.mkdir(parents=True, exist_ok=True)
    print(f"==> [M3 Stage 2c/{isa}] VestraBSD read-back of stock FreeBSD UFS2 & ESP writes")
    ok, serial = run_qemu_until(ws, isa, work_rb, f"file={disk_img}", "VB_BOOT_OK", timeout)
    if (
        not ok
        or "FROM_STOCK_FREEBSD_16" not in serial
        or "STOCK_NESTED_OK" not in serial
        or "FROM_STOCK_ESP_OK" not in serial
        or "===VB_M3_READBACK_OK===" not in serial
    ):
        pos = serial.find("VestraBSD M")
        print((serial[pos:] if pos >= 0 else serial)[-4000:], file=sys.stderr)
        print(f"FAIL: Stage 2c ({isa}) VestraBSD read-back failed", file=sys.stderr)
        return 1
    print(f"  [OK] Stage 2c ({isa}): bidirectional UFS2 + ESP msdosfs round-trip PASSED")
    return 0


def _disktest_stage3_powercut(ws: WorkspaceEnv, isa: str, fb: FreeBSDPaths, kernel_path: Path) -> int:
    work = (ws.root / "build" / isa / "qemu" / "disktest_powercut").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    rc_script = (
        "#!/rescue/sh\n"
        "export PATH=/rescue:/sbin:/bin:/usr/sbin:/usr/bin\n"
        "mkdir -p /pc\n"
        "seq=1\n"
        "while [ -f \"/pc/c_${seq}.txt\" ]; do\n"
        "  seq=$((seq + 1))\n"
        "done\n"
        "echo \"VB_PC_START=${seq}\"\n"
        "end=$((seq + 30))\n"
        "while [ \"$seq\" -le \"$end\" ]; do\n"
        "  printf 'POWERCUT_SEQ_%d_OK\\n' \"$seq\" > \"/pc/c_${seq}.txt\"\n"
        "  dd if=/rescue/rescue of=\"/pc/d_${seq}.bin\" bs=4096 count=4 2>/dev/null\n"
        "  sync\n"
        "  echo \"VB_COMMITTED=${seq}\"\n"
        "  seq=$((seq + 1))\n"
        "done\n"
        "sync\n"
        "/rescue/halt -q\n"
    )

    disk_img = _build_m3_gpt_disk_image(ws, isa, fb, kernel_path, work, rc_script=rc_script)
    if disk_img is None:
        return 1

    print(f"==> [M3 Stage 3/{isa}] 3x random QEMU SIGKILL power-cut survival + stock fsck_ffs recovery")
    rng = random.Random(0x56424D33 ^ hash(isa))
    max_committed = 0
    committed_seqs = set()
    commit_re = re.compile(r"VB_COMMITTED=(\d+)")

    for cycle in range(1, 4):
        cwork = work / f"cycle_{cycle}"
        cwork.mkdir(parents=True, exist_ok=True)
        flash = prepare_edk2_flash(ws, isa, cwork)
        if flash is None:
            return 1
        code_fd, vars_fd = flash
        serial_path = cwork / "serial.log"
        qlog_path = cwork / "qemu.log"
        serial_path.write_text("")
        qlog_path.write_text("")
        argv = _qemu_argv(ws, isa, code_fd, vars_fd, f"file={disk_img}", serial_path)

        with qlog_path.open("wb") as qerr:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=qerr)

        target_commit = max_committed + 2
        timeout = 90 if isa == "amd64" else 180
        deadline = time.monotonic() + timeout
        reached = False
        content = ""
        try:
            while time.monotonic() < deadline:
                if serial_path.is_file():
                    content = serial_path.read_bytes().decode("utf-8", errors="replace")
                    found_nums = [int(m.group(1)) for m in commit_re.finditer(content)]
                    if found_nums and max(found_nums) >= target_commit:
                        committed_seqs.update(found_nums)
                        max_committed = max(max_committed, max(found_nums))
                        reached = True
                        # Sleep a random 40..280 ms so the next write is mid-flight, then hard SIGKILL!
                        delay_ms = rng.randint(40, 280)
                        time.sleep(delay_ms / 1000.0)
                        proc.send_signal(signal.SIGKILL)
                        proc.wait()
                        # Re-read serial after kill to record every sync'd commit emitted before SIGKILL.
                        content2 = serial_path.read_bytes().decode("utf-8", errors="replace")
                        nums2 = [int(m.group(1)) for m in commit_re.finditer(content2)]
                        if nums2:
                            committed_seqs.update(nums2)
                            max_committed = max(max_committed, max(nums2))
                        print(f"  [cut {cycle}/3] SIGKILL +{delay_ms}ms after VB_COMMITTED={max_committed} (total synced={len(committed_seqs)})")
                        break
                    if any(m in content for m in ("PANIC:", "panic:", "VB_BOOT_FAIL")):
                        break
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGKILL)
                proc.wait()

        if not reached:
            print(f"FAIL: Stage 3 ({isa}) cycle {cycle} never reached VB_COMMITTED={target_commit}:\n{content[-3000:]}", file=sys.stderr)
            return 1

    # Verify the repeatedly power-cut UFS2 disk under stock FreeBSD 16.0-CURRENT fsck_ffs!
    seq_list = " ".join(str(x) for x in sorted(committed_seqs))
    verify_script = work / "oracle_powercut.sh"
    verify_script.write_text(
        "#!/rescue/sh\n"
        "set -e\n"
        "echo '--- fsck_ffs -p /dev/vtbd1p2 ---'\n"
        "fsck_ffs -p /dev/vtbd1p2\n"
        "echo '--- fsck_ffs -p (verify clean) /dev/vtbd1p2 ---'\n"
        "fsck_ffs -p /dev/vtbd1p2\n"
        "echo '--- fsck_ffs -f -n /dev/vtbd1p2 ---'\n"
        "fsck_ffs -f -n /dev/vtbd1p2\n"
        "mkdir -p /mnt/pc\n"
        "mount /dev/vtbd1p2 /mnt/pc\n"
        f"for i in {seq_list}; do\n"
        "  got=$(cat \"/mnt/pc/pc/c_${i}.txt\")\n"
        "  test \"$got\" = \"POWERCUT_SEQ_${i}_OK\"\n"
        "  dd if=/mnt/pc/rescue/rescue bs=4096 count=4 2>/dev/null | cmp - \"/mnt/pc/pc/d_${i}.bin\"\n"
        "done\n"
        "umount /mnt/pc\n"
        "echo '===VB_POWERCUT_OK==='\n"
    )
    ora_res = run_oracle_one(ws, isa, verify_script, extra_disk=disk_img, work_subdir="disktest_oracle_pc")
    if ora_res is None:
        return 1
    body, status = ora_res
    post_fn = body.split("--- fsck_ffs -f -n /dev/vtbd1p2 ---", 1)[-1]
    bad_fsck = ("UNREF", "BAD ", "INCORRECT", "MISSING", "WRONG", "SALVAGE", "RECONNECT", "MARK FILE SYSTEM CLEAN")
    if (
        status != 0
        or "FILE SYSTEM CLEAN" not in body
        or "Phase 5 - Check Cyl groups" not in post_fn
        or "===VB_POWERCUT_OK===" not in body
        or any(b in post_fn for b in bad_fsck)
    ):
        print(f"FAIL: Stage 3 ({isa}) power-cut recovery failed (exit {status}):\n{body}", file=sys.stderr)
        return 1
    print(f"  [OK] Stage 3 ({isa}): survived 3 random SIGKILL power cuts; fsck_ffs -p + -f -n CLEAN, all {len(committed_seqs)} synced commits intact")
    return 0


def disktest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    if not (fb.loader_dir / "loader.efi").is_file():
        print(f"error: missing {fb.loader_dir / 'loader.efi'}", file=sys.stderr)
        return 1

    if _disktest_stage1_unbind(ws, isa, fb, kernel_path) != 0:
        return 1
    if _disktest_stage2_roundtrip(ws, isa, fb, kernel_path) != 0:
        return 1
    if _disktest_stage3_powercut(ws, isa, fb, kernel_path) != 0:
        return 1
    print(f"==> disktest ({isa}) PASSED ALL 3 STAGES")
    return 0


FREEBSD_CLANG_TARGET: Dict[str, str] = {
    "amd64": "x86_64-unknown-freebsd16.0",
    "arm64": "aarch64-unknown-freebsd16.0",
    "riscv64": "riscv64-unknown-freebsd16.0",
}


def _extract_mu_block(log_text: str) -> Optional[str]:
    b_marker = "===VB_MU_BEGIN==="
    e_marker = "===VB_MU_END==="
    b = log_text.find(b_marker)
    if b < 0:
        return None
    b += len(b_marker)
    while b < len(log_text) and log_text[b] == "\r":
        b += 1
    if b < len(log_text) and log_text[b] == "\n":
        b += 1
    e = log_text.find(e_marker, b)
    if e < 0:
        return None
    raw = log_text[b:e]
    cleaned: List[str] = []
    for line in raw.splitlines(keepends=True):
        clean_line = line.replace("\r", "")
        if clean_line.lstrip().startswith("ENOSYS:") or clean_line.lstrip().startswith("syscall: ENOSYS"):
            continue
        cleaned.append(clean_line)
    return "".join(cleaned)


def _build_stock_multiuser_disk(
    ws: WorkspaceEnv,
    isa: str,
    fb: FreeBSDPaths,
    work: Path,
    extra_manifest: str,
    loader_extra: str = "",
) -> Optional[Path]:
    metalog = fb.oracle_dir / "METALOG"
    makefs = fb.host_tools_dir / "makefs"
    mkimg = fb.host_tools_dir / "mkimg"
    if not metalog.is_file() or not makefs.is_file() or not mkimg.is_file():
        print(f"error: oracle METALOG or host makefs/mkimg missing in {fb.base_dir}", file=sys.stderr)
        return None

    esp_dir = work / "esp"
    (esp_dir / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)
    shutil.copy2(fb.oracle_dir / "root" / "boot" / "loader.efi", esp_dir / "EFI" / "BOOT" / EFI_BOOT_FILENAME[isa])

    lconf = work / "loader.conf"
    lconf.write_text(
        'autoboot_delay="-1"\n'
        'beastie_disable="YES"\n'
        'loader_color="NO"\n'
        'boot_serial="YES"\n'
        'vfs.root.mountfrom="ufs:/dev/gpt/root"\n'
        + loader_extra
    )

    extra = (
        f"./boot/loader.conf type=file uname=root gname=wheel mode=0644 contents={lconf}\n"
        + extra_manifest
    )
    manifest = work / "manifest"
    _write_dedup_manifest(metalog, extra, manifest)

    img_log = work / "image.log"
    esp_img = work / "esp.img"
    root_img = work / "root.img"
    disk_img = work / "disk.img"
    with img_log.open("wb") as logf:
        for cmd in (
            [str(makefs), "-t", "msdos", "-o", "fat_type=16,sectors_per_cluster=1", "-s", "32m", str(esp_img), str(esp_dir)],
            [str(makefs), "-t", "ffs", "-B", "little", "-Z", "-o", "version=2,label=root", "-b", "15%", "-f", "4096", "-N", str(fb.oracle_dir / "root" / "etc"), str(root_img), str(manifest)],
            [str(mkimg), "-s", "gpt", "-f", "raw", "-p", f"efi/esp:={esp_img}", "-p", f"freebsd-ufs/root:={root_img}", "-o", str(disk_img)],
        ):
            rc = subprocess.run(cmd, cwd=str(fb.oracle_dir / "root"), stdout=logf, stderr=subprocess.STDOUT).returncode
            if rc != 0:
                print(f"error: failed building stock multiuser GPT image (see {img_log})", file=sys.stderr)
                return None
    esp_img.unlink(missing_ok=True)
    root_img.unlink(missing_ok=True)
    return disk_img


def multiuser_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    if not ws.clang.found or not ws.freebsd_src:
        print("error: clang and freebsd-src are required for `./vb multiuser`", file=sys.stderr)
        return 1
    qtool = ws.qemu[isa]
    if not qtool.found:
        print(f"error: {qtool.name} not found", file=sys.stderr)
        return 1

    work = (ws.root / "build" / isa / "qemu" / "multiuser").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    # 1. Cross-compile M4 C suite & unmodified FreeBSD pipe tests against oracle sysroot
    sysroot = fb.oracle_dir / "root"
    tgt = FREEBSD_CLANG_TARGET[isa]
    bin_m4 = work / "m4_suite"
    bin_pino = work / "pipe_ino_test"
    bin_pwrap = work / "pipe_wraparound_test"
    pipe_dir = ws.freebsd_src / "tests" / "sys" / "kern" / "pipe"

    print(f"==> multiuser ({isa}): cross-compiling FreeBSD M4 suite & /usr/tests pipe binaries")
    cc_jobs = [
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2", "-Wall", "-Wextra", "-Werror",
         str(ws.root / "tests" / "m4" / "m4_suite.c"), "-lpthread", "-o", str(bin_m4)],
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2",
         str(pipe_dir / "pipe_ino_test.c"), "-o", str(bin_pino)],
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2",
         str(pipe_dir / "pipe_wraparound_test.c"), "-o", str(bin_pwrap)],
    ]
    for cmd in cc_jobs:
        rc = subprocess.run(cmd).returncode
        if rc != 0:
            print(f"error: cross-compilation failed for {isa}: {' '.join(cmd)}", file=sys.stderr)
            return 1

    # 2. Stage unmodified stock FreeBSD image, swapping ONLY /boot/kernel/kernel + /etc/{fstab,rc.conf} + /vb/*
    fstab_path = work / "fstab"
    rcconf_path = work / "rc.conf"
    fstab_path.write_text("/dev/gpt/root / ufs rw 1 1\n")
    rcconf_path.write_text(
        'hostname="vestrabsd"\n'
        'ifconfig_lo0="inet 127.0.0.1 netmask 255.0.0.0"\n'
        'syslogd_enable="YES"\n'
        'devd_enable="YES"\n'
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

    vb_dir = work / "vb_disk"
    vb_dir.mkdir(parents=True, exist_ok=True)
    extra_mf = (
        f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kernel_path.resolve()}\n"
        f"./etc/fstab type=file uname=root gname=wheel mode=0644 contents={fstab_path}\n"
        f"./etc/rc.conf type=file uname=root gname=wheel mode=0644 contents={rcconf_path}\n"
        "./vb type=dir uname=root gname=wheel mode=0755\n"
        f"./vb/inspect.sh type=file uname=root gname=wheel mode=0755 contents={(ws.root / 'tests' / 'm4' / 'inspect.sh').resolve()}\n"
        f"./vb/m4_suite type=file uname=root gname=wheel mode=0755 contents={bin_m4}\n"
        f"./vb/pipe_ino_test type=file uname=root gname=wheel mode=0755 contents={bin_pino}\n"
        f"./vb/pipe_wraparound_test type=file uname=root gname=wheel mode=0755 contents={bin_pwrap}\n"
    )
    vb_disk = _build_stock_multiuser_disk(ws, isa, fb, vb_dir, extra_mf, loader_extra='vestrabsd.mode="multiuser"\n')
    if vb_disk is None:
        return 1

    # 3. Boot VestraBSD to real FreeBSD login:, log in as root, run /vb/inspect.sh, halt -p
    flash = prepare_edk2_flash(ws, isa, vb_dir)
    if flash is None:
        return 1
    code_fd, vars_fd = flash

    if isa == "amd64":
        mach_args = ["-machine", "q35", "-cpu", "max"]
        if not ws.host.is_macos and Path("/dev/kvm").exists():
            mach_args = ["-machine", "q35", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
        elif ws.host.is_macos:
            mach_args = ["-machine", "q35", "-accel", "tcg", "-cpu", "max"]
    elif isa == "arm64":
        mach_args = ["-machine", "virt,gic-version=3", "-cpu", "neoverse-n1"]
    else:
        mach_args = ["-machine", "virt,acpi=off", "-cpu", "max", "-boot", "menu=on,splash-time=0"]

    argv = [
        str(qtool.path),
        *mach_args,
        "-smp", "4",
        "-m", "2G",
        "-display", "none",
        "-monitor", "none",
        "-no-reboot",
        "-net", "none",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code_fd}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-drive", f"if=none,id=disk,format=raw,file={vb_disk}",
        "-device", "virtio-blk-pci,drive=disk,bootindex=0",
        "-device", "virtio-rng-pci",
        "-serial", "stdio",
    ]

    print(f"==> multiuser ({isa}): booting unmodified stock FreeBSD image with VestraBSD kernel to login:")
    qlog = vb_dir / "qemu.log"
    with qlog.open("wb") as qerr:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=qerr, bufsize=0)
    assert proc.stdin is not None and proc.stdout is not None
    log_buf = bytearray()

    def _wait_for(needle: str, start_pos: int, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        nbytes = needle.encode()
        fail_bytes = (b"PANIC:", b"panic:", b"VB_BOOT_FAIL")
        while time.monotonic() < deadline:
            window = log_buf[start_pos:]
            if nbytes in window:
                return True
            if any(fb_m in window for fb_m in fail_bytes):
                return False
            if proc.poll() is not None:
                break
            r, _, _ = select.select([proc.stdout], [], [], 0.05)
            if r:
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                log_buf.extend(chunk)
        return nbytes in log_buf[start_pos:]

    vb_ok = False
    boot_to = 120.0 if isa == "amd64" else 300.0
    cmd_to = 90.0 if isa == "amd64" else 240.0
    try:
        if not _wait_for("login:", 0, boot_to):
            print(f"multiuser ({isa}): did not reach FreeBSD login: prompt", file=sys.stderr)
        else:
            time.sleep(0.2)
            mark = len(log_buf)
            proc.stdin.write(b"root\n")
            proc.stdin.flush()
            if not _wait_for("# ", mark, 45.0):
                print(f"multiuser ({isa}): root login did not reach # prompt", file=sys.stderr)
            else:
                time.sleep(0.15)
                mark = len(log_buf)
                proc.stdin.write(b"/vb/inspect.sh\n")
                proc.stdin.flush()
                if not _wait_for("===VB_MU_END===", mark, cmd_to):
                    print(f"multiuser ({isa}): /vb/inspect.sh did not complete cleanly", file=sys.stderr)
                else:
                    end_pos = log_buf.find(b"===VB_MU_END===", mark)
                    prompt_mark = (end_pos + 15) if end_pos >= 0 else len(log_buf)
                    _wait_for("# ", prompt_mark, 15.0)
                    time.sleep(0.15)
                    mark = len(log_buf)
                    proc.stdin.write(b"halt -p\n")
                    proc.stdin.flush()
                    if not _wait_for("VB_BOOT_OK", mark, 45.0):
                        print(f"multiuser ({isa}): clean shutdown did not reach VB_BOOT_OK", file=sys.stderr)
                    else:
                        vb_ok = True
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait()

    slog = vb_dir / "session.log"
    slog.write_bytes(bytes(log_buf))
    log_text = log_buf.decode("utf-8", errors="replace")
    if not vb_ok:
        print(f"--- multiuser {isa} VestraBSD session log (tail) ---\n{log_text[-8000:]}", file=sys.stderr)
        return 1

    vb_out = _extract_mu_block(log_text)
    if vb_out is None:
        print(f"multiuser ({isa}): failed to extract VestraBSD transcript", file=sys.stderr)
        return 1

    # 4. Run stock FreeBSD fsck_ffs -f -n on the shut-down disk AND capture stock oracle baseline!
    oracle_script = work / "oracle_mu.sh"
    oracle_script.write_text(
        "#!/rescue/sh\n"
        "set -e\n"
        "mount -t tmpfs tmpfs /tmp\n"
        "fsck_ffs -f -n /dev/vtbd1p2 > /tmp/fsck.out 2>&1\n"
        "cat /tmp/fsck.out\n"
        "if grep -Eq 'UNREF|LINK COUNT|DUP/BAD|MISSING|INCORRECT|SALVAGE' /tmp/fsck.out; then echo 'ORACLE_FSCK_DIRTY'; exit 1; fi\n"
        "echo 'ORACLE_FSCK_OK'\n"
        "ifconfig lo0 inet 127.0.0.1 netmask 255.0.0.0 up\n"
        "mkdir -p /tmp/vb_mnt\n"
        "mount -o ro /dev/vtbd1p2 /tmp/vb_mnt\n"
        "mkdir -p /tmp/vb_bin\n"
        "cp /tmp/vb_mnt/vb/m4_suite /tmp/vb_mnt/vb/pipe_ino_test /tmp/vb_mnt/vb/pipe_wraparound_test /tmp/vb_bin/\n"
        "sed 's|/vb/|/tmp/vb_bin/|g' /tmp/vb_mnt/vb/inspect.sh > /tmp/inspect_oracle.sh\n"
        "chmod +x /tmp/inspect_oracle.sh /tmp/vb_bin/*\n"
        "umount /tmp/vb_mnt\n"
        "/tmp/inspect_oracle.sh\n"
    )
    print(f"==> multiuser ({isa}): running stock FreeBSD fsck_ffs -f -n + oracle baseline comparison")
    ora_res = run_oracle_one(ws, isa, oracle_script, extra_disk=vb_disk, work_subdir="multiuser/oracle")
    if ora_res is None:
        return 1
    otx, ost = ora_res
    if ost != 0 or "ORACLE_FSCK_OK" not in otx:
        print(f"error: stock FreeBSD fsck_ffs/oracle failed on {isa} (exit={ost}):\n{otx}", file=sys.stderr)
        return 1

    ora_out = _extract_mu_block(otx)
    if ora_out is None:
        print(f"multiuser ({isa}): failed to extract oracle transcript:\n{otx}", file=sys.stderr)
        return 1

    if vb_out != ora_out:
        print(f"FAIL multiuser ({isa}): VestraBSD output differs from stock FreeBSD oracle!", file=sys.stderr)
        diff = difflib.unified_diff(
            ora_out.splitlines(keepends=True),
            vb_out.splitlines(keepends=True),
            fromfile=f"oracle-{isa}",
            tofile=f"vestrabsd-{isa}",
        )
        sys.stderr.writelines(diff)
        return 1

    print(
        f"  [OK] multiuser ({isa}): PASSED (stock image login:, ps/top/procstat/mount/gpart/devinfo/"
        f"sysctl/dmesg/kldstat/lo0/sockstat/script/su, M4 C suite + stock pipe tests match oracle 100%, "
        f"clean shutdown fsck_ffs OK)"
    )
    return 0
