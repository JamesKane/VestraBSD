# VestraBSD

A FreeBSD-compatible kernel in **Vestra**, BSD-2-Clause, for 64-bit UEFI machines. VestraBSD is the parallel sister effort to [ModernBSD](../ModernBSD): it follows the exact same rigid six-layer kernel architecture, hardware targets, and milestone roadmap, while using our own systems programming language — [Vestra](../../lang/Vestra) — to make architectural invariants compiler-enforced by construction.

FreeBSD's userland gets what a stock FreeBSD kernel gives it. Inside, kernel state is expressed with affine and `linear` ownership, `nonescaping` views, compile-time `using`/`with` capability rows, module-level `forbid` bans on unsafe operations, rank-2 `[Brand]` device isolation, and pure `comptime` layout checks — with zero garbage collection, zero hidden runtime, and zero unsafe capabilities in drivers and upper layers.

**Status: M6 (First metal) complete (2026-12-30). Next is M7 (Power proof).** Across `amd64`, `arm64`, and `riscv64` in 4-CPU SMP QEMU, our 100% pure-Vestra freestanding kernel (65,891 LOC across 32 packages + `check/`, **zero `.S` assembly files**, and **zero unsafe** across all **49,847 LOC [75.7%]** of `platform`, `abi`, all 16 `lib/*` packages including `lib/aml` and `lib/sched`, `machine`, **all L4 drivers `drivers/bus`** including NVMe, Intel `e1000e`/`igb`/`igc`, Realtek `rge`, USB 3.0 xHCI + `ukbd0` + `da0`, SDHCI, and Platform Bus + SCMI v2.0, **all 7 L5 services**, `contract/syscall`, and `check/`) boots **unmodified stock FreeBSD 16.0-CURRENT disk images** on real PCIe hardware emulation through **Intel VT-d, AMD-Vi, and ARM SMMUv3 hardware IOMMUs** with live native Vestra ACPI AML evaluation. It passes `./vb metaltest` across all 3 ISAs (NVMe root `nda0` + `nda1`, `e1000e` `em0` DHCP/ping/ping6/fetch/`pkg install vbhello`, `xhci0` + live QEMU HMP `sendkey` to `ukbd0` + BOT/SCSI `da0` R/W, SDHCI `mmcsd0` R/W, `pciconf -l`/`devinfo`/`gpart show`, and forced `nvme1`/`xhci0` unbinds with `ledger_rem=0`), publishes interleaved NVMe benchmarks vs. stock FreeBSD 16 GENERIC ([`docs/benchmarks/m6-baseline.md`](docs/benchmarks/m6-baseline.md)) and flashable 3-ISA UEFI GPT metal images (`./vb metalimg`, [`docs/bringup/m6-first-metal.md`](docs/bringup/m6-first-metal.md)), and retains 100% pass rates across `./vb nettest`, `./vb multiuser`, `./vb disktest`, `./vb boot`, and `./vb test` (`tests/host_{foundation,m1..m6}` including 50k AML fuzz & 100k parser fuzz, `check/` catching 28/28 planted concurrency bugs across 21 models, `test_dump.py`, and 9/9 negative build gates). See the [M6 Milestone Retrospective](docs/retrospectives/m6-first-metal.md) for compiler & language feedback delivered to the Vestra team.

Because `vestrac` is under active development alongside this kernel (with remaining compiler bugs on the macOS host and open items for Linux and `x86_64` freestanding targets), every milestone closes with a formal **Milestone Retrospective** ([docs/retrospectives/](docs/retrospectives/README.md)) feeding concrete bugs, ergonomics, and RFD candidates back to the Vestra language team.

## Read in this order

1. [Charter](docs/charter.md): mission, the userland guarantee, supported machines, what is removed, licence, decisions, and the Vestra feedback loop
2. [Architecture](docs/architecture.md): the layer cake, package-enforced boundaries, `forbid` ceilings, and three walk-throughs
3. [Roadmap](docs/roadmap.md): milestones M0–M11, parallel tracks, just-in-time low-level designs, and retrospective exit gates
4. [Retrospectives](docs/retrospectives/README.md): per-milestone compiler & language feedback log (starting with [M0 Pre-Kickoff Baseline](docs/retrospectives/m0-baseline.md))
5. High-level designs, one for each part of the cake:

| Layer | Design |
|---|---|
| Foundation | [01 Vestra discipline and static safety](docs/design/01-vestra.md) |
| L1 | [02 Ports and boot](docs/design/02-arch-boot.md) |
| L2 | [03 Machine graph](docs/design/03-machine-graph.md) |
| L3 | [04 Power](docs/design/04-power.md) |
| L3 | [05 Execution](docs/design/05-execution.md) |
| L3 | [06 Memory](docs/design/06-memory.md) |
| L3 | [07 Leases and lifetimes](docs/design/07-lifetimes.md) |
| L4 | [08 Drivers](docs/design/08-drivers.md) |
| L4–L5 | [09 GPU, NPU, display and media](docs/design/09-accelerators.md) |
| L5 | [10 Processes and security](docs/design/10-process-security.md) |
| L5 | [11 Files and storage](docs/design/11-storage.md) |
| L5 | [12 Networking](docs/design/12-network.md) |
| L6 | [13 FreeBSD contract](docs/design/13-contract.md) |
| Across | [14 Verification](docs/design/14-verification.md) |
| L4 | [15 Kernel modules and foreign C code](docs/design/15-modules.md) |

## Front Door (`./vb`) & Workspace Setup (Fedora & macOS)

Requires `vestrac` (from `../../lang/Vestra`), Clang 23 + `ld.lld` (for L1 `.S` assembly objects, C ABI layout oracle verification, and host fuzzing), QEMU for `amd64`, `arm64`, and `riscv64`, EDK2 firmware, and `../freebsd-src` at the revision pinned in [`.freebsd-revision`](.freebsd-revision).

Primary development runs on **Fedora Linux**; macOS compiler-team workspaces are supported out of the box (auto-detecting Homebrew LLVM 23 and Homebrew QEMU/EDK2, and avoiding Fedora's Swiftly `clang-21` shim in favor of system Clang 23). Local overrides live in `.vb.env` (gitignored).

```sh
# Workspace & toolchain setup (Fedora Linux or macOS)
./vb doctor                       # check host tools, LLVM 23, vestrac, QEMU, EDK2, sibling repos
./vb setup [--vestra <dir>] [--freebsd <dir>] [--build-vestrac [debug|release]]
./vb vestrac build [--release] [--lsp]   # build vestrac (and vestra-lsp) via swift build
./vb vestrac test | conformance | log    # run compiler tests, conformance, or refusal log summary
./vb fmt [--check]                # format all .vst sources with vestrac fmt
./vb retro [list | new <mN-slug> | log]  # manage milestone retrospectives for the Vestra team

# Kernel engineering commands
./vb check                        # SPDX, .S rules, doc links, forbid ceilings, vestrac check & audit
./vb abi [--check]                # import FreeBSD ABI headers, verify C oracle, generate Vestra ABI
./vb probe                        # run positive & negative Vestra compiler probes (Sky1 + kernel idioms)
./vb build [isa...]               # build the VestraBSD kernel for amd64, arm64, riscv64
./vb boot [isa...]                # build and boot VestraBSD in QEMU via stock loader.efi
./vb oracle [script] [isa...]     # run script on stock FreeBSD GENERIC oracle in QEMU
./vb compare [script] [isa...]    # run script on VestraBSD vs stock FreeBSD oracle and diff transcripts
./vb interactive [isa...]         # run interactive typed /rescue/sh TTY session in QEMU (M2)
./vb disktest [isa...]            # run M3 unbind, UFS2/ESP round-trip, fsck_ffs & power-cut suite
./vb multiuser [isa...]           # run M4 unmodified FreeBSD multi-user login, tools, suite & oracle parity
./vb nettest [isa...]             # run M5 offline mirror oracle parity, vtnet0 unbind & dual-VM impaired TCP
./vb metaltest [isa...]           # run M6 first-metal NVMe, e1000e, xHCI(ukbd0+da0), SDHCI & IOMMU suite
./vb bench [isa...]               # run interleaved VestraBSD vs Stock FreeBSD NVMe benchmarks (M6)
./vb metalimg [isa...]            # build flashable UEFI GPT metal images (amd64, arm64, riscv64)
./vb dump <file>                  # decode a VestraBSD structured crash dump (charter D8)
./vb measure [--local] [isa...]   # trace stock FreeBSD contract with DTrace in QEMU
./vb test                         # run checks, probes, and host tests
./vb help                         # list all commands
```

## Sources

| Source | Use |
|---|---|
| `../../lang/Vestra` | The Vestra language specification (`SPEC.md`), primer (`PRIMER.md`), conformance suite, and `vestrac` compiler |
| `../ModernBSD` | Parallel C23 sister kernel sharing our exact architecture, hardware targets, and milestone roadmap |
| `../freebsd-src` (`main`, `4ae5cb639ea4`, 16.0-CURRENT) | The userland contract, ABI headers, algorithms, and BSD-licensed code to port. Never written to |
| `../freebsd-bugs` | Faults found in FreeBSD along the way |
| `../AbyssBSD-v2` | Permissive reference for the native DRM core and native GPU/display drivers |
| `../chinese-wall/specs` | Clean-room hardware facts for target boards where no permissive source exists |

## Licence

BSD-2-Clause for the project and its new code ([LICENSE](LICENSE)). Files derived from other work keep their authors' copyright lines and licence.
