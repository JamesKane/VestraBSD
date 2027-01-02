# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Entry point for the VestraBSD front-door CLI (`./vb`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Dict, Sequence

# Ensure sibling modules in tools/vb/ are importable regardless of cwd.
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from commands import (
    cmd_abi,
    cmd_avtest,
    cmd_bench,
    cmd_boot,
    cmd_build,
    cmd_check,
    cmd_clean,
    cmd_compare,
    cmd_ctest,
    cmd_disktest,
    cmd_doctor,
    cmd_drmtest,
    cmd_dump,
    cmd_fmt,
    cmd_heterotest,
    cmd_interactive,
    cmd_measure,
    cmd_metalimg,
    cmd_metaltest,
    cmd_modtest,
    cmd_multiuser,
    cmd_nettest,
    cmd_oracle,
    cmd_adrentest,
    cmd_panthtest,
    cmd_radtest,
    cmd_powertest,
    cmd_probe,
    cmd_retro,
    cmd_setup,
    cmd_test,
    cmd_vestrac,
)
from env import WorkspaceEnv, discover_workspace


def print_help() -> None:
    print(
        "VestraBSD front-door tool (./vb)\n\n"
        "Workspace & toolchain commands (Fedora Linux & macOS):\n"
        "  ./vb doctor                      Check host tools, LLVM 23, vestrac, QEMU, EDK2, sibling repos\n"
        "  ./vb setup [options]             Configure .vb.env workspace paths & optionally build vestrac\n"
        "  ./vb vestrac <subcmd>            Build/test vestrac, run conformance, summarize refusal log, or pass through\n"
        "  ./vb fmt [--check]               Format (or verify formatting of) all .vst sources\n"
        "  ./vb retro [list|new|log]        Manage milestone retrospectives for the Vestra language team\n\n"
        "Kernel engineering commands:\n"
        "  ./vb check                       Verify SPDX, .S placement, doc links, forbid ceilings, vestrac check & audit\n"
        "  ./vb probe                       Run positive & negative Vestra compiler probes (Sky1 + kernel idioms)\n"
        "  ./vb abi [--check]               Import FreeBSD ABI oracle headers & generate verified Vestra ABI (M0.5)\n"
        "  ./vb build [isa...]              Check sources and build kernel (amd64, arm64, riscv64)\n"
        "  ./vb boot [isa...]               Build and boot VestraBSD in QEMU via stock loader.efi (M0.2)\n"
        "  ./vb oracle [script] [isa...]    Run script on stock FreeBSD GENERIC oracle in QEMU (M0.3)\n"
        "  ./vb compare [script] [isa...]   Compare script output against stock FreeBSD oracle (M2)\n"
        "  ./vb interactive [isa...]        Run interactive typed /rescue/sh TTY session in QEMU (M2)\n"
        "  ./vb disktest [isa...]           Run M3 storage, unbind, UFS2/ESP round-trip & power-cut suite\n"
        "  ./vb multiuser [isa...]          Run M4 multi-user stock image login:, tools, M4 suite & oracle parity\n"
        "  ./vb nettest [isa...]            Run M5 network mirror, pkg, tcpdump, vtnet0 unbind & dual-VM TCP\n"
        "  ./vb metaltest [isa...]          Run M6 first-metal NVMe, e1000e, xHCI(ukbd0+da0), SDHCI & IOMMU suite\n"
        "  ./vb modtest [isa...]            Run Track K1 native .ko module preload, ABI, dep & 4-thread unload suite\n"
        "  ./vb avtest [isa...]             Run Track H input/evdev, USB HID, virtio-sound, HDA & USB audio suite\n"
        "  ./vb drmtest [isa...]            Run Track G1-G2 DRM core, simpledrm, dma-buf, sync_file & virtio-gpu suite\n"
        "  ./vb panthtest [isa...]          Run Track G4 Arm Mali-G720 CSF GPU UAPI, hang/watchdog, sched & panthor.ko suite\n"
        "  ./vb radtest [isa...]            Run Track G5 Radeon RDNA2 & Southern Islands amdgpu.ko 3-ISA suite\n"
        "  ./vb adrentest [isa...]          Run Track G6 Adreno 690 & SC8280XP MDSS v8.1 msm.ko 3-ISA suite\n"
        "  ./vb heterotest [isa...]         Run M8 Sky1 DPU + Mali-G720 + VPU + NPU 12-frame 0-copy & thermal/unbind suite\n"
        "  ./vb ctest [isa...]              Run Track C1/C3 Jails + VNET + epair/bridge/vlan/tun/tap/lagg + pfctl suite\n"
        "  ./vb powertest [isa...]          Run M7 power islands, thermal budget, C-states, powerd(8) & quiesce suite\n"
        "  ./vb bench [--enforce] [isa...]  Run interleaved VestraBSD vs Stock FreeBSD NVMe benchmarks (Charter D12)\n"
        "  ./vb metalimg [isa...]           Build flashable UEFI GPT metal images (amd64, arm64, riscv64)\n"
        "  ./vb measure [--local] [isa...]  Trace stock FreeBSD contract with DTrace in QEMU (M0.4)\n"
        "  ./vb dump <file>                 Decode a VestraBSD structured crash dump (M1)\n"
        "  ./vb test                        Run checks, compiler probes, and host tests\n"
        "  ./vb clean                       Remove build/ (keeps .vb.env)\n"
        "  ./vb help                        Show this help\n"
    )


COMMANDS: Dict[str, Callable[[WorkspaceEnv, Sequence[str]], int]] = {
    "doctor": cmd_doctor,
    "setup": cmd_setup,
    "vestrac": cmd_vestrac,
    "fmt": cmd_fmt,
    "retro": cmd_retro,
    "check": cmd_check,
    "probe": cmd_probe,
    "abi": cmd_abi,
    "build": cmd_build,
    "boot": cmd_boot,
    "oracle": cmd_oracle,
    "compare": cmd_compare,
    "interactive": cmd_interactive,
    "disktest": cmd_disktest,
    "multiuser": cmd_multiuser,
    "nettest": cmd_nettest,
    "metaltest": cmd_metaltest,
    "modtest": cmd_modtest,
    "avtest": cmd_avtest,
    "drmtest": cmd_drmtest,
    "panthtest": cmd_panthtest,
    "radtest": cmd_radtest,
    "adrentest": cmd_adrentest,
    "heterotest": cmd_heterotest,
    "ctest": cmd_ctest,
    "powertest": cmd_powertest,
    "bench": cmd_bench,
    "metalimg": cmd_metalimg,
    "measure": cmd_measure,
    "dump": cmd_dump,
    "test": cmd_test,
    "clean": cmd_clean,
}


def main(argv: Sequence[str]) -> int:
    if len(argv) < 2 or argv[1] in ("help", "-h", "--help"):
        print_help()
        return 0

    cmd = argv[1]
    handler = COMMANDS.get(cmd)
    if handler is None:
        print(f"error: unknown command '{cmd}'\n", file=sys.stderr)
        print_help()
        return 1

    root = _THIS_DIR.parent.parent
    ws = discover_workspace(root)
    return handler(ws, argv[2:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
