# Milestone M1 Retrospective: Core Kernel

- **Date:** 2026-12-30
- **Vestra commit:** `9db651b2146b` (authoring) → verified on **`b45aef0`** (`vestrac 0.5.0-phase5`, release build, including `e4fcccf` M0 fixes and `9eba882` build-in-place)
- **Host environment(s):** Fedora Linux 45 `x86_64` (Swift 6.3.1 via swiftly, LLVM/Clang 23.1.8, LLD 23.1.8, QEMU 11.1.3)
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (4-CPU SMP booted under unmodified FreeBSD 16.0-CURRENT `loader.efi` in QEMU)
- **VestraBSD packages built:** 9 kernel packages (`platform`, `abi`, `foundation`, `lib/mmu`, `lib/mem`, `machine`, `arch`, `core`, `image`), zero-unsafe stateless model checker (`check/`), and host test suites (`host_foundation`, `host_m1`) — **16,722 lines of pure Vestra, 0 `.S` assembly files**
- **`vestrac audit` summary:** `unsafe-audit.tsv` locked across all 3 ISAs — **0** unsafe/asm/linkage discharges in all 5,327 LOC of zero-unsafe packages (`platform`, `abi`, `lib/mmu`, `lib/mem`, `machine`, `check`); 263 total compiler invocations logged via `VESTRAC_LOG` (84 with errors, **0 compiler crashes / ICEs**, **0 miscompilations**).

---

## 1. What Went Well

M1 scaled VestraBSD from a 1,500-line M0 bring-up stub to a full 4-CPU SMP core kernel across three ISAs — traps, W^X page tables, direct map, frame allocator, buddy allocator, UMA-style slab zones, cross-CPU TLB shootdown, ACPI 2.0 + FDT v17 machine graph, LAPIC/GICv3/PLIC, HPET/ARM-Timer/SBI-Timer, preemptive scheduler with priority inheritance, WITNESS lock-rank checker, structured crash dumps (`VBDMP001` + `./vb dump`), and a stateless model checker — **without hitting a single compiler crash or miscompilation**:

1. **Zero-unsafe architectural boundaries held cleanly at 5,327 LOC:**
   Every byte of 3-ISA PTE encoding/decoding (`packages/lib/mmu`, 370 LOC), EFI memory map cleaning, buddy allocation, and generic page-table walking (`packages/lib/mem`, 697 LOC), ACPI 2.0 + FDT v17 parsing, phandle/cycle/overlap graph resolution, and board quirks (`packages/machine`, 2,463 LOC), and the stateless model checker (`check/`, 891 LOC) compiled under `forbid RawMemory, Mmio, Asm, Extern` with zero unsafe escapes.
2. **100% pure Vestra — ZERO `.S` files even for full M1 low-level architecture support:**
   All three architectures' trap/exception vector tables (including bit-14 kernel stack overflow detection), callee-saved context switches, `.fixups` fault-safe memory probing (`vb_arch_probe_read64`), ARM64 break-before-make `TTBR1_EL1` switching, and real-mode SIPI / PSCI / SBI-HSM secondary CPU bring-up trampolines live cleanly inside audited Vestra module-level `asm` (`packages/arch/src/asm_{amd64,arm64,riscv64}.vst`).
3. **Compile-time `Sleepable` capability checking in the live scheduler:**
   `capability struct Sleepable` + function-pointer capability rows (`fn(UInt64) using Sleepable -> Unit`) worked directly inside `Thread.entry`, statically enforcing that `waitSleep`, `sleepMs`, and `SleepLock.lock` can only be called in sleepable kernel thread context and never from interrupt handlers or spinlock critical sections.
4. **Protocol-based abstraction with `inout func` worked seamlessly across kernel and host tests:**
   `protocol PtOps` (`readPte`, `inout func writePte`, `inout func allocZeroedTable`) allowed the exact same zero-unsafe `memlib.walker` (`ptMap`, `ptUnmap`, `ptLookup` including 2 MiB leaf splitting) to run in-kernel over `KernelPtOps` and on the Linux host over an in-memory `MockPtOps` across all 3 ISA layouts.
5. **Explicit `copy` for >64-byte `Trivial` values & strict `inout` rules prevented silent bugs:**
   Forcing explicit `copy` for large `Trivial` structs (`WorldState`, `BootMem`, `Graph`, `TrapFrame`) made every expensive copy visible in `check/src/engine.vst` and `core`, while strict `inout` enforcement prevented accidental value copies when mutating scheduler/frame state.
6. **Automatic bounds checking caught real test bugs immediately:**
   During `tests/host_m1` authoring, `FdtBuilder.strBuf` overflowed 256 bytes and failed deterministically with `panic at host_m1/src/main.vst:518` instead of corrupting stack memory.
7. **Zero-unsafe Vestra stateless model checker (`check/`):**
   Writing the 6-model concurrency checker (TLB shootdown, `SleepLock` PI, sleep/wakeup, frame CAS, per-CPU magazine, guard stack cache — 9/9 planted bugs caught) in pure zero-unsafe Vestra gave us a fast native host binary with zero C/Python FFI.

---

## 2. Compiler Bugs Hit (Fedora / Freestanding)

**Highlight:** M1 introduced **zero** new compiler crashes (ICEs), zero miscompilations, and zero LLVM backend failures across 4-CPU SMP kernels on `amd64`, `arm64`, and `riscv64`. The two issues below are low-severity frontend/audit inaccuracies:

| ID | Host / Target | Phase | Summary | Minimal Repro | Workaround | Upstream Status |
|---|---|---|---|---|---|---|
| `BUG-M1-01` | All / `vestrabsd-amd64` | Sema (`asm` checker) | `vestrac` rejects numeric local label `1:` (`1f`/`1b`) on `x86_64` as ambiguous with Intel-syntax binary literals **even when `.att_syntax prefix` is explicitly active** inside module-level `asm` | Module-level `asm` starting with `.att_syntax prefix` containing `1:` / `jmp 1b` | Renumbered local labels to `3:`/`4:` (deleted on `2224998`) | **Fixed & Verified** (`802f4fb`) |
| `BUG-M1-02` | All / 3 ISAs | Audit (`vestrac audit`) | Amplified from `ERG-M0-03`: `vestrac audit --target <T>` counts `with` and `asm` blocks inside **untaken** `comptime if cfg.arch == ...` branches, inflating per-ISA audit counts (e.g., `platform_hw.vst` reports `34 asm / 44 unsafe` on all 3 ISAs instead of ~11 per ISA) | `comptime if cfg.arch == .x86_64 { with Asm { ... } }` audited with `--target vestrabsd-arm64` | Accepted identical per-ISA counts (re-locked exact per-ISA counts on `2224998`) | **Fixed & Verified** (`802f4fb`) |

### Detailed bug notes

#### `BUG-M1-01`: x86-64 Intel-syntax `1:` label diagnostic ignores `.att_syntax prefix`
- **Expected (`SPEC.md` §12.3):** Catching `1:` / `1b` ambiguity under Intel syntax is a great safeguard! However, when a module-level `asm` block explicitly switches to `.att_syntax prefix` (standard GNU GAS syntax for multi-line trap stubs and real-mode trampolines), `1b` / `1f` is unambiguous and valid.
- **Observed:** `[type-mismatch] on x86_64 the label '1:' reads as a binary number where it is used: write ... (§12.3)`.
- **Workaround:** Used `3:` / `4:` local labels in `packages/arch/src/asm_amd64.vst`.

#### `BUG-M1-02`: `vestrac audit --target` does not prune inactive `comptime if` branches
- **Expected:** `vestrac audit --unsafe --asm --target vestrabsd-arm64` should report only the discharges active for `vestrabsd-arm64`, matching how `@when(cfg.arch == ...)` is already filtered (where `asm_amd64.vst` reports 1 block only for `amd64`).
- **Observed:** In `unsafe-audit.tsv`, `packages/arch/src/platform_hw.vst` reports `34 asm` and `44 unsafe` identically for `amd64`, `arm64`, and `riscv64`, and `packages/core/src/debug.vst` reports `3 asm` identically for all 3 ISAs (1 active per ISA).

---

## 3. Language Friction & Ergonomics

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| `ERG-M1-01` | §11, §10 | `core.mem_kspace`, `core.exec_sched` | Large zero-initialized static buffers (`static gBootPtPool: StaticCell[[1048576]UInt8] = ...([0; 1048576])`, `[8192]BuddyNode`, `[128]Thread`) require explicit repeat literals evaluated at comptime across all 6 target configs, noticeably slowing `vestrac check --all-targets` (~75s across 9 packages on debug `vestrac`) | High (grows in M2/M3 with page caches, vnodes, buffers) | Represent uniform repeat literals (`[v; N]`) symbolically/lazily in comptime/MIR instead of materializing N elements, and/or provide a `ZeroInit` / `.bss` static initializer |
| `ERG-M1-02` | §3.4, §12.3 | `arch/src/asm_*.vst` | Triple-quoted strings `"""..."""` inside module-level `asm` interpret `\` escapes, so GNU `.macro` arguments (`\num`, `\from_el0`, `\vec`, `\irq`) fail with `unknown escape sequence` unless double-escaped (`\\num`, `\\from_el0`) | Medium (every arch trap macro) | Support raw string literals (`r"""..."""` or `#"""..."""#`) for `asm` blocks |
| `ERG-M1-03` | §8.2, §12 | `core/src/exec_sched.vst` (73 `with RawMemory` sites) | Mutating an element of a lock-protected `static` table (`StaticCell[[128]Thread]`) currently requires `with RawMemory { var v = MutSpan.raw(gThreads.ptr().cast[Thread]().offset(by: i), count: 1); ... }` on every access, inflating `core`'s unsafe count even when the access is bounds-checked and lock-held | High (73 of 134 `core` unsafe discharges) | Add ergonomic safe `SpinLock[[N]T]` / `withElement(at:)` helpers in `foundation.sync`, and consider safe synchronized `static` interior-mutability primitives in `std` |
| `ERG-M1-04` | §5.7 | `arch/src/trap.vst` | Writing `let _ = tf` to silence an unused-parameter warning on `tf: inout TrapFrame` triggers `[move-out-of-borrow] cannot move out of inout parameter` (because `let _` moves the value) | Low (one-time surprise) | Either treat `let _ = x` on `inout` as a borrow-discard, or document `_` parameter naming / add a hint in the diagnostic |
| `ERG-M1-05` | §13.2 | `packages/lib/{mmu,mem}` | Module names must begin with the package name (`§13.2`), and package names are single identifiers — so sibling packages under `packages/lib/` cannot share the `lib.*` module prefix (`lib.mmu`, `lib.mem`) and instead used top-level package names `mmu` and `memlib` | Low (naming hygiene) | Allow dotted package names (`name = "lib.mem"`) or explicit namespace prefixes in `Vestra.toml` post-freeze |

---

## 4. Diagnostics, Stdlib & Tooling Feedback

- **Refusal log (`VESTRAC_LOG` / `./vb retro log`):** 263 runs total across M0+M1, 84 with errors. Top categories were genuine type/safety catches:
  - Missing `// Safety:` comment (10 runs / 12 occurrences)
  - Type mismatches (9 runs / 22 occurrences)
  - Use-after-move / move-out-of-borrow on >64-byte structs (13 runs / 31 occurrences)
  - `@nopanic` trapping operators (6 runs / 13 occurrences)
  - Negative compiler probe runs (`[forbidden-capability]`, `[linear-not-consumed]`, `[moved-while-borrowed]`, `[missing-capability]`)
- **Error clarity:** Diagnostics for `Span.count` vs `.len`, `Ptr.address` property vs method, `match` keyword collision, `comptime static func` requirement for non-copy repeat literals, and `x86_64` `1:` label ambiguity all pointed directly at the offending token with actionable explanations.
- **Check & build performance:**
  - On the initial debug `vestrac` (`9db651b2146b`), `vestrac check --all-targets` across 9 packages (6 configs each) took ~75s.
  - After upgrading to the **release build of `vestrac` (`b45aef0`) with build-in-place (`9eba882`)**, the entire `./vb abi && ./vb test && ./vb boot` pipeline (running `vestrac check --all-targets` twice across 9 packages, ABI check, 12 probes, `host_foundation`, `host_m1`, `check/`, `test_dump.py`, 9 negative build checks, 3-ISA ELF builds + `CheckLinked`, and 3-ISA 4-CPU SMP QEMU boots!) finished in **44 seconds total** — a ~5× speedup!
  - Caching checked dependency packages across workspace invocations will still help as M2/M3 grow to 15+ packages.

---

## 5. Active Workarounds Carried Forward

All three M0 workarounds (`VB-WORKAROUND-01`..`03`) were **verified fixed and deleted** on `vestrac` `b45aef0` (`e4fcccf`):
- `BUG-M0-01` (`guard-size = 16384` enabled on all 3 targets in `packages/platform/Vestra.toml`)
- `BUG-M0-02` & `BUG-M0-03` (`extension Errno { public const ... }` emitted by `tools/vb/abi.py` and verified at runtime across modules in `tests/host_foundation`)
- `BUG-M0-04` (`@nopanic` restored on `RefCount.release()` with `atomicFence(.acquire)` in `packages/foundation/src/sync.vst`)
- `BUG-M0-05` (`cpu = "armv8.2-a"` verified to produce a clean `error[build]` diagnostic instead of SIGSEGV)
- `BUG-M0-06` clarified as **by design** (RV64 baseline is `lp64d` per the Vestra spec).

Only two minor M1 workarounds remain active:

| Workaround ID | Location(s) | Reason | Removal Trigger |
|---|---|---|---|
| `VB-WORKAROUND-04` | `packages/arch/src/asm_amd64.vst` | `BUG-M1-01`: `1:` local label rejected under `.att_syntax prefix` | Exempt `.att_syntax prefix` blocks from Intel binary-literal label check |
| `VB-WORKAROUND-05` | `packages/lib/{mmu,mem}/Vestra.toml` | `ERG-M1-05`: module names must match single-segment package name (`mmu`, `memlib`) | Optional dotted package namespaces in `Vestra.toml` |

---

## 6. Prioritized Recommendations for the Vestra Team

### P0 — Compiler bugs / target blockers
1. **Zero P0 blockers remaining!** All M0 compiler bugs (`BUG-M0-01`..`05`) were fixed in `e4fcccf` and verified on `b45aef0` (`BUG-M0-06` is by design: RV64 `lp64d` baseline per spec).
2. Minor (`BUG-M1-01`): skip the x86-64 Intel-syntax `1:` label check when `.att_syntax prefix` is active in module-level `asm`.

### P1 — Diagnostics, tooling & build performance (no spec freeze impact)
1. **Prune untaken `comptime if` branches in `vestrac audit --target` (`BUG-M1-02`):** makes per-ISA `unsafe-audit.tsv` exact instead of counting all 3 ISAs' `asm`/`unsafe` blocks on every target.
2. **Optimize large repeat literals `[v; N]` in comptime/sema (`ERG-M1-01`):** avoiding N-element materialization for `static` zeroed buffers (1 MiB pools, page-table pools, thread/frame tables) will cut `vestrac check --all-targets` time dramatically as M2/M3 add VFS and page-cache tables.
3. **Cache checked dependency packages across workspace invocations:** `packages/foundation`, `arch`, `machine`, and `core` are re-checked from scratch for each downstream package.

### P2 — Language / Spec RFD candidates (for post-freeze review)
1. **Raw string literals (`r"""..."""`) for `asm` blocks (`ERG-M1-02`):** eliminates double-escaped `\\param` noise in GNU assembler `.macro` definitions.
2. **Dotted package namespaces (`name = "lib.mem"`, `ERG-M1-05`):** lets multi-package layer hierarchies match their module paths cleanly.
