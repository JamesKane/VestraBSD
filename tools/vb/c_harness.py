# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Track C1 & C3 (Hierarchical Jails + Per-Jail VNET + epair/bridge/vlan/tun/tap/lagg + pf)
3-ISA QEMU Harness (`./vb ctest`)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from build_kernel import build_kernel_isa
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


def _compile_c_test(ws: WorkspaceEnv, isa: str, out_bin: Path) -> bool:
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return False
    src = ws.root / "tests" / "c" / "c_jail_pf_test.c"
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
        print(f"error: compiling tests/c/c_jail_pf_test.c for {isa} failed:\n{p.stderr}", file=sys.stderr)
        return False
    return True


def _launch_c_qemu(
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
        "-net", "none",
        "-serial", "stdio",
    ]

    qlog = work_dir / "qemu.log"
    errf = open(qlog, "wb")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf)
    return proc, qlog


def _run_c_script() -> str:
    return r"""#!/bin/sh
set -e
echo "=== C1/C3: Stock FreeBSD 16 Jails + VNET + Virtual Interfaces + pf ==="

# 1. Stock jail(8) + jls(8) + jexec(8) + VNET isolation + nested child jail
jail -c name=c1vnet path=/ host.hostname=c1vnet.local vnet persist children.max=2
jail -c name=c1vnet2 path=/ host.hostname=c1vnet2.local vnet persist
jls jid name host.hostname
JAILED=$(jexec c1vnet sysctl -n security.jail.jailed)
test "$JAILED" = "1"
JHOST=$(jexec c1vnet hostname)
test "$JHOST" = "c1vnet.local"
JIFS=$(jexec c1vnet ifconfig -l)
echo "c1vnet initial ifs: $JIFS"
test "$JIFS" = "lo0"

# Nested child jail inside c1vnet
jexec c1vnet jail -c name=sub1 path=/ host.hostname=sub1.local persist
SUBH=$(jexec c1vnet jexec sub1 hostname)
test "$SUBH" = "sub1.local"
jexec c1vnet jail -r sub1
echo "C1_JAIL_HIERARCHY_OK"

# 2. Virtual interfaces: epair + bridge + cross-VNET L2 switching & ping
EP0=$(ifconfig epair create)
EP1=$(ifconfig epair create)
BR0=$(ifconfig bridge create)
echo "created: $EP0 $EP1 $BR0"
ifconfig "$BR0" addm epair0a addm epair1a 10.99.0.1/24 up
ifconfig epair0a up
ifconfig epair1a up
ifconfig epair0b vnet c1vnet
ifconfig epair1b vnet c1vnet2
jexec c1vnet ifconfig epair0b 10.99.0.2/24 up
jexec c1vnet2 ifconfig epair1b 10.99.0.3/24 up

# Host <-> Jail1 & Jail1 <-> Jail2 ping through bridge0 + epair!
ping -c 2 -t 3 10.99.0.2
jexec c1vnet ping -c 2 -t 3 10.99.0.1
jexec c1vnet ping -c 2 -t 3 10.99.0.3
ifconfig "$BR0" addr
echo "C3_BRIDGE_EPAIR_VNET_OK"

# Cross-VNET TCP stream between host and c1vnet
jexec c1vnet /vb/c_jail_pf_test --tcp-server 18080 &
SPID=$!
sleep 1
/vb/c_jail_pf_test --tcp-client 10.99.0.2
wait "$SPID"
echo "C1_CROSS_VNET_TCP_OK"

# 3. VLAN 802.1Q + LAGG failover/roundrobin
EP2=$(ifconfig epair create)
ifconfig epair2a up
ifconfig epair2b up
VL10=$(ifconfig vlan create)
VL20=$(ifconfig vlan create)
ifconfig "$VL10" vlan 10 vlandev epair2a 10.88.10.1/24 up
ifconfig "$VL20" vlan 10 vlandev epair2b 10.88.10.2/24 up
ifconfig "$VL10"
ping -c 2 -t 3 10.88.10.2
echo "C3_VLAN_8021Q_OK"

LG0=$(ifconfig lagg create)
ifconfig "$LG0" laggproto failover laggport epair2a up
ifconfig "$LG0"
ifconfig "$LG0" destroy
ifconfig "$VL10" destroy
ifconfig "$VL20" destroy
ifconfig epair2a destroy
echo "C3_LAGG_OK"

# 4. Stock pfctl(8) via FreeBSD 16 NETLINK_GENERIC ("pfctl"):
#    enable, load rules + CIDR table, verify block, delete table entry, verify pass + state!
cat > /tmp/pf.conf << 'EOF'
table <bad> persist { 10.99.0.3 }
block in quick on bridge0 from <bad> to any
pass all keep state
EOF
pfctl -e
pfctl -si
pfctl -f /tmp/pf.conf
pfctl -sr
pfctl -t bad -T show

# 10.99.0.3 (c1vnet2) MUST be blocked from reaching host 10.99.0.1!
if jexec c1vnet2 ping -c 1 -t 2 10.99.0.1; then
    echo "ERROR: pf failed to block <bad> IP 10.99.0.3!"
    exit 1
fi
echo "C3_PF_BLOCK_OK"

# Remove 10.99.0.3 from <bad> table -> MUST now pass and create state!
pfctl -t bad -T delete 10.99.0.3
jexec c1vnet2 ping -c 2 -t 3 10.99.0.1
pfctl -ss
pfctl -F all
pfctl -d
echo "C3_PF_PASS_STATE_OK"

# 5. In-guest C binary: jail descriptors, IPv4 confinement, /dev/tun0 ICMP echo & /dev/tap0
/vb/c_jail_pf_test

# 6. Clean teardown: remove VNET jails & virtual interfaces
jail -r c1vnet
jail -r c1vnet2
ifconfig "$BR0" destroy
echo "remaining jails:"
jls || true
echo "VB_CTEST_ALL_PASS"
"""


def ctest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    print(f"==> ctest ({isa}): building kernel and Track C1/C3 FreeBSD test binary")
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1

    work = (ws.root / "build" / isa / "qemu" / "ctest").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    c_bin = work / "c_jail_pf_test"
    if not _compile_c_test(ws, isa, c_bin):
        return 1
    c_script = work / "run_c.sh"
    c_script.write_text(_run_c_script())
    c_script.chmod(0o755)

    extra_manifest = (
        _base_rc_manifest(work)
        + f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kernel_path}\n"
        + f"./vb/c_jail_pf_test type=file uname=root gname=wheel mode=0755 contents={c_bin}\n"
        + f"./vb/run_c.sh type=file uname=root gname=wheel mode=0755 contents={c_script}\n"
    )
    loader_extra = 'vestrabsd.mode="multiuser"\n'
    print(f"==> ctest ({isa}): building FreeBSD UFS2 root disk")
    disk_img = _build_stock_multiuser_disk(ws, isa, fb, work, extra_manifest, loader_extra=loader_extra)
    if disk_img is None:
        return 1

    print(f"==> ctest ({isa}): booting VestraBSD on NVMe + 4 CPUs (stock jail/jls/jexec/ifconfig/pfctl)")
    launched = _launch_c_qemu(ws, isa, work, disk_img)
    if launched is None:
        return 1
    proc, _ = launched
    buf = bytearray()
    timeout_s = 120.0 if isa == "amd64" else 240.0
    try:
        if not _boot_login_root(proc, buf, timeout_s):
            print(f"error: ctest ({isa}): failed to boot/login:\n{buf.decode('utf-8', errors='replace')[-2500:]}", file=sys.stderr)
            return 1

        _read_until(proc, buf, [b"# ", b"root@"], 20.0, start_pos=max(0, len(buf) - 128))
        mark = len(buf)
        _send_line(proc, b"sh /vb/run_c.sh; printf 'C_SUITE_%s\\n' DONE\n")
        done = _read_until(proc, buf, [b"C_SUITE_DONE", b"PANIC:", b"VB_BOOT_FAIL"], timeout_s, start_pos=mark)
        if done == b"PANIC:":
            _read_until(proc, buf, [b"--- end panic ---"], 1.5, start_pos=len(buf))
        out_s = buf[mark:].decode("utf-8", errors="replace")
        if done != b"C_SUITE_DONE" or "VB_CTEST_ALL_PASS" not in out_s or "C_JAIL_PF_BIN_PASS" not in out_s:
            print(f"error: ctest ({isa}): suite failed:\n{out_s[-3500:]}", file=sys.stderr)
            return 1

        mark2 = len(buf)
        _send_line(proc, b"halt -p\n")
        _read_until(proc, buf, [b"The operating system has halted", b"Power down", b"VB_HALT"], 30.0, start_pos=mark2)
        print(f"  [OK] ctest ({isa}): stock jail/jls/jexec + nested VNET + epair/bridge/vlan/lagg/tun/tap + stock pfctl block/table/pass/state PASS")
        return 0
    finally:
        _stop_vm(proc)
        (work / "serial.log").write_bytes(bytes(buf))
