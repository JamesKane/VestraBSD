# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""QEMU UEFI boot, FreeBSD loader/oracle cache resolver, and differential harness (`./vb boot`, `oracle`, `compare`)."""

from __future__ import annotations

import difflib
import io
import os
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


def run_oracle_one(ws: WorkspaceEnv, isa: str, script_path: Path) -> Optional[Tuple[str, int]]:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return None
    metalog = fb.oracle_dir / "METALOG"
    makefs = fb.host_tools_dir / "makefs"
    mkimg = fb.host_tools_dir / "mkimg"
    if not metalog.is_file() or not makefs.is_file() or not mkimg.is_file():
        print(f"error: oracle image or host tools missing in {fb.base_dir}", file=sys.stderr)
        return None

    work = (ws.root / "build" / isa / "qemu" / "oracle").resolve()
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

    print(f"==> running stock FreeBSD oracle ({isa}) on {script_path}{' (cached)' if fb.is_shared_cache else ''}")
    timeout = 120 if isa == "amd64" else 240
    ok, serial = run_qemu_until(ws, isa, work, f"snapshot=on,file={disk_img}", "===VB_END ", timeout)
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
                        if not (_wait_for("^C", mark, 20.0) and _wait_for("# ", mark, 20.0)):
                            print(f"interactive ({isa}): Ctrl-C SIGINT did not interrupt sleep", file=sys.stderr)
                        else:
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
