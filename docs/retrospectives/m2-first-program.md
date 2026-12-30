# Milestone M2 Retrospective: First Program

- **Date:** 2026-12-30
- **Vestra commit:** **`b45aef0`** (authoring) → verified on **`2224998`** (`vestrac 0.5.0-phase5`, release build, including `e4fcccf` M0 fixes, `9eba882` build-in-place, and `802f4fb` M1 fixes)
- **Host environment(s):** Fedora Linux 45 `x86_64` (Swift 6.3.1 via swiftly, LLVM/Clang 23.1.8, LLD 23.1.8, QEMU 11.1.3)
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (4-CPU SMP booting unmodified FreeBSD 16.0-CURRENT `/rescue/init`, `/rescue/sh`, and dynamic `/libexec/ld-elf.so.1` + `libc.so.7` + `libsys.so.7` + `/usr/bin/{uname,grep}` under stock `loader.efi` in QEMU)
- **VestraBSD packages built:** 16 kernel packages (`platform`, `abi`, `foundation`, `lib/{mmu,mem,maps,elf,archive,signals}`, `machine`, `arch`, `core`, `services/{vfs,proc}`, `contract/syscall`, `image`), zero-unsafe stateless model checker (`check/`, 9 models / 12 planted bugs), and 3 native host unit test suites (`host_foundation`, `host_m1`, `host_m2`) — **27,483 lines of pure Vestra (+10,761 LOC in M2), 0 `.S` assembly files**
- **`vestrac audit` summary:** `unsafe-audit.tsv` locked across all 3 ISAs — **0** unsafe/asm/linkage discharges in all **12,960 LOC** (47.2% of the entire codebase) of zero-unsafe packages (`platform`, `abi`, `lib/{mmu,mem,maps,elf,archive,signals}`, `machine`, `services/{vfs,proc}`, `contract/syscall`, `check`); **594** cumulative compiler invocations logged via `VESTRAC_LOG` (+331 runs in M2, 151 total with errors including negative probe runs), **0 compiler crashes / ICEs**, **0 miscompilations**.

---

## 1. What Went Well

M2 scaled VestraBSD from an internal 4-CPU SMP core kernel (16.7k LOC) to a live Unix kernel running **unmodified FreeBSD 16.0-CURRENT userland** — both static (`/rescue/init`, `/rescue/sh`, `/rescue/sed`, `/rescue/ls`, `/rescue/cat`, `/rescue/sleep`, `/rescue/id`) and dynamically linked (`/usr/bin/uname`, `/usr/bin/grep` via `/libexec/ld-elf.so.1` + `libc.so.7` + `libsys.so.7`), plus `#!` scripts, COW `fork`/`vfork`, per-ISA `sigcode` signal frames + `sigreturn`, pipes, `tmpfs` populated from `mfs_root` tar, `devfs`, Capsicum `FdTable`, and interactive canonical/raw console TTY with backspace editing and `Ctrl-C` `SIGINT` — with **exact byte-for-byte oracle parity across all 3 ISAs (`amd64`, `arm64`, `riscv64`) and zero compiler crashes or miscompilations**:

1. **Entire L5 (VFS + Process/Exec/Signals) and L6 (FreeBSD Syscall Contract) built with ZERO unsafe:**
   Every single line of `packages/lib/{maps,elf,archive,signals}` (1,358 LOC), `packages/services/vfs` (2,140 LOC: `tmpfs`, `devfs`, pipes, console TTY line discipline, Capsicum `FdTable`), `packages/services/proc` (1,783 LOC: `ProcStage`, COW `fork`/`vfork`, static + `PT_INTERP` + `#!` `execve`, initial stack/`auxv`/`ps_strings`, signal delivery/`sigreturn`, `_exit`, `wait4`/`wait6`), and `packages/contract/syscall` (2,202 LOC: `__sysctl`/`__sysctlbyname`, `kenv`, full I/O/VFS/VM/proc/signal dispatch) compiled cleanly under **`forbid RawMemory, Mmio, Asm, Extern`**. Zero raw pointers, zero inline assembly, zero C FFI anywhere in L5 or L6 — proving Charter D1/D2's zero-unsafe upper-layer architecture scales to real Unix syscalls and ELF loading!
2. **100% pure Vestra — STILL ZERO `.S` files even with full Ring-3/EL0/U-mode entry & `.fixups` uaccess:**
   All three ISAs' user-mode syscall entries (`SYSCALL`/`SYSRETQ` with `LSTAR`/`STAR`/`FMASK`/`SWAPGS`, ARM64 `EL0` `SVC #0` + `TTBR0_EL1` + `TPIDR_EL0`, RISC-V `U-mode` `ECALL` + `sstatus.SUM` + `satp`), `.fixups`-protected `vb_arch_copy_user`, and `vb_arch_enter_user` live inside the existing audited module-level `asm` blocks in `packages/arch/src/asm_{amd64,arm64,riscv64}.vst`.
3. **16 KiB guarded kernel stacks (`guard-size = 16384`) caught real stack-frame bloat immediately:**
   Enabling M0's fixed `guard-size = 16384` (from `e4fcccf`) plus our bit-14 guard-stack check caught stack-frame blowups deterministically on both `amd64` (double fault in `execve`) and `arm64` (boot stack overflow in `runEarlyBoot` → `bootstrapUserland`) instead of silently corrupting adjacent kernel memory.
4. **Release `vestrac` (`b45aef0`) held rock-solid across 331 new M2 invocations:**
   Zero ICEs, zero segfaults, zero miscompiled userland traps or page-table walks across `amd64`, `arm64`, and `riscv64`. Single-ISA kernel compile + link + `CheckLinked` takes ~4–5s.
5. **Typed `throws(errno.Errno)` across L5/L6 eliminated errno-smuggling bugs:**
   Every VFS lookup, ELF parser, COW fork, execve loader, and syscall handler returned typed values or threw `errno.Errno`, making FreeBSD's exact error precedence (`ENOENT` vs `ENOTDIR` vs `EEXIST` vs `EISDIR` vs `ENOEXEC` vs `EFAULT` vs `ENOSYS`) explicit and impossible to accidentally confuse with negative return values.
6. **Zero-unsafe `check/` model checker grew seamlessly to 9 models / 12 planted bugs (100% detection):**
   Adding M2's three concurrency models (`VmObjSlotModel`, `VnodeLifecycleModel`, `ExitWaitModel` under weak memory) in pure zero-unsafe Vestra caught every planted bug immediately.

---

## 2. Compiler Bugs & Codegen Issues Hit (Fedora / Freestanding)

**Highlight:** M2 hit **zero compiler crashes (ICEs)** and **zero correctness miscompilations** across 27.5k LOC and 3 ISAs. However, M2 uncovered **one high-impact codegen issue** that directly affects freestanding kernels with fixed 16 KiB stacks, plus the two carried-over M1 items:

| ID | Host / Target | Phase | Summary | Minimal Repro | Workaround | Upstream Status |
|---|---|---|---|---|---|---|
| `BUG-M2-01` | All / All 3 ISAs | Codegen (`VestraLLVM` IR lowering) | **No `llvm.lifetime.start` / `llvm.lifetime.end` emitted for block-scoped local arrays/structs**, so LLVM cannot stack-slot-color mutually-exclusive `if`/`else` branches or sequential inlined calls — summing every branch's locals into one giant prologue (`dispatchSyscall` ballooned to **5,992 B**, `runEarlyBoot` to **12.2 KiB**, `vb_kernel_main` to **9.5 KiB**, overflowing 16 KiB kernel stacks!) | 10 mutually-exclusive `if n == k { var buf: [256]UInt8 = [0; 256]; use(buf) }` branches allocate `10 × 256 = 2560 B` instead of `256 B` on the stack | Extracted branch locals into separate helper functions, shrank `StringVec`, moved boot tar scratch into `SpinLock[TarPopulateScratch]`, and used indirect `fn() -> Bool` dispatch in `vb_kernel_main` (`VB-WORKAROUND-06`) | Open |
| `BUG-M1-01` | All / `vestrabsd-amd64` | Sema (`asm` checker) | Carried over from M1: numeric local label `1:` rejected even when `.att_syntax prefix` is active | `.att_syntax prefix` block with `1:` | `VB-WORKAROUND-04` **deleted** on `2224998` (`1:` restored in `asm_amd64.vst`) | **Fixed & Verified** (`802f4fb`) |
| `BUG-M1-02` | All / 3 ISAs | Audit (`vestrac audit`) | Carried over from M1: `vestrac audit --target` counts discharges in untaken `comptime if` branches | `comptime if cfg.arch == ...` audited for another target | `unsafe-audit.tsv` re-locked with exact per-ISA counts (`platform_hw.vst`: 34→6/20/10 asm; `debug.vst`: 3→1/1/1 asm) | **Fixed & Verified** (`802f4fb`) |

### Detailed codegen note: `BUG-M2-01` (Missing `llvm.lifetime.start`/`end` & stack-slot coloring)

This was by far the single most important compiler finding of M2, because freestanding kernels run on strict **16 KiB kernel stacks**:

- **Observed on `amd64`:** `dispatchSyscall` had ~20 mutually-exclusive `if n == <syscall> { var pathBuf: [256]UInt8 = [0; 256]; ... }` arms. Because every `alloca` was emitted in the entry block without `llvm.lifetime.start` / `llvm.lifetime.end` intrinsics around the `if` scope, LLVM StackColoring could not overlap any of the disjoint `pathBuf` allocations — emitting **`subq $0x1768, %rsp` (5,992 bytes)** for `dispatchSyscall` alone! Combined with `handleExecve` (4.7 KiB) + `buildExecImage` (6.1 KiB), `execve` blew through the 16 KiB guard page (`#DF`).
- **Observed on `arm64` & `riscv64`:** In whole-program LTO (`vestra.o`), LLVM inlined `parseBootInfo` + `memInit` + `buildMachineGraph` into `runEarlyBoot` (**12,192 B**, `sub sp, sp, #0x2fa0`), AND inlined `bootstrapUserland` (`vfsPopulateFromMfsRoot` + `procLaunchInit`) + `m1_selftest.runM1SelfTests` into `vb_kernel_main` (**9,536 B**, `sub sp, sp, #0x2540`) — holding **21.7 KiB** simultaneously on CPU 0's 16 KiB `boot_stack` even though `runEarlyBoot` and `bootstrapUserland` never overlap in time and `runM2Boot` / `runM1Boot` are mutually exclusive!
- **Why this matters for Vestra:** Any kernel dispatcher (`switch`/`match` or `if` chain over syscall numbers, ioctl commands, filesystem ops, or packet types) naturally declares small local buffers (`[256]UInt8`, `LogBuf`, `StatBuf`) inside disjoint arms. Emitting `llvm.lifetime.start` at lexical scope entry and `llvm.lifetime.end` at lexical scope exit (and/or at `alloca` dead points) lets LLVM's standard `StackColoring` pass overlap them automatically — cutting kernel stack frames by **5×–10×** with zero source-level contortions!
- **Bonus diagnostic idea:** A compiler flag or warning (e.g. `-Wframe-larger-than=2048` / `[build] max-frame-size`) or `@noinline` attribute would immediately flag oversized kernel stack frames at compile time instead of waiting for a runtime guard-page fault.

---

## 3. Language Friction & Ergonomics

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| `ERG-M2-01` | §5.1 / Codegen | `packages/image`, `contract/syscall`, `services/proc` | No `@noinline` attribute to prevent whole-program LTO from merging mutually-exclusive cold/boot paths (`runM2Boot` + `runM1Boot`) into a caller's stack frame (`vb_kernel_main`), forcing an indirect `StaticCell[(fn() -> Bool)?]` call to erect an inlining barrier | Medium (boot + deep syscall paths) | Add `@noinline` (or `@inline(never)`) function attribute |
| `ERG-M2-02` | §5.2, §5.7 | `services/proc/src/exec.vst`, `services/vfs/src/vnode.vst` | Passing large `Trivial` structs (`StringVec`, `TarEntry`, `BootInfo`) by value without `&` / borrow syntax vs `inout` requires care because `copy` copies the full struct on the stack (doubling stack pressure under `BUG-M2-01`), whereas read-only borrow parameters work cleanly once you avoid `copy` | Medium (kernel structs > 512 B) | Good as-is semantically; once `BUG-M2-01` lands, stack impact drops sharply; consider linting unnecessary `copy` on read-only parameters |
| `ERG-M2-03` | §11, §10 | Workspace-wide (`16` packages) | Amplified from `ERG-M1-01`: `vestrac check --all-targets` across 16 packages now takes **~50 seconds** even on release `vestrac` (3× slower than M1's 9 packages), primarily because shared upstream packages (`foundation`, `arch`, `core`, `vfs`, `proc`) are re-checked from scratch for every downstream package and large zero-initialized `[T; N]` static tables (`[256]VnodeSlot`, `[512]DirEntSlot`, `[64]ProcSlot`, `[512]VmObjSlot`) are materialized element-by-element at comptime | High (will exceed 2+ min in M3/M4 without caching) | (1) Represent uniform `[v; N]` repeat literals symbolically in comptime/MIR; (2) cache checked dependency packages across workspace `vestrac check` runs |
| `ERG-M2-04` | §8.2, §12 | `core/src/mem_vmobj.vst`, `core/src/mem_vmspace.vst` | Continuing from `ERG-M1-03`: static tables in `core` (`gVmObjs`, `gVmSpaces`) still require `StaticCell` + `with RawMemory` wrappers while L5 services (`gVfs`, `gFiles`, `gProcs`, `gPipes`) proved `sync.SpinLock[BigTable]` works cleanly with **zero unsafe** — we can migrate `core` tables to `SpinLock` or `Mutex` once large-struct comptime repeat literals (`ERG-M2-03`) are faster | Medium (reduces `core` audit surface) | Symbolic `[v; N]` + ergonomic `SpinLock` element accessors |
| `ERG-M2-05` | §13.2 | `packages/lib/{maps,elf,archive,signals}`, `packages/contract/syscall` | Continuing from `ERG-M1-05`: single-segment package names forced `contract_syscall` instead of `contract.syscall` and `maps`/`elf`/`archive`/`signals` instead of `lib.*` | Low (naming hygiene) | Optional dotted package namespaces in `Vestra.toml` post-freeze |

---

## 4. Diagnostics, Stdlib & Tooling Feedback

- **Refusal log (`VESTRAC_LOG` / `./vb retro log`):** **594** cumulative runs across M0+M1+M2 (+331 runs in M2), 151 total with errors (including automated negative compiler probe runs). Zero crashes, zero hangs, zero internal compiler errors.
  - Most helpful real catches during M2 authoring:
    - `[use-after-move] cannot move out of dynamically indexed element of bi` — caught an accidental copy/move of `BootInfo` out of a `Span`.
    - `[type-mismatch] cannot call non-comptime function empty from a comptime context` — caught missing `comptime` on `BootInfo.empty()` immediately.
    - `[forbidden-capability]` in L5/L6 — enforced our zero-unsafe contract automatically whenever an accidental `Ptr` or `Extern` slipped into a draft.
    - `[unreachable] no error is left for this catch` — caught dead `catch` blocks when a helper stopped throwing.
- **Check & build performance:**
  - Single-ISA `vestrac build` (compiling all 16 packages into one `vestra.o` + `ld.lld` + `CheckLinked`): **~4–5 seconds** on release `vestrac` `b45aef0` — fast and pleasant!
  - Full `./vb check` (`vestrac check --all-targets` × 16 packages + `vestrac audit` × 3 ISAs): **~50 seconds** (noticeable because `./vb boot`, `./vb compare`, `./vb interactive`, and `./vb test` each run `cmd_check`). Adding workspace-level package check caching (`ERG-M2-03`) would easily cut this to < 10 seconds.

---

## 5. Active Workarounds Carried Forward

| Workaround ID | Location(s) | Reason | Removal Trigger |
|---|---|---|---|
| `VB-WORKAROUND-05` | `packages/lib/{mmu,mem,maps,elf,archive,signals}/Vestra.toml`, `packages/contract/syscall/Vestra.toml` | `ERG-M1-05` / `ERG-M2-05`: single-segment package names | Optional dotted package namespaces in `Vestra.toml` |
| `VB-WORKAROUND-06` | `packages/image/src/main.vst` (`gPostSmpStage`), `packages/services/vfs/src/vnode.vst` (`gTarScratch`), `packages/contract/syscall/src/io_ops.vst` | `BUG-M2-01` & `ERG-M2-01`: missing `llvm.lifetime.start`/`end` & no `@noinline` caused 6–12 KiB stack frames to overflow 16 KiB kernel stacks | Emit `llvm.lifetime.start`/`end` for lexical-scope `alloca`s in `VestraLLVM` and/or add `@noinline` |

*(Deleted on `2224998`: `VB-WORKAROUND-04` removed after `802f4fb` fixed AT&T `1:` local labels in `packages/arch/src/asm_amd64.vst`.)*

---

## 6. Prioritized Recommendations for the Vestra Team

### P0 — Compiler bugs / target blockers
- **Zero P0 blockers!** Release `vestrac b45aef0` compiled 27,483 LOC across 16 packages and 3 freestanding ISAs with zero ICEs and zero miscompilations, running live FreeBSD 16.0-CURRENT userland (`ld-elf.so.1`, `libc.so.7`, `/rescue/init`, `/rescue/sh`) cleanly.

### P1 — High-impact codegen, tooling & build performance (no spec freeze impact)
1. **Emit `llvm.lifetime.start` / `llvm.lifetime.end` for lexical-scope locals (`BUG-M2-01`):** Top recommendation from M2! Directly unlocks LLVM `StackColoring` for `if`/`match` branch buffers and inlined calls, cutting kernel stack usage by 5×–10× and eliminating guard-page stack overflows on 16 KiB kernel stacks.
2. **Workspace-level checked-package caching & symbolic `[v; N]` repeat literals (`ERG-M2-03`):** Cutting `./vb check` from ~50s back down to < 10s will keep the M3/M4 edit-compile-test loop snappy as we cross 25+ packages and 50k+ LOC.
3. ~~Prune untaken `comptime if` branches in `vestrac audit --target` (`BUG-M1-02`)~~ — **Fixed & verified in `802f4fb` (`2224998`)!**
4. ~~Skip x86-64 Intel-syntax `1:` label check under `.att_syntax prefix` (`BUG-M1-01`)~~ — **Fixed & verified in `802f4fb` (`2224998`)!**

### P2 — Language / Spec RFD candidates (for post-freeze review)
1. **`@noinline` / `@inline(never)` attribute (`ERG-M2-01`)** and optional max-frame-size warning for freestanding kernels.
2. **Raw string literals (`r"""..."""`) for `asm` blocks (`ERG-M1-02`).**
3. **Dotted package namespaces (`name = "lib.maps"`, `ERG-M1-05` / `ERG-M2-05`).**
