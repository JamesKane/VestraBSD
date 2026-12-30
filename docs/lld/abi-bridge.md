# LLD: `abi-bridge`

*M0 Step 5. High-level designs: [01 Vestra discipline](../design/01-vestra.md) and [13 The FreeBSD contract](../design/13-contract.md).*

**Purpose.** Bring FreeBSD's userland contract — binary layouts, `ioctl` encodings, `errno` constants, loader metadata records, and the system call table — from `../freebsd-src` (`4ae5cb639ea4`) into **Vestra** without hand-transcribing layouts or risking silent ABI drift, despite Vestra intentionally having no C header importer (`SPEC.md` §16, `SWIFT-GAPS.md` #11).

## Two-stage verified C-to-Vestra ABI bridge

Because Vestra does not parse C headers directly, `./vb abi` establishes a mathematically pinned bridge between FreeBSD's verbatim C headers and generated `@repr(C)` Vestra packages:

1. **Stage 1 — Verbatim C ABI oracle (`packages/contract/abi/freebsd/`):**
   - `packages/contract/abi/headers.txt` lists the curated FreeBSD contract headers split into three isolated umbrellas (`CLoader`, `CNetlink`, `CFreeBSD`) to prevent macro collisions (`RTM_NEWADDR`).
   - `./vb abi` computes the header closure via Clang 23 (`clang -M` with `-nostdlibinc -D__FreeBSD__=16`, never defining `_KERNEL`) across all three FreeBSD targets (`x86_64-unknown-freebsd16.0`, `aarch64-unknown-freebsd16.0`, `riscv64-unknown-freebsd16.0`), verifies every header's licence (rejecting GPL/LGPL/CDDL/unknown), copies byte-identical headers into `packages/contract/abi/freebsd/`, and updates `IMPORTS.tsv`.
   - Evaluates exact ground-truth `sizeof`, `alignof`, and field `offsetof` values directly via Clang 23 targeting each FreeBSD ISA, plus verifies measured `ioctl` coverage against `docs/contract/{amd64,arm64,riscv64}/{ioctl,ioctl-failed}.txt`.

2. **Stage 2 — Generated Vestra packages + `comptime` layout assertions:**
   - Generates `packages/foundation/src/errno.vst`: strong `Errno` struct / constants for every positive `E*` macro in `sys/errno.h` (verified identical across all 3 ISAs; negative kernel-internal codes like `ERESTART` excluded) plus `errnoName(_ code: Int32) -> StrConst`.
   - Generates `packages/contract/abi/src/loader.vst`: `MODINFO_*`, `MODINFOMD_*`, `@repr(C)` `EfiMapHeader`, `EfiMd`, `EfiFb`, with target-accurate `comptime { assert(Type.of(T).size == ... && Type.of(T).field("...").offset == ...) }` pinned directly against Stage 1's Clang 23 oracle!
   - Generates `packages/contract/abi/src/syscalls.vst`: parsed from `../freebsd-src/sys/kern/syscalls.master`, cross-checked against `sys/sys/syscall.h` (failing on any mismatch), filtered by charter D4's FreeBSD 14 compatibility cutoff (492 active syscalls), emitting `SyscallDesc` and `syscallLookup(_ num: UInt32) -> SyscallDesc?`.
   - Generates `packages/contract/abi/src/freebsd_layouts.vst`: `@repr(C)` Vestra structs for core FreeBSD userland boundary records (`Timespec`, `Timeval`, `Stat`, `Rusage`, `Siginfo`, `Kevent`, `Dirent`, `KinfoProc` header/size, `Elf64Ehdr`, `Elf64Phdr`, `Auxinfo`, `VdsoTimehands`, etc.) with per-ISA `comptime` assertions verified on every `vestrac check --all-targets`.

## Directory layout

```text
packages/contract/abi/
├── Vestra.toml                     package `abi` (L1/L6 ABI edge, zero-unsafe pure data!)
├── headers.txt                     curated FreeBSD header list and module split
├── freebsd/                        byte-identical FreeBSD headers (recorded in IMPORTS.tsv)
└── src/
    ├── loader.vst                  generated L1 loader.efi metadata constants & @repr(C) structs
    ├── syscalls.vst                generated FreeBSD 16.0 syscall table (D4 FreeBSD 14 cutoff)
    └── freebsd_layouts.vst         generated @repr(C) boundary structs + comptime size/offset asserts

packages/foundation/src/
└── errno.vst                       generated positive FreeBSD Errno constants + errnoName()
```

Notice a Vestra bonus: because `abi.loader`, `abi.syscalls`, and `abi.freebsd_layouts` contain only `@repr(C)` structs, constants, and `comptime { assert(...) }` checks (zero raw pointer dereferences), the generated ABI definitions themselves can run under `forbid RawMemory, Mmio, Asm, Extern`!

## Drift check (`./vb abi --check`)

`./vb abi --check` regenerates in a temporary staging directory and diffs against the committed headers, `IMPORTS.tsv`, and generated `.vst` files. Any mismatch fails `./vb test`.

## Copyout padding safety

Because uninitialized struct padding leaks kernel stack/heap memory to userland, L6 never copies an arbitrary struct directly with `arch.uaccess.copyOut`. Outgoing ABI structures are serialized into a zero-initialized `AbiZero[T]` buffer (`packages/foundation/src/abi_zero.vst`) verified over `0xAA`-poisoned memory during both host tests and 3-ISA boot self-tests.

## Non-goals

- Generating every single one of FreeBSD's ~600 internal C structs in M0 (we pin the full curated C header closure & measured `ioctl` coverage in M0, and generate Vestra `@repr(C)` structs incrementally as L1/L5/L6 milestones adopt each boundary record, always checked by `comptime` assertions against the Clang 23 oracle).
- On-disk filesystem headers (UFS, GPT) belong to their `packages/lib/fs-*` packages, not `contract/abi`.
