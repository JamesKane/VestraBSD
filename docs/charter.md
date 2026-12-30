# Charter

*Draft of 2026-12-30. VestraBSD is a green-field FreeBSD modernization in Vestra, running in parallel with ModernBSD along the same architectural roadmap.*

## Mission

Build a kernel that runs FreeBSD's unmodified userland on modern 64-bit UEFI machines, written in **Vestra**, with an internal design that fits those machines — while serving as the flagship production operating-system workload validating the Vestra language and `vestrac` compiler.

## Goals

1. **Architecture by construction, enforced by Vestra's type and capability system.** Kernel state is modeled with algebraic enums, affine and `linear` ownership, `nonescaping` views, explicit `using`/`with` capability rows, and rank-2 `[Brand]` device handles. Illegal state transitions, use-after-move, leaked DMA loans, unretired fences, missing locks, sleeping in interrupt/spinlock/fence-signalling contexts, and unpowered register accesses are **hard compile errors in the language itself** — no bolt-on static analyzers or comment conventions required.
2. **No legacy.** Three 64-bit ISAs, UEFI boot, and no code for machines outside that set.
3. **Heterogeneous compute and power first.** CPU clusters, GPUs, NPUs, DSPs, video, and display engines are all *engines*. Each has a power island, a view of memory, a performance domain, and a queue discipline. FreeBSD has little here to be compatible with, so this is where the design is freest.
4. **Zero-unsafe drivers and upper layers enforced by `forbid`.** Unsafe power in Vestra is split into four granular capabilities (`RawMemory`, `Mmio`, `Asm`, `Extern`). Every package and module in L2 (`machine`), L4 (`drivers`), L5 (`services`), and non-ABI L6 (`contract.syscall`, `contract.sysctl`, `contract.devfs`) declares `forbid RawMemory, Mmio, Asm, Extern`. Every discharge in L0/L1/L3/L6-ABI carries a mandatory `// Safety:` comment and is audited automatically by `vestrac audit --unsafe --capabilities --asm --linkage --stack`.
5. **Tight co-evolution with the Vestra language team.** VestraBSD exercises bare-metal freestanding codegen, multi-package builds, `@nofp`, `@nopanic`, `linear` tables, `nonescaping` views, `comptime` reflection, and C ABI boundaries at real kernel scale. Every milestone ends with a written **Milestone Retrospective** ([retrospectives/](retrospectives/README.md)) capturing what went well, compiler bugs encountered, workarounds, and concrete language/tooling feedback.

## The one constraint

**Userland gets the same guarantees as from a stock kernel.** To make that testable:

> For a pinned revision of FreeBSD and its `GENERIC` kernel on each ISA, any program that works on the stock kernel works on VestraBSD on the same machine, running the userland built from that same revision.

The pinned revision is `main` at `4ae5cb639ea4` (16.0-CURRENT, `__FreeBSD_version` 1600033) until 16.0 is released, or until a bug that blocks us is fixed by a later upstream commit (D1). Keeping the exact same revision as ModernBSD allows direct three-way comparisons: **Stock FreeBSD ↔ ModernBSD (C23) ↔ VestraBSD (Vestra)**.

Three consequences:

- **A feature may be left out only if a stock kernel can be configured without it.** Every omission is a line in our reference configuration, `GENERIC` minus a published list. The list starts in [What we remove](#what-we-remove).
- **The internal kernel interface is ours to change.** FreeBSD keeps its in-kernel interface (KPI) stable only within a stable branch, and only for modules. We run no stock `.ko` file, so we keep none of FreeBSD's legacy KPI ([15](design/15-modules.md)).
- **FreeBSD's userland is closer to its kernel than an ordinary program is.** `ps`, `netstat`, `ifconfig`, `gpart`, and `devinfo` read structures through `sysctl` and `ioctl` whose layouts change between releases. So the userland, reference kernel, imported C ABI oracle headers, generated Vestra ABI bindings, and recorded baselines always move together.

[Design 13](design/13-contract.md) defines what counts as the contract.

### When stock FreeBSD is wrong

A fault found in FreeBSD goes into `../freebsd-bugs`, with how we know. Then one of two things applies:

- if programs depend on the faulty behaviour, it is contract, and we match it;
- otherwise we do the right thing, and the difference is recorded beside the test that shows it.

Reporting a bug to FreeBSD is the owner's decision, bug by bug.

## Supported machines

All of these must be true:

- **ISA:** x86-64, ARM64 (ARMv8.2 or later), or RV64GC with an MMU. Exact baselines are D10.
- **Boot:** UEFI, through FreeBSD's own `loader.efi` (D2). U-Boot's EFI loader counts as UEFI.
- **Description:** ACPI or a devicetree, as the loader passes them. Where firmware's description is wrong, a correction is data ([03](design/03-machine-graph.md)).

### Target boards

Identical to ModernBSD so hardware bring-up notebooks, firmware observations, and interleaved benchmarks compare apples-to-apples across C23 and Vestra. A board is a candidate until a milestone names it. Where no permissive source describes a board's hardware, clean-room specs in `../chinese-wall/specs` are used.

| Board | ISA | Engines beside the CPU | What makes it hard |
|---|---|---|---|
| X870E desktop | x86-64 | Integrated Radeon, RTX 4070 (Ada) | Two GPUs; USB4 tunnels; the NVIDIA card waits on Nova (D15) |
| B650E desktop (Ryzen 7 9700X) | x86-64 | Integrated Radeon, RTX 5070 Ti (Blackwell) | Development machine; target only near roadmap completion. Blackwell firmware boot differs from Ada |
| Z690 build server (Core i7-12700KF) | x86-64 | Radeon RX 6700 XT (RDNA2) | Hybrid P/E cores, VT-d, I225-V Ethernet; shared host (boot from USB only) |
| Dell OptiPlex 3060 Micro (Core i3-8100T) | x86-64 | Intel UHD 630 | Plain four-core baseline, 8 GiB RAM, SATA in RAID mode, shared memory GPU |
| Mac Pro 6,1 | x86-64 | 2 × FirePro D700 | CPU and both GPUs share one heatsink and one fan |
| Orange Pi 6 Plus (CIX Sky1) | ARM64 | Mali-G720, Zhouyi NPU, Linlon VPU, display units, audio DSP | Power and clocks behind SCMI; five engine types on one heat budget |
| Radxa Dragon Q8B (Qualcomm SC8280XP) | ARM64 | Adreno 690, Hexagon CDSP, Iris VPU, MDSS | Power management behind RPMh and firmware services |
| Banana Pi BPI-SM10 (SpacemiT K3) | RV64 | GPU, VPU, AI harts | Asymmetric harts |
| Orange Pi RV2 (SpacemiT K1) | RV64 | GPU, VPU | No IOMMU |
| VisionFive 2 (JH7110) | RV64 | GPU, video codecs | No IOMMU, no cache-management instructions |

QEMU's `q35`, `virt` (ARM64), and `virt` (RV64), each with EDK2 firmware, are permanent targets.

FreeBSD already has drivers for parts of these boards (`sys/riscv/spacemit`, `sys/riscv/starfive`, `std.qcom` on arm64). They are read first, before any spec.

## What we remove

| Removed | Seen by userland? | Covered by |
|---|---|---|
| The i386, armv7, and powerpc ports | No | Different machines |
| BIOS boot, ISA and its hints, legacy PIC/PIT as primary path | No | Different machines |
| 32-bit programs (`COMPAT_FREEBSD32`) | **Yes: 32-bit binaries do not run** | Reference configuration; D3 |
| System calls kept only for binaries older than FreeBSD 14 (`COMPAT_FREEBSD4`–`13`) | **Yes: such binaries do not run** | Reference configuration; D4 |
| `/dev/kmem`, `/dev/mem` as a view of kernel structures, and `kvm(3)` on a live kernel | **Yes: `ps -M`, `kgdb` on live kernel** | D8. Default `sysctl` path works |
| Loading stock FreeBSD `.ko` binaries | **Yes, not through tools:** `kldload pf` loads our module | [15](design/15-modules.md) |
| Separate clock, regulator, reset, and CPU-frequency frameworks | No | Replaced by [04](design/04-power.md) |
| Probe order tuned by pass numbers (`BUS_PASS_*`) | No | Replaced by [03](design/03-machine-graph.md) |
| Second scheduler (`SCHED_4BSD`), Xen/Hyper-V guest support, legacy subsystems listed as measured | Some | Reference configuration |

"Legacy" means code for absent hardware or a superseded internal framework. A system call that a current program still makes is not legacy. It is contract.

## Principles

1. **State is a type.** Exhaustive algebraic `enum`s, typestate `unique`/`linear` structs, and `private`-field constructors replace flag words and runtime tag assertions.
2. **Parse at the edge.** Bytes from userland, firmware, disks, networks, and devices enter as `Span[UInt8]` and become validated typed values once via `loadAs[T]` / `Str.from(utf8:)` / `E.from(raw:)`, with zero `RawMemory`.
3. **The graph is data.** Dependencies between hardware blocks are declared and resolved in flat tables before drivers start, not discovered by attach order.
4. **No register access without power.** A driver cannot read or write a register unless it holds a `nonescaping struct LiveRegs` bounded by an active `linear struct PowerHold` (or `Lease`), making unpowered or post-release register access a compile error.
5. **Every ending is designed.** Detach, unplug, a hung device, and a revoked descriptor end in one ten-step lease order, written once. Every grant is tracked, and every DMA loan or fence completer is `linear`.
6. **Firmware is a peer, not an oracle.** Its tables can be wrong and its replies can be malformed. Corrections are data, listed in one place.
7. **Authority is explicit; unsafe is forbidden by default.** Every function's `using` row states what it needs from its caller; every `with` block states what it discharges. L2, L4, L5, and non-ABI L6 declare `forbid RawMemory, Mmio, Asm, Extern`.
8. **Pure Vestra everywhere, assembly only where the ISA requires it.** `comptime if cfg.arch == ...` and `@when` replace `#ifdef` without branch rot. Every `.S` file or module-level `asm` block explains why Vestra cannot express it.
9. **Read FreeBSD before replacing it.** Odd-looking code often records a hardware fact or a promise to userland. We change the structure and keep the knowledge, with its authors' names.
10. **One mechanism per job — and report every language gap.** Never paper over a `vestrac` bug silently. Log every compiler bug, workaround, and ergonomic sharp edge in the active milestone retrospective for the Vestra language team.

## Not goals

- A microkernel. Drivers share the kernel's address space; Vestra's closed modules, `Vestra.toml` dependency DAG, `forbid` capability bans, affine/linear ownership, and `nonescaping` views enforce boundaries at compile time with zero IPC overhead.
- A stable binary KPI for stock FreeBSD modules.
- Linux binary compatibility (Linuxulator), at least until the FreeBSD contract holds.
- A Darwin/macOS compatibility contract or a custom desktop environment (D16 — out of scope). FreeBSD's packaged compositors and Xorg run over `/dev/dri` as part of the FreeBSD userland contract.
- Upstreaming to FreeBSD. Bug reports are separate.
- Every FreeBSD driver. We support the target boards and standard buses.

## Licence and provenance

- **New code is BSD-2-Clause.** Each new file carries `SPDX-License-Identifier: BSD-2-Clause` and its copyright line.
- **A file derived from FreeBSD or ModernBSD keeps its authors.** A Vestra file translated from or closely following a FreeBSD source keeps that file's copyright lines and licence text in its header, adds ours, and names the source path and commit.
- **`IMPORTS.tsv` records every derived or copied file:** its path here, source path, commit, and licence. Imported FreeBSD C ABI oracle headers stay byte-identical so a diff against `../freebsd-src` shows nothing.
- **Not everything in a BSD tree is BSD.** `sys/contrib`, `sys/cddl`, `sys/gnu`, `sys/dts`, and `contrib` hold CDDL, GPL, dual, and other licences. Check each file's header before reading it.
  - **GPL and LGPL code is never read and never imported.** That includes any GPL/LGPL tree beside this one. If such a file has been read, report it before writing more code.
  - **MIT-licensed graphics sources** (DRM UAPI headers, libdrm, Mesa, MIT kernel driver files) may be read and used file by file with their SPDX tags preserved.
  - **`../ModernBSD` and `../AbyssBSD-v2` are BSD-2-Clause, by the same owner.** Their designs and permissive code may be ported with attribution.
  - **CDDL code** (OpenZFS, DTrace) is never mixed into a BSD-licensed file, and a BSD-licensed file is never translated from it. Until D6 is settled, treat OpenZFS sources as not to be read.
- **Clean room.** For hardware without permissive sources, read `../chinese-wall/specs` only. Order of sources: FreeBSD's BSD drivers, other permissive code, public specs, then clean-room specs.
- **Firmware blobs** keep their own licences and are loaded from the root filesystem, never committed.

## Decisions

Decisions aligned with ModernBSD are carried forward; Vestra-specific decisions are marked accordingly.

| # | Proposal | Alternative |
|---|---|---|
| D1 | **Settled.** Reference is FreeBSD `main` at `4ae5cb639ea4`, with `GENERIC` on each ISA. Moves forward early only for a blocking upstream fix, otherwise at 16.0-RELEASE and planned steps | Follow 15-STABLE |
| D2 | **Settled.** Booted by FreeBSD's unmodified `loader.efi`, reading its metadata. Replacing `/boot/kernel` boots VestraBSD on an existing FreeBSD install | Custom UEFI bootloader |
| D3 | **Settled.** No 32-bit FreeBSD programs (`COMPAT_FREEBSD32`) on any ISA | Keep 32-bit compatibility on x86-64/ARM64 |
| D4 | **Settled.** Keep compatibility syscalls back to FreeBSD 14; drop FreeBSD 4–13 | Keep all `GENERIC` compat syscalls |
| D5 | **Settled (2026-12-30).** Implementation language is **Vestra** (`../../lang/Vestra`, `SPEC.md` + `vestrac` LLVM 23 backend), with `[build] nofp = true`, closed `Vestra.toml` packages, and `forbid RawMemory, Mmio, Asm, Extern` on L2, L4, L5, and non-ABI L6. Clang 23 + `ld.lld` is used only for L1 `.S` assembly objects, the C ABI layout oracle, and host fuzzing harnesses | C23 (covered by ModernBSD) or Rust/Swift |
| D6 | **First half settled.** UFS2 is the first persistent root filesystem (M3–M6). ZFS direction (native clean-room Vestra ZFS vs OpenZFS C module under CDDL) remains deferred to Track Z0 | OpenZFS as a foreign C module immediately |
| D7 | **Settled.** Native Vestra ACPI table and AML interpreter in L2 (`lib.aml`), `forbid RawMemory, Mmio, Asm, Extern`, fuzzed and verified on live UEFI DSDT/SSDT tables | Link ACPICA directly via `Extern` |
| D8 | **Settled.** Crash dumps use our own structured format with our own reader (`./vb dump`); `kvm(3)` on a live kernel is not supported | FreeBSD minidump format |
| D9 | **Settled.** DTrace and `bhyve` kernel support come after the contract holds on real hardware, with hooks designed in from the start | Omit permanently or build early |
| D10 | **Settled.** ISA baselines: x86-64 Ivy Bridge (Mac Pro 6,1); ARM64 ARMv8.2 (shared by Sky1 and SC8280XP); RV64GC with RVA22 detected at runtime | Higher baselines dropping older target boards |
| D11 | **Settled.** Graphics userland is unmodified libdrm and Mesa over `/dev/dri` with FreeBSD's ioctl encoding and discovery | Custom graphics userspace interface |
| D12 | **Settled.** Performance bar: within ~5% of stock FreeBSD on micro-benchmarks and ~1% on broad benchmarks (and tracked directly against ModernBSD), measured interleaved from M6 (`./vb bench`) and enforced from M7 | Set bar after M6 measurements |
| D13 | **Proposed (2026-12-30).** Front-door CLI (`./vb`), ABI generator, and stateless model checker (`check/`) are written in **Vestra** where `vestrac` host execution supports the platform (with minimal C23/Python shims only where blocked by open `vestrac` Linux host execution bugs, tracked in retrospectives and retired once Linux `vestrac` is verified) | Write all host tooling in C23 permanently |
| D14 | **Proposed.** Native Vestra DRM core and GPU drivers (following AbyssBSD-v2 / ModernBSD), no LinuxKPI, no `drm-kmod`, `forbid RawMemory, Mmio, Asm, Extern` in drivers | LinuxKPI + `drm-kmod` |
| D15 | **Proposed.** Native NVIDIA driver written solely from `../chinese-wall/specs/nvidia-nova` | NVIDIA binary/foreign kernel modules |
| D16 | **Settled: Out of scope.** No Darwin/macOS compatibility contract and no custom desktop project; VestraBSD focuses exclusively on FreeBSD modernization | Add a second Darwin contract and custom desktop |
| D17 | **Settled (2026-12-30).** **Mandatory Milestone Retrospectives.** No milestone is considered complete until its retrospective (`docs/retrospectives/m<N>-*.md`) is committed, documenting compiler bugs, workarounds, language wins, and ergonomic feedback for the Vestra team | Ad-hoc bug reports without milestone summaries |

## Milestones

The [roadmap](roadmap.md) lists all milestones, parallel tracks, due dates for open decisions, just-in-time low-level designs (LLDs), and retrospective gates.

## Main risks

| Risk | Response |
|---|---|
| **`vestrac` compiler immaturity & host bugs** (remaining bugs on macOS host; Linux host execution not yet validated; `x86_64` freestanding unbooted) | Start M0 with a full compiler-probe suite + 3-ISA `loader.efi` experiment; keep clean minimal repros for every bug; record every workaround and compiler finding in milestone retrospectives; cross-validate against ModernBSD's working C23 oracle |
| **No C header importer in Vestra** (`SPEC.md` §16, `SWIFT-GAPS.md` #11) | Pin verbatim FreeBSD headers in `contract/abi/freebsd/` as a Clang 23 FreeBSD-target layout oracle, generate `@repr(C)` Vestra bindings with `comptime { assert(Type.of(T).size == ... && offset == ...) }` on every struct and field ([13](design/13-contract.md)) |
| **Dynamic linking not yet implemented in `vestrac`** (`SPEC.md` §13.1/§13.4) | M0–M4 link the kernel as one static freestanding `program` image (`entry = "_start"`); Track K aligns with Vestra `loadable` images or a minimal ELF64 C-ABI module entry until `vestrac` lands §13.4 ([15](design/15-modules.md)) |
| **Language feature freeze vs real OS ergonomics** (e.g., no heap containers of `nonescaping` views; `@nopanic` on abstract types requires `Trivial`; repeat literals of non-copyable types capped at 1024 in current compiler) | Use idiomatic Vestra patterns (index-based tables, `Store[T]` protocol abstraction, `RawCell` inside `static` tables) and capture genuine pain points with quantitative evidence in retrospectives for post-freeze RFDs |
| **The FreeBSD contract is far larger than syscalls** (`sysctl`, `ioctl`, `devfs`, routing messages, `kinfo_*`) | Reuse ModernBSD's measured contract baselines (`./vb measure`); differential testing against stock FreeBSD from M2; zero silent stubs ([13](design/13-contract.md), [14](design/14-verification.md)) |
| **ZFS is huge either way** | Decide from Z0 measurements; UFS2 carries M3–M6; read-only first, write only after power-cut round trips |
| **Draft hardware specs and closed firmware** | Machine-graph corrections table; shared hardware-in-the-loop board notebooks |
| **Native GPU drivers are large** | One GPU at a time (firmware fb → virtio-gpu → Sky1 display → Mali → Radeon); core absorbs shared code |
