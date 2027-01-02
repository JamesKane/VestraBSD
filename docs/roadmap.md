# Roadmap

*Draft of 2026-12-30.* What is built, in what order, which low-level designs (LLDs) are written just-in-time before coding, and when each **Milestone Retrospective** is delivered to the Vestra language team. This is the single source of truth for milestone state.

**Now: Track C (Contract breadth) / Track Z (ZFS) / M9 (RISC-V metal). Track G3–G4 & M8 (Heterogeneous proof) completed on 2026-12-31:** 100% pure-Vestra Unix kernel (94,976 LOC across 42 kernel packages + `check/` plus 6 loadable `.ko` modules, zero `.S` assembly files, **75,743 LOC [79.7%] zero-unsafe**, **0 new unsafe discharges in `unsafe-audit.tsv`**) delivers zero-unsafe Track G3 Sky1 Display Chain (`sky1_display`, 5/5 components, AbyssBSD-verified Linlon-D6 1PPC timing, seamless UEFI GOP hand-over `simpledrm -> sky1_dpu`), Track G4 Arm Mali-G720-Immortalis CSF GPU (`packages/lib/panthor` + `drivers.panthor` + `modules/panthor/panthor.ko`, Panthor 1.6 UAPI `0x40..0x4e`, 4-level LPAE MMU, lazy MCU boot, 50 ms idle autosuspend/resume preserving 128 work registers, hang recovery, 5 s watchdog, 10 ms turn scheduler + 100 ms starvation boost), and M8 Sky1 Linlon VPU (`/dev/media/vpu0`) + Zhouyi NPU (`/dev/accel/npu0`) executing a 12-frame zero-copy VPU → Mali GPU → Sky1 Display pipeline (`cpu_copy_bytes == 0`) under one unified `soc-package` thermal budget — passing `./vb panthtest` and `./vb heterotest` on `amd64`, `arm64`, and `riscv64`, `./vb test` (`tests/host_g4` 50k fuzz, `check/` 34/34 clean & 43/43 planted bugs caught), regressions (`./vb drmtest`, `./vb modtest`, `./vb powertest`), [Track G4 bring-up report](bringup/track-g4-panthor.md), [M8 bring-up report](bringup/m8-heterogeneous-proof.md), and [M8 Retrospective](retrospectives/m8-heterogeneous-proof.md) published (Charter D17). VestraBSD mirrors [ModernBSD's](../../ModernBSD/docs/roadmap.md) milestone sequence (M0–M11 and Tracks C, G, H, K, Z).

## How to read this

- A milestone is done ONLY when:
  1. Its **exit test** passes on every ISA it names (not merely when code compiles),
  2. `vestrac check --all-targets` and `vestrac audit` pass with zero unexplained discharges and zero unsafe capabilities in forbidden packages, AND
  3. Its **Milestone Retrospective** (`docs/retrospectives/m<N>-<slug>.md`) is written and committed (Charter D17).
- Only the current milestone (M0) has ordered execution steps; later milestones list work areas and gain detailed steps when reached.
- Sizes (`S`, `M`, `L`, `XL`) are relative complexity estimates, not calendar dates.
- Measurements always precede design decisions they inform; when measurements or `vestrac` capabilities contradict this roadmap, update this roadmap first.
- Milestones M0 through M5 run entirely in QEMU (`q35`, ARM64 `virt`, RV64 `virt` with EDK2). No physical board is touched until multi-user FreeBSD and networking work in QEMU.

## Low-level designs (LLDs)

High-level designs (`docs/design/`) state *what* and *why*. An LLD (`docs/lld/<name>.md`) states *how* in enough detail to code from, written **just in time** when its milestone starts.

Write an LLD when at least one trigger applies:

| Code | Reason | Typical sign |
|---|---|---|
| **I** | Shared **interface** | Changing it later rewrites many drivers or filesystems |
| **C** | **Concurrency** beyond unit tests | Multi-lock protocols, lock-free reads, teardown races (ships with a `check/` model) |
| **D** | **Data loss** or hardware damage | On-disk ordering, DMA isolation, power/thermal sequences |
| **P** | Structural **port** | Keeps FreeBSD's algorithm while changing ownership/locking structure |

Skip an LLD when a public spec or FreeBSD source is already the design (virtio, NVMe, FAT, UDP), or when a quick experiment answers the question sooner.

A VestraBSD LLD specifies: Vestra types (`struct`, `enum`, `unique`, `linear`, `nonescaping`, `capability struct`); module/package boundaries and `forbid` declarations; `using` capability rows and lock-rank order; `throws(E)` failure handling; `@nopanic`/`@without` promises; tests/models; and explicit non-goals.

Markers below: **✎** = LLD before code; **—** = straight to code; **⚗** = experiment first.

## Overview

```mermaid
flowchart LR
  M0["M0 Foundations"] --> M1["M1 Core kernel"] --> M2["M2 First program"] --> M3["M3 Disks and files"] --> M4["M4 Multi-user"] --> M5["M5 Network"] --> M6["M6 First metal"] --> M7["M7 Power proof"] --> M8["M8 Heterogeneous proof"]
  M6 --> M9["M9 RISC-V metal"]
  M7 --> M10["M10 Remaining boards"]
  M10 --> M11["M11 Development machine"]
  C --> M11
  M5 --> C["C: contract breadth"]
  M5 --> G1["G1-G2: graphics in QEMU"]
  M6 --> G3["G3: Sky1 display"]
  G1 --> G3 --> G4["G4: Mali"] --> M8
  M5 --> H["H: input and sound"]
  M7 --> G4
  M4 --> K["K: modules"]
  M3 --> Z["Z: ZFS"]
```

| # | Milestone | Size | Exit test (+ Retrospective gate) | LLDs |
|---|---|---|---|---|
| **M0** | [Foundations](#m0-foundations) | M | Minimal Vestra kernel booted by stock `loader.efi` prints parsed boot metadata on 3 ISAs; oracle boots under same harness; positive/negative Vestra compiler probes & audit gates pass; M0 retrospective published | 2 |
| **M1** | [Core kernel](#m1-core-kernel) | L | 4 CPUs run kernel threads under preemption, SMP self-tests & model checker pass on 3 ISAs; M1 retrospective published | 4 |
| **M2** | [First program](#m2-first-program) | L | FreeBSD's static `/rescue/init` and `/rescue/sh` run a script and typed session matching the oracle on 3 ISAs; M2 retrospective published | 4 |
| **M3** | [Disks and files](#m3-disks-and-files) | XL | UFS2 root on virtio-blk survives random power cuts and round-trips `fsck_ffs` with stock; unbind under load empties lease ledger with zero `linear` leaks; M3 retrospective published | 6 |
| **M4** | [Multi-user](#m4-multi-user) | XL | Unmodified FreeBSD installation boots to login; tools (`ps`, `procstat`, `gpart`, `devinfo`, `sysctl`) and selected `/usr/tests` match oracle; M4 retrospective published | 6 |
| **M5** | [Network](#m5-network) | XL | Installation configures networking with `dhclient` and installs a package with `pkg`; TCP survives loss/reordering; M5 retrospective published | 3 |
| **M6** | [First metal](#m6-first-metal) | XL | Boots from NVMe with Ethernet and USB keyboard on Orange Pi 6 Plus and X870E; first interleaved benchmarks vs stock & ModernBSD; M6 retrospective published | 4 |
| **M7** | [Power proof](#m7-power-proof) | L | On Sky1 every idle island is off; thermal budget divides heat across engines; charter D12 performance bar enforced; M7 retrospective published | 2 |
| **M8** | [Heterogeneous proof](#m8-heterogeneous-proof) | L | Video decode → GPU → display on Sky1 zero-copy under one thermal budget; M8 retrospective published | 1 |
| **M9** | [RISC-V metal](#m9-risc-v-metal) | L | Boots on Orange Pi RV2 and BPI-SM10; M9 retrospective published | 1 |
| **M10** | [Remaining boards](#m10-remaining-boards) | XL | OptiPlex 3060, Z690 build server, Dragon Q8B, VisionFive 2, Mac Pro 6,1; M10 retrospective published | 1 |
| **M11** | [Development machine](#m11-development-machine) | M | B650E desktop (RTX 5070 Ti) self-hosts a full day of VestraBSD development; M11 retrospective published | 0 |

| Track | Starts | Delivers |
|---|---|---|
| [**C** Contract breadth](#track-c-contract-breadth) | After M5 | Full charter guarantee: `GENERIC` minus published omissions |
| [**G** Graphics](#track-g-graphics) | G1–G2 after M5; G3 after M6; G4 after M7 | Native Vestra DRM core and GPU/display drivers |
| [**H** Input and sound](#track-h-input-and-sound) | H1 with G1; H2–H3 after M6 USB | `/dev/input`, USB HID, `/dev/dsp` |
| [**K** Modules](#track-k-modules) | After M4 | Native Vestra loadable kernel modules (`SPEC.md` §13.4 / ELF64) and `kldload`/`kldunload` |
| [**Z** ZFS](#track-z-zfs) | Z0 any time; Z1 after M3 | D6 decision, then ZFS read → write → root |

## Decisions due

D1–D5, D6 (first half: UFS2 first), D7 (native Vestra AML), D8–D12, D16 (out of scope), and D17 (mandatory retrospectives) are settled. Remaining proposals:

| Before | Settle | Reason |
|---|---|---|
| M0 Step 1 | D13 (host tooling language / Linux `vestrac` readiness) | Confirms whether `./vb` and `check/` run natively as Vestra binaries on both macOS and Linux hosts |
| Z1 starts | D6 second half (ZFS approach) | Decided after Z0 format/cost study |
| G1 starts | **D14 (Settled 2026-12-31):** Native Vestra DRM core & GPU/display drivers (zero LinuxKPI, zero `drm-kmod`, zero raw-boundary escapes) | Shapes L5 accel (`svc_accel`) and L4 graphics (`fwfb`, `virtio_gpu`, future G3–G8) |
| K1 starts | Module format (Vestra `loadable` §13.4 vs interim ELF64 C-ABI entry) | Depends on `vestrac` dynamic linking schedule |
| G7 starts | D15 (clean-room NVIDIA Nova spec) | Decides RTX 4070 / 5070 Ti bring-up |

## M0: Foundations *(Complete — 2026-12-30)*

**Goal.** Complete the Vestra engineering loop around a minimal freestanding kernel booted by `loader.efi` on all 3 ISAs (including the very first freestanding `x86_64` boot under `vestrac`), establish the verified C-to-Vestra FreeBSD ABI bridge, stand up the oracle harness and compiler-probe gate, and deliver the M0 Retrospective to the Vestra language team.

| Step | Work | LLD first? | Status |
|---|---|---|---|
| 1 | **Repo, `Vestra.toml` workspace, target definitions, compiler probes, and `./vb` CLI.** `packages/platform/Vestra.toml` (`vestrabsd-{amd64,arm64,riscv64}`, `[build] nofp = true`), cross-platform Fedora/macOS `./vb`, `vestrac check --all-targets` & `unsafe-audit.tsv`, and 12 positive/negative compiler probes with diagnostic tag verification | — | **Done (2026-12-30)** |
| 2 | ⚗ **3-ISA `loader.efi` experiment.** 100% pure-Vestra freestanding kernel (module-level `asm` in `packages/arch/src/start_*.vst`, zero `.S` files) linked with `ld/kernel.ld` (`ET_EXEC`, `PT_DYNAMIC`, `--hash-style=sysv`, W^X `PT_LOAD`, `kernphys`) booted by stock `loader.efi` under EDK2 in QEMU on `amd64`, `arm64`, and `riscv64`, printing parsed `BootInfo` on serial console | — Experiment answered it | **Done (2026-12-30)** |
| 3 | **Oracle and comparison harness.** `./vb oracle` supporting shared read-only FreeBSD cache + `../freebsd-src` (`4ae5cb639ea4`), passing `tests/oracle/shell.sh` on all 3 ISAs | — [14](design/14-verification.md) | **Done (2026-12-30)** |
| 4 | **Contract baseline import/verification.** `4ae5cb639ea4` baselines in [`docs/contract/`](contract/README.md) and `tests/measure/` verified by `./vb measure` | — Tool + baseline data | **Done (2026-12-30)** |
| 5 | **Verified C-to-Vestra ABI bridge and generators.** `./vb abi` & `./vb abi --check`: 377 verbatim FreeBSD headers (`IMPORTS.tsv`), Clang 23 FreeBSD-target `sizeof`/`offsetof` oracle on 3 ISAs, zero-unsafe `@repr(C)` Vestra structs with `comptime` layout asserts (`packages/contract/abi/`), 98 errnos (`foundation.errno`), 494 syscalls (D4 cutoff), and 507 measured ioctls verified | ✎ [**`abi-bridge`**](lld/abi-bridge.md) (I) | **Done (2026-12-30)** |
| 6 | **Foundation package (`packages/foundation/`).** Strong address/ID structs, `SpinLock[T]`, `RefCount`, `LateInit[T]`, `ByteRing[N]`, `@nopanic` `LogBuf`, `AbiZeroBuf[N]`, `RegWindow`/`LiveRegs`, `@nofp` freestanding memory routines, native host test (`tests/host_foundation`), and 3-ISA in-kernel boot self-tests | ✎ [**`foundation`**](lld/foundation.md) (I) | **Done (2026-12-30)** |
| 7 | **Negative build-check & audit gate.** `tests/test_build_checks.py` (9/9 planted violations caught) + 11 tag-checked negative probes + `CheckLinked` ELF verification | — [01](design/01-vestra.md) | **Done (2026-12-30)** |
| 8 | **M0 Milestone Retrospective.** Published [`docs/retrospectives/m0-foundations.md`](retrospectives/m0-foundations.md) with 7 compiler bugs, 4 ergonomic notes, 3 tracked workarounds, and prioritized P0/P1/P2 feedback for the Vestra team | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb check`, `./vb abi --check`, `./vb probe`, `./vb build`, `./vb boot` (all 3 ISAs: `VB_FOUNDATION_OK` + `VB_BOOT_OK`), `./vb oracle tests/oracle/shell.sh` (all 3 ISAs), `./vb measure`, and [`docs/retrospectives/m0-foundations.md`](retrospectives/m0-foundations.md) published.

## M1: Core kernel *(Complete — 2026-12-30)*

**Goal.** L1, L2, zero-unsafe libraries, and L3 without devices or userland: memory, threads, timers, SMP, debugging, and the stateless model checker.

| Work | LLD first? | Status |
|---|---|---|
| Entry, traps, per-CPU layout, kernel virtual memory map per ISA (100% Vestra module-level `asm`, zero `.S` files) | ✎ [**`kernel-layout`**](lld/kernel-layout.md) (I) | **Done (2026-12-30)** |
| Frame allocator, zero-unsafe 3-ISA `lib/mmu` + `lib/mem` (`boot_memory`, `buddy`, generic `PtOps` walker), W^X final switch, TLB shootdown, 20 UMA-style slab zones | ✎ [**`kernel-memory`**](lld/kernel-memory.md) (I, C) | **Done (2026-12-30)** |
| Threads (`capability struct Sleepable`), context switch, preemption, wait queues, priority-inheriting `SleepLock`, WITNESS lock-rank checker, AP startup (SIPI/PSCI/SBI-HSM) | ✎ [**`threads`**](lld/threads.md) (I, C) | **Done (2026-12-30)** |
| Zero-unsafe static machine graph (`packages/machine/`) from ACPI 2.0 fixed tables and FDT v17 + phandle/cycle/overlap resolution + board corrections | ✎ [**`machine-graph`**](lld/machine-graph.md) (I) | **Done (2026-12-30)** |
| Early console, `@panic_handler`, serial kernel debugger (`db>`), structured crash dump (`VBDMP001`) + `./vb dump` + `tests/test_dump.py` | — | **Done (2026-12-30)** |
| Interrupt controllers (LAPIC, GICv3, PLIC/SBI) and timers (HPET/LAPIC, ARM Generic, RV64 SBI) | — Public specs & FreeBSD source | **Done (2026-12-30)** |
| Zero-unsafe stateless model checker (`check/`, 6/6 clean models, 9/9 planted bugs caught) + `tests/host_m1` (3-ISA MMU/walker, ACPI, FDT, quirks) | — | **Done (2026-12-30)** |
| M1 Milestone Retrospective ([`docs/retrospectives/m1-core-kernel.md`](retrospectives/m1-core-kernel.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb check`, `./vb build`, `./vb boot` (4/4 CPUs online on `amd64`, `arm64`, and `riscv64`, passing `normal` and `random-preempt+fail-inject` SMP stress passes with `VB_FOUNDATION_OK`, `VB_M1_OK`, and `VB_BOOT_OK`), `./vb oracle tests/oracle/shell.sh` (3 ISAs), `unsafe-audit.tsv` locked (0 unsafe in zero-unsafe layers, 0 `.S` files), and [`docs/retrospectives/m1-core-kernel.md`](retrospectives/m1-core-kernel.md) published.

## M2: First program *(Complete — 2026-12-30)*

**Goal.** Run unmodified FreeBSD static binaries (`/rescue/init`, `/rescue/sh`) and dynamic ELF binaries (`ld-elf.so.1`).

| Work | LLD first? | Status |
|---|---|---|
| Syscall decode/authorize/encode path (`packages/contract/syscall`, zero-unsafe), `uaccess` `.fixups` copyIn/Out, zero-silent-stub `ENOSYS` logging | ✎ [**`syscall-path`**](lld/syscall-path.md) (I) | **Done (2026-12-30)** |
| Address spaces: zero-unsafe `packages/lib/maps`, frame-backed `VmObject` radix trees, COW shadow chains + sole-owner reclamation, `VmSpace`, `mmap`/`munmap`/`mprotect`, demand/COW faults | ✎ [**`address-spaces`**](lld/address-spaces.md) (C, P) | **Done (2026-12-30)** |
| Zero-unsafe process tree (`packages/services/proc`): `ProcStage`, COW `fork`/`vfork`, static + dynamic `PT_INTERP` + `#!` `execve`, `_exit`, `wait4`/`wait6`, per-ISA `sigcode` & signal delivery/`sigreturn`, console TTY | ✎ [**`process-lifecycle`**](lld/process-lifecycle.md) (C) | **Done (2026-12-30)** |
| Zero-unsafe Vnode layer (`packages/services/vfs`): `tmpfs` populated from `mfs_root` tar, `devfs`, pipes, Capsicum `FdTable`, path lookup + symlinks/hardlinks | ✎ [**`vnode-layer`**](lld/vnode-layer.md) (I, C) | **Done (2026-12-30)** |
| Zero-unsafe `packages/lib/{elf,archive,signals}`, shared page (`sigcode` + `vdso_timekeep`), `kenv`, `sysctl`, dynamic `PT_INTERP` (`/libexec/ld-elf.so.1`), `tests/host_m2`, 3 M2 `check/` models (9/9 clean, 12/12 planted bugs caught) | — | **Done (2026-12-30)** |
| M2 Retrospective ([`docs/retrospectives/m2-first-program.md`](retrospectives/m2-first-program.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb check`, `./vb boot` (3 ISAs), `./vb compare tests/oracle/shell.sh` (exact match, 11 lines, 3 ISAs), `./vb compare tests/oracle/diff_calls.sh` (exact match, 24 lines, 3 ISAs), `./vb interactive` (automated typed `/rescue/init -s` -> `/rescue/sh` TTY session on all 3 ISAs), `unsafe-audit.tsv` locked (0 unsafe across all 12,960 LOC of zero-unsafe layers, 0 `.S` files), and [`docs/retrospectives/m2-first-program.md`](retrospectives/m2-first-program.md) published.

## M3: Disks and files *(Complete — 2026-12-30)*

**Goal.** First zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`) drivers under leases and a crash-consistent UFS2 root filesystem.

| Work | LLD first? | Status |
|---|---|---|
| Leases, `Gate`, `linear struct GateToken`, ledger, `[Brand]` device handles, ten-step ending (`packages/lib/lease`, `core.lease`) | ✎ [**`leases`**](lld/leases.md) (I, C) | **Done (2026-12-30)** |
| Device memory views, `linear struct DmaLoan`, bounce buffers, coherent rings, frame quarantine (`core.dma`, `mem_frames`) | ✎ [**`device-memory`**](lld/device-memory.md) (I, D) | **Done (2026-12-30)** |
| Zero-unsafe L4 PCIe ECAM bus, MSI-X + INTx fallback, `virtio-blk`, `virtio-rng` (`packages/drivers/bus`) | — | **Done (2026-12-30)** |
| Zero-unsafe storage graph (GEOM): `linear struct BioRequest`, GPT/MBR tasting (`packages/lib/geom`), `gpt/<label>`, `md0`, orphan/spoil, `kern.geom.confxml` (`packages/services/geom`) | ✎ [**`storage-graph`**](lld/storage-graph.md) (I, C) | **Done (2026-12-30)** |
| Unified L3 page cache, 4-page read-ahead, ascending write-back, sticky errors, `fsync`/`sync`, page daemon shrinkers (`core.page_cache`) | ✎ [**`page-cache`**](lld/page-cache.md) (C, D) | **Done (2026-12-30)** |
| Lock-free Epoch/SMR reclamation (`packages/lib/epoch`, `core.epoch`) and epoch-backed VFS name cache (`vfs.namecache`) | ✎ [**`reclamation`**](lld/reclamation.md) (I, C) | **Done (2026-12-30)** |
| Zero-unsafe FreeBSD 16 UFS2 (`packages/lib/fs_ufs`, `packages/services/fs_ufs`: CRC32C check-hashes, exact frags + promotion, single/double indirect, ordered metadata + `BIO_FLUSH`, SU+J recovery) and ESP `msdosfs` (`packages/lib/fs_msdos`, `packages/services/fs_msdos`) | ✎ [**`ufs`**](lld/ufs.md) (D, P) | **Done (2026-12-30)** |
| M3 `check/` models (12/12 clean, 18/18 planted bugs caught), `tests/host_m3` (+ 100k parser fuzz), `./vb disktest`, and M3 Retrospective ([`docs/retrospectives/m3-disks-and-files.md`](retrospectives/m3-disks-and-files.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb disktest` across all 3 ISAs (`amd64`, `arm64`, `riscv64` — forced 4-CPU `vtbd0` unbind `leaked_grants=0`, bidirectional UFS2 + ESP `msdosfs` round-trip with stock FreeBSD 16 `fsck_ffs -p` + `fsck_ffs -f -n`, and 3× random `SIGKILL` power-cut survival), full M1/M2 regression parity (`./vb boot`, `./vb compare`, `./vb interactive` on all 3 ISAs), `unsafe-audit.tsv` locked (0 unsafe across all 22,083 LOC of zero-unsafe layers including all L4 drivers and L5 storage/filesystems, 0 `.S` files), and [`docs/retrospectives/m3-disks-and-files.md`](retrospectives/m3-disks-and-files.md) published.

## M4: Multi-user *(Complete — 2026-12-30)*

**Goal.** Unmodified FreeBSD image boots to multi-user login.

| Work | LLD first? | Status |
|---|---|---|
| Full signals, job control, sessions, terminals, PTYs (`vfs.{pty,tty,pipe}`, `proc.table`) | ✎ [**`signals-and-terminals`**](lld/signals-and-terminals.md) (C, P) | **Done (2026-12-30)** |
| `kqueue`, `poll`, `select`, `ppoll`/`pselect`, and FreeBSD 16 `inotify` (`packages/services/event`) | ✎ [**`kqueue`**](lld/kqueue.md) (I, C) | **Done (2026-12-30)** |
| `umtx` and `libthr` multithreading (with 3-ISA FPU/SIMD switch & `.fixups` `vb_arch_cas_user32`) | ✎ [**`umtx`**](lld/umtx.md) (C) | **Done (2026-12-30)** |
| `sysctl` tree projections (`kinfo_*`, `xfile`, `xunpcb`/`xinpgen`, `hw.bus.*`, `vm.*`, `net.*`, `kern.geom.confxml`, `kern.msgbuf`) | ✎ [**`sysctl-projection`**](lld/sysctl-projection.md) (I) | **Done (2026-12-30)** |
| Credentials, `AuthToken` / `authorize` (`packages/lib/auth`), Capsicum rights, `pdfork`, visibility iterators | ✎ [**`authorization`**](lld/authorization.md) (I) | **Done (2026-12-30)** |
| Socket layer, `AF_UNIX` (`SCM_RIGHTS` + `SCM_CREDS` + mark-and-sweep cycle GC), `lo0` loopback, `AF_NETLINK`/`AF_ROUTE`, POSIX/SysV IPC (`packages/services/net`) | ✎ [**`sockets`**](lld/sockets.md) (I, C) | **Done (2026-12-30)** |
| Dynamic linking (`rtld`), `/sbin/init`, `/etc/rc`, `getty`, `login`, `su`, `script`, `devd`, `syslogd`, `kld*` built-in reporting, `flock`, `ptrace`, M4 `check/` models (15/15 clean, 22/22 bugs caught), `tests/host_m4`, `./vb multiuser`, and M4 Retrospective ([`docs/retrospectives/m4-multi-user.md`](retrospectives/m4-multi-user.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb multiuser` across all 3 ISAs (`amd64`, `arm64`, `riscv64` — unmodified stock FreeBSD 16.0-CURRENT disk image boots to `login:`, logs in as `root`, runs `/vb/inspect.sh` covering `sysctl`, `ps`, `top`, `procstat`, `mount`, `gpart`, `devinfo`, `dmesg`, `kldstat`, `ifconfig lo0`, `sockstat -u`, `script`, `su`, 11-subsystem `/vb/m4_suite`, and unmodified FreeBSD `pipe_ino_test`/`pipe_wraparound_test` matching stock FreeBSD oracle 100%, clean `halt -p` passing stock `fsck_ffs -f -n`), full M1–M3 regression parity (`./vb boot`, `./vb compare`, `./vb interactive`, `./vb disktest` on all 3 ISAs), `unsafe-audit.tsv` locked (0 unsafe across all 31,770 LOC [66.4%] of zero-unsafe layers, 0 `.S` files), and [`docs/retrospectives/m4-multi-user.md`](retrospectives/m4-multi-user.md) published.

## M5: Network *(Complete — 2026-12-30)*

**Goal.** Networking configures via DHCP and installs packages via `pkg`.

| Work | LLD first? | Status |
|---|---|---|
| `unique struct Packet`, external/unmapped storage, offloads, zero-unsafe `packages/lib/netparse` (+ verified classic BPF VM) | ✎ [**`packets`**](lld/packets.md) (I, P) | **Done (2026-12-30)** |
| `NetStack` instances, interfaces, async `lo0-rx`, routes, ARP/NDP+SLAAC neighbours, `AF_ROUTE` + `AF_NETLINK` + `NET_RT_*`/`SIOC*`/`BIOC*` projections | ✎ [**`interfaces-and-routes`**](lld/interfaces-and-routes.md) (I, C) | **Done (2026-12-30)** |
| RFC 9293 TCP (`packages/lib/tcp`, integer-only NewReno & CUBIC, SACK, OOO reassembly, RTO, zero-window probe) | ✎ [**`tcp`**](lld/tcp.md) (C, P) | **Done (2026-12-30)** |
| IPv4, IPv6, ICMPv4/v6 (incl. RFC 4443 Port Unreachable), ARP/NDP+SLAAC, UDPv4/v6, raw sockets, zero-unsafe `virtio-net` (`vtnet0`), clonable `/dev/bpf` + BPF VM, M5 `check/` models (18/18 clean, 25/25 bugs caught), `tests/host_m5` (+ 100k fuzz), `./vb nettest` | — | **Done (2026-12-30)** |
| M5 Retrospective ([`docs/retrospectives/m5-network.md`](retrospectives/m5-network.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb nettest` across all 3 ISAs (`amd64`, `arm64`, `riscv64` — stock `dhclient`, IPv6 SLAAC, `ping`, `ping6`, `netstat -rn`, `arp -an`, `ndp -an`, `fetch`, `pkg bootstrap` + `pkg install`, `tcpdump`, `/vb/m5_net_suite`, and unmodified FreeBSD `/usr/tests` `socket_afinet` & `udp6` matching stock FreeBSD 16 oracle 100%; forced `vtnet0` unbind emptying lease ledger `ledger_rem=0`; dual-VM VestraBSD <-> stock FreeBSD 16 128 KiB bidirectional TCP surviving 5% loss + 5% reordering in both CUBIC and NewReno), full M0–M4 regression parity (`./vb boot`, `./vb disktest`, `./vb multiuser` on all 3 ISAs), `unsafe-audit.tsv` locked at 151 entries (**0 new unsafe discharges in M5**, **74.2%** zero-unsafe across 58,267 kernel+check LOC, 0 `.S` files), and [`docs/retrospectives/m5-network.md`](retrospectives/m5-network.md) published.

## M6: First metal *(Complete — 2026-12-30)*

**Goal.** Real hardware bring-up on Orange Pi 6 Plus (Sky1, ARM64) and X870E (x86-64), plus first interleaved benchmarks vs stock FreeBSD and ModernBSD.

| Work | LLD first? | Status |
|---|---|---|
| Native Vestra ACPI AML interpreter (`packages/lib/aml`, zero-unsafe, Charter D7) + `DMAR`/`IVRS`/`IORT`/`PPTT`/`DSDT`/`SSDT` & FDT `arm,smmu-v3`/`arm,scmi`/I²C/GPIO/capacity parsing | ✎ [**`aml`**](lld/aml.md) (D) | **Done (2026-12-30)** |
| IOMMU backends: Intel VT-d (`DMAR`), AMD-Vi (`IVRS`), ARM SMMUv3 (`IORT`/FDT) wired transparently into `core.dma` + `core.lease` Step 5 isolation | ✎ [**`iommu`**](lld/iommu.md) (I, C, D) | **Done (2026-12-30)** |
| Zero-unsafe USB 3.0 xHCI, hubs, HID boot keyboard (`ukbd0` -> console TTY + `/dev/ukbd0`), BOT/SCSI mass storage (`da0` -> GEOM) | ✎ [**`usb`**](lld/usb.md) (I, C) | **Done (2026-12-30)** |
| Zero-unsafe CPU-class & energy/fairness scheduler policy (`packages/lib/sched`) wired into `core.exec_sched` | ✎ [**`scheduler`**](lld/scheduler.md) (C, P) | **Done (2026-12-30)** |
| Zero-unsafe NVMe (`nda`), Intel `e1000e`/`igb`/`igc` (`em`/`igb`/`igc`), Realtek `rge`, SDHCI (`mmcsd0`), Platform Bus (UARTs/GPIO/DW-I²C/SCMI v2.0), `/dev/pci` (`pciconf -l`), `check/` 21/21 & 28/28, `tests/host_m6` (+ 50k AML fuzz), interleaved benchmarks ([`docs/benchmarks/m6-baseline.md`](benchmarks/m6-baseline.md)), flashable UEFI metal images (`./vb metalimg`, [`docs/bringup/m6-first-metal.md`](bringup/m6-first-metal.md)) | — | **Done (2026-12-30)** |
| M6 Retrospective ([`docs/retrospectives/m6-first-metal.md`](retrospectives/m6-first-metal.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-30)** |

**Exit test.** *Passed on 2026-12-30:* `./vb test`, `./vb metaltest` across all 3 ISAs (`amd64` Intel VT-d + AMD-Vi, `arm64` ARM SMMUv3, `riscv64` FDT — NVMe root `nda0` + `nda1`, Intel `e1000e` `em0` DHCP/ping/ping6/fetch/`pkg install vbhello`, USB 3.0 `xhci0` + live QEMU HMP `sendkey` to `ukbd0` + `da0` R/W, SDHCI `mmcsd0` R/W, live ACPI AML, `pciconf -l`/`devinfo`/`gpart show`, forced `nvme1`/`xhci0` unbinds `ledger_rem=0`), `./vb bench` published in [`docs/benchmarks/m6-baseline.md`](benchmarks/m6-baseline.md), `./vb metalimg` built for all 3 ISAs, full M0–M5 regressions green, `unsafe-audit.tsv` locked (**75.7%** zero-unsafe across 65,891 kernel+check LOC, 0 unsafe in all 6 metal drivers, 0 `.S` files), and [`docs/retrospectives/m6-first-metal.md`](retrospectives/m6-first-metal.md) published.

## M7: Power proof *(Complete — 2026-12-31)*

**Goal.** Idle islands power off; unified thermal budget governs all engines; charter D12 enforced.

| Work | LLD first? | Status |
|---|---|---|
| Power islands, recipes, `linear struct PowerHold`, `nonescaping struct LiveRegs`, break-even timers, rollback, shutdown quiesce, SCMI v2.0 peer validation (`packages/lib/power`, `core.power_islands`, `drivers.platform_bus`) | ✎ [**`islands`**](lld/islands.md) (I, C, D) | **Done (2026-12-31)** |
| Performance domains, sensors, integer PID thermal groups, fan actuators, critical emergency trip (`@nopanic @without(Alloc)`, `core.power_thermal`) | ✎ [**`thermal-budget`**](lld/thermal-budget.md) (D) | **Done (2026-12-31)** |
| CPU idle states (`C1`/`C2`/`C3`), P-state frequency scaling, live `kern.cp_time`/`kern.cp_times`, `dev.cpu.*`/`hw.acpi.*`, `/dev/acpi`, unmodified FreeBSD `powerd(8)` (`core.power_cpu`), 16/16 probes, `tests/host_m7` (+ 50k fuzz), `check/` 30/30 & 39/39, 3-ISA `./vb powertest`, 21/21 Charter D12 `./vb bench --enforce` ([`docs/benchmarks/m7-d12.md`](benchmarks/m7-d12.md)) | — | **Done (2026-12-31)** |
| M7 Bring-Up Report ([`docs/bringup/m7-power-proof.md`](bringup/m7-power-proof.md)) & M7 Retrospective ([`docs/retrospectives/m7-power-proof.md`](retrospectives/m7-power-proof.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-31)** |

**Exit test.** *Passed on 2026-12-31:* `./vb check` (40 packages, **0 new unsafe discharges**, **79.2%** zero-unsafe across 86,154 LOC, 0 `.S` files), `./vb test` (ABI, 16/16 probes including `neg_dropped_power_hold` & `neg_alloc_in_thermal_emergency`, all host+fuzz suites including `tests/host_m7` 50k fuzz, `check/` 30/30 clean & 39/39 planted bugs caught, 9/9 negative build gates), `./vb powertest` on `amd64`, `arm64`, and `riscv64` (7/8 idle islands OFF, demand wake & break-even power-down, step-2 rollback & recovery, multi-engine thermal throttling, 97 °C CRITICAL emergency trip, real C1/C2/C3 residency, live unmodified `/usr/sbin/powerd`, clean `halt -p` quiesce), `./vb bench --enforce` (**21/21 Charter D12 checks PASS** across all 3 ISAs in [`docs/benchmarks/m7-d12.md`](benchmarks/m7-d12.md)), `./vb disktest` (3-ISA UFS2 3× random `SIGKILL` + stock `fsck_ffs -p` & `-f -n` clean), and [`docs/retrospectives/m7-power-proof.md`](retrospectives/m7-power-proof.md) published.

## M8: Heterogeneous proof *(Complete — 2026-12-31)*

**Goal.** Zero-copy multi-engine pipeline under one thermal budget (requires G3–G4).

| Work | LLD first? | Status |
|---|---|---|
| Userspace interface for hardware video codecs (`/dev/media/vpu0`, `'M'`) and NPUs (`/dev/accel/npu0`, `'N'`) + unified `soc-package` thermal QoS coupling | ✎ [**`media-interface`**](lld/media-interface.md) (I) | **Done (2026-12-31)** |
| Sky1 Linlon VPU + Arm Mali-G720 CSF GPU + Sky1 Linlon-D6 Display 12-frame zero-copy fence pipeline + Zhouyi NPU + `tests/host_g4` (50k fuzz) + `check/` 34/34 & 43/43 + 3-ISA `./vb heterotest` | — | **Done (2026-12-31)** |
| M8 Bring-Up Report ([`docs/bringup/m8-heterogeneous-proof.md`](bringup/m8-heterogeneous-proof.md)) & M8 Retrospective ([`docs/retrospectives/m8-heterogeneous-proof.md`](retrospectives/m8-heterogeneous-proof.md)) | — [Retrospectives](retrospectives/README.md) | **Done (2026-12-31)** |

**Exit test.** *Passed on 2026-12-31:* `./vb check` (42 kernel+`check/` packages + 6 `.ko` modules, **0 new unsafe discharges**, **79.7%** zero-unsafe across 94,976 LOC, 0 `.S` files), `./vb test` (`tests/host_g4` + 50k fuzz, `check/` 34/34 clean & 43/43 planted bugs caught), `./vb heterotest` on `amd64`, `arm64`, and `riscv64` (12/12 zero-copy frames `cpu_copy_bytes=0`, seamless GOP handover `fwfb_handed_over=1`, Zhouyi NPU job, tight `5000 mW @ 83 °C` thermal degradation `allocated_mw <= group_budget_mw`, idle island power-down, live mid-stream open-FD unbind of `vpu`/`gpu`/`disp` returning `ENXIO` with `ledger_rem=0`, `active_dmabufs=0`, `active_fences=0`), cross-subsystem regressions (`./vb drmtest`, `./vb modtest`, `./vb powertest`) green, and [`docs/retrospectives/m8-heterogeneous-proof.md`](retrospectives/m8-heterogeneous-proof.md) published.

## M9–M11: RISC-V metal, remaining boards, development machine

- **M9 (RISC-V metal):** ✎ **`devices-without-iommu`** (D); SpacemiT K1 (Orange Pi RV2) and K3 (BPI-SM10) + M9 retrospective.
- **M10 (Remaining boards):** OptiPlex 3060, Z690 build server (USB boot only — shared host), Dragon Q8B (✎ **`qualcomm-services`**), VisionFive 2, Mac Pro 6,1 (dual GPU + CPU shared heatsink thermal proof) + M10 retrospective.
- **M11 (Development machine):** B650E desktop + RTX 5070 Ti (Blackwell), after C6, G5, and G7 — full self-hosted development day (booted from separate test disk) + M11 retrospective.

## Parallel tracks

Each parallel track publishes a retrospective upon completion of its major phase.

### Track C: Contract breadth (after M5)
- **C1:** Jails + per-jail VNET (`NetStack`) — ✎ [**`jails`**](lld/jails.md) (C). **Done (2026-12-31):** hierarchical `lib/jail`, `proc.jail`, `FILE_JAILDESC`, multi-VNET `NetStack`, `jail`/`jail_set`/`jail_get`/`jail_attach`/`jail_remove`/`jail_*_jd`, `security.jail.*` sysctls, unmodified stock FreeBSD 16 `jail(8)`/`jls(8)`/`jexec(8)` + nested VNET jails verified on 3 ISAs.
- **C2:** Audit (BSM), MAC framework + base policies, `rctl`/`racct`.
- **C3:** `pf` (✎ [**`pf`**](lld/pf.md) C, P), bridges, VLANs, `epair`, `tun`/`tap`, `lagg`. **Done (2026-12-31):** `lib/pf` + `svc_net.pf` (stateful filter, SNAT/RDR/BINAT + RFC 1624 incremental checksums, CIDR tables, atomic transactions, FreeBSD 16 `NETLINK_GENERIC` `"pfctl"` + `/dev/pf` ioctls), `epair`, `bridge` FDB, 802.1Q `vlan`, `tun`/`tap`, and `lagg`.
  - **C1 & C3 Exit test.** *Passed on 2026-12-31:* `./vb check` (44 packages + `check/` + 6 `.ko` modules, **0 new unsafe discharges**, **82.7%** zero-unsafe across 102,918 LOC, 0 `.S` files), `./vb test` (`tests/host_c` + 50k fuzz, `check/` 37/37 clean & 46/46 planted bugs caught), `./vb ctest` on `amd64`, `arm64`, and `riscv64` (stock `jail`/`jls`/`jexec`/`ifconfig`/`ping`/`pfctl` + `c_jail_pf_test`, [bring-up report](bringup/track-c1-c3-jails-pf.md)), `./vb nettest amd64` & `./vb multiuser amd64` regressions green, and [Track C1 & C3 Retrospective](retrospectives/track-c1-c3-jails-pf.md) published (Charter D17).
- **C4:** Crypto framework (✎ **`crypto`** I, D), GELI, IPsec, kTLS, WireGuard.
- **C5:** Remaining `GENERIC` items (NFS, FUSE, extra GEOM classes, SCTP) — built or finalized on omission list.
- **C6:** **The guarantee:** full `/usr/tests` matches oracle baseline minus omissions; FreeBSD builds itself on VestraBSD.

### Track G: Graphics (G1–G6 Complete — 2027-01-02)
- **G1:** Native DRM display core + UEFI firmware framebuffer (`simpledrm`) + `vt(4)` hand-over — ✎ [**`drm-core`**](lld/drm-core.md) (I). **Done (2026-12-31).**
- **G2:** Buffers (`EngineBuffer`), `linear struct FenceCompleter`, `FenceSignalCtx`, `WwMutex`, binary & timeline syncobjs, `dma-buf` (`mmap` + `SCM_RIGHTS`), `sync_file` (`SYNC_IOC_MERGE` + `kqueue`), PCI `virtio-gpu` (2D + 3D/Venus, real `controlq` + IOMMU) — ✎ [**`drm-buffers`**](lld/drm-buffers.md) (I, C). **Done (2026-12-31).**
  - **Exit test.** *Passed on 2026-12-31:* `./vb check` (39 packages, **0 new unsafe discharges**, 77.0% kernel zero-unsafe across 81,841 LOC), `./vb probe` (14/14 including `neg_sleep_in_fence` & `neg_dropped_fence_completer`), `./vb test` (`tests/host_g` + 50k fuzz, `check/` 27/27 clean & 36/36 planted bugs caught), `./vb drmtest` on `amd64` (VT-d), `arm64` (SMMUv3), and `riscv64` (`ctrlq=ok`, `ledger_rem=0`, `active_dmabufs=0`, `active_fences=0`, `cpu_copy_bytes=0`, [bring-up report](bringup/track-g1-g2-drm.md)), and [Track G1–G2 Retrospective](retrospectives/track-g1-g2-drm.md) published (Charter D17).
- **G3:** Sky1 display chain (DPU + DP TX + PHY + panel + backlight, AbyssBSD-verified Linlon-D6 1PPC timing, seamless GOP hand-over `simpledrm -> sky1_dpu`, `disp-dpu` power hold, mid-stream component detach) — ✎ [**`display-chain`**](lld/display-chain.md) (I, C). **Done (2026-12-31).**
- **G4:** Arm Mali-G720-Immortalis CSF GPU (`panthor_lib` + `drivers.panthor` + `panthor.ko`, Panthor 1.6 UAPI `0x40..0x4e`, 4-level LPAE MMU, lazy MCU boot, 50 ms idle autosuspend/resume, hang recovery, 5 s watchdog, 10 ms turns + 100 ms starvation boost) — ✎ [**`panthor`**](lld/panthor.md) (C, D). **Done (2026-12-31):** `./vb panthtest` passed on `amd64`, `arm64`, and `riscv64` ([bring-up report](bringup/track-g4-panthor.md), [G3–G4 & M8 Retrospective](retrospectives/m8-heterogeneous-proof.md)).
- **G5:** Radeon RDNA2 & Southern Islands (`radeon_lib` + `core.sysctl_reg` + `drivers.radeon` + `amdgpu.ko`, `amdgpu` 3.64.0 UAPI, Raphael + Navi 22 + FirePro D700, 4-level/2-level GPUVM, Near/Far VRAM, isolated ring hang recovery, Mode-2/Mode-1/PCI-config reset, Mac Pro 6,1 `plimit` thermal clamp) — ✎ [**`radeon`**](lld/radeon.md) (D). **Done (2027-01-02):** `./vb check` (45 packages + `check/` + 7 `.ko` modules, **0 new unsafe discharges**, **83.7%** zero-unsafe across 109,278 LOC), `tests/host_g5` (50k fuzz), `check/` 39/39 & 48/48, `./vb radtest` passed on `amd64`, `arm64`, and `riscv64`, regressions (`./vb drmtest`, `./vb panthtest`, `./vb heterotest`, `./vb modtest`) green, [bring-up report](bringup/track-g5-radeon.md) & [Track G5 Retrospective](retrospectives/track-g5-radeon.md) published (Charter D17).
- **G6:** Adreno 690 (`msm`) & SC8280XP display (`adreno_lib` + `drivers.adreno` + `msm.ko`, hardware-verified Q8B GCC/GPUCC/SMMUv2/GMU-HFI-v2/PM4/MDSS v8.1/DP-AUX/TU/widebus, `msm` 1.13.0 UAPI + `VM_BIND`, IFPC fenced doorbell, hang recovery) — ✎ [**`adreno`**](lld/adreno.md) (C). **Done (2027-01-02):** `./vb check` (46 packages + `check/` + 8 `.ko` modules, **0 new unsafe discharges**, **84.0%** zero-unsafe across 111,437 LOC), `tests/host_g6` (50k fuzz), `check/` 41/41 & 50/50, `./vb adrentest` passed on `amd64`, `arm64`, and `riscv64`, regressions (`./vb radtest`, `./vb panthtest`, `./vb drmtest`, `./vb modtest`) green, [bring-up report](bringup/track-g6-adreno.md) & [Track G6 Retrospective](retrospectives/track-g6-adreno.md) published (Charter D17).
- **G7:** NVIDIA Ada (RTX 4070) via `nvidia-nova` spec only (D15) — ✎ **`nvidia`** (D).
- **G8:** Intel Gen 9.5 (`i915`, UHD 630) ported from AbyssBSD-v2 — ✎ **`i915`** (C, P).

### Track H: Input and sound *(Complete — 2026-12-31)*
- **H1:** `/dev/input` (`evdev`) + PCI `virtio-input` (`virtio-keyboard`/`mouse`/`tablet`/`multitouch`) — ✎ [**`input`**](lld/input.md) (I, C). **Done (2026-12-31).**
- **H2:** Multi-device USB HID under xHCI (keyboards, mice, tablets, touchpads, game controllers -> `/dev/input/eventN` + `/dev/ukbd0`). **Done (2026-12-31).**
- **H3:** `/dev/dsp*`, `/dev/mixer*`, `/dev/sndstat` (integer-only `vchan` mixing, PCI `virtio-sound`, Intel HDA `hdac`, USB Audio Class `uaudio`) — ✎ [**`sound`**](lld/sound.md) (I, C, P). **Done (2026-12-31).**
- **Exit test.** *Passed on 2026-12-31:* `./vb check` (0 new unsafe discharges across 37 packages), `./vb test` (`tests/host_h` + 50k HID/UAC/HDA/PCM fuzz, `check/` 25/25 clean & 34/34 planted bugs caught), `./vb avtest` on `amd64`, `arm64`, and `riscv64` ([bring-up report](bringup/track-h-input-sound.md)), and [Track H Retrospective](retrospectives/track-h-input-sound.md) published (Charter D17).

### Track K: Native Vestra modules *(K1 Complete — 2026-12-31)*
- **K1:** Native Vestra loadable kernel modules (3-ISA ELF64 `ET_DYN` kernel linker with `ModuleHeader`, SHA-256 ABI hash, `loader.efi` preload, 5 zero-unsafe `.ko` modules, and lease-based unload) — ✎ [**`module-linking`**](lld/module-linking.md) (I, C). **Done (2026-12-31):** `./vb modtest` passed on `amd64`, `arm64`, and `riscv64` ([bring-up report](bringup/track-k-modules.md), [Track K1 Retrospective](retrospectives/track-k-modules.md)).

### Track Z: ZFS
- **Z0:** Decision study for charter D6 (feature flags, `/dev/zfs` ioctls, permissive/clean-room sources vs OpenZFS `ckpi` cost).
- **Z1:** Read-only ZFS import verified by checksums against stock pools — ✎ **`zfs-read`** (P).
- **Z2:** Read-write ZFS scrubbing clean on stock after random power cuts — ✎ **`zfs-write`** (C, D).
- **Z3:** Unmodified root-on-ZFS boot with `zfs`, `zpool`, `bectl`.
