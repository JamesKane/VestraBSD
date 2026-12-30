# Milestone M0 Retrospective: Foundations

- **Date:** 2026-12-30
- **Vestra commit:** `9db651b2146b` (`vestrac 0.5.0-phase5`, debug build)
- **Host environment(s):** Fedora Linux 45 `x86_64` (Swift 6.3.1 via swiftly, LLVM/Clang 23.1.8, LLD 23.1.8, QEMU 11.1.3)
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (all booted under unmodified FreeBSD 16.0-CURRENT `loader.efi` in QEMU)
- **VestraBSD packages built:** `platform`, `abi`, `foundation`, `arch`, `image`, plus host test package `host_foundation`
- **`vestrac audit` summary:** `unsafe-audit.tsv` locked across all 3 ISAs — zero unsafe/asm/linkage in `platform` and `abi`; zero `.S` assembly files anywhere in the repository (100% pure Vestra including module-level `asm` boot entry); 153 compiler invocations logged via `VESTRAC_LOG`.

---

## 1. What Went Well

M0 delivered three major milestones for Vestra itself alongside VestraBSD's foundations:

1. **First `x86_64-freestanding` kernel booted under `vestrac` (and 3-ISA parity on the first try):**
   All three ISAs (`amd64`, `arm64`, `riscv64`) compiled via `vestrac build --emit-object --release`, linked with `ld.lld` (`ld/kernel.ld`), passed `CheckLinked` (W^X `PT_LOAD`, `PT_DYNAMIC`, `DT_HASH`, zero soft-float/libc/`.init_array`), and booted cleanly under FreeBSD's unmodified `loader.efi` in QEMU — parsing real EFI memory maps, framebuffers, ACPI `fw_handle`, FDT `dtb`, and `boot_hartid`, running `foundation.selftest`, and printing `VB_FOUNDATION_OK` and `VB_BOOT_OK`.
2. **First native multi-package Linux execution verified (`x86_64-linux`):**
   `vestrac run --package tests/host_foundation` linked via `/usr/bin/cc` and executed natively on Fedora 45, passing `VB_FOUNDATION_OK` + `HOST_FOUNDATION_OK`.
3. **Zero `.S` files — 100% Vestra inline & module-level `asm`:**
   `@when(cfg.arch == ...)` + module-level `asm { """ ... """ }` cleanly expressed all three `loader.efi` bootstrap entry sequences (`packages/arch/src/start_{amd64,arm64,riscv64}.vst`), keeping every single instruction inside `vestrac audit --asm`.
4. **The checker caught real soundness subtleties immediately during authoring:**
   - `SpinLock.withLock` initially lacked `throws E: Escapable`; `vestrac` immediately rejected it (`[view-escapes]`) because a thrown view could escape the lock.
   - `LateInit.withValue` initially marked its optional callback `linear`; `vestrac` immediately caught that the `state != LATE_READY` early-return path did not invoke `body`.
   - `LiveRegs.mint(_ base: UInt, size: UInt) -> LiveRegs` had no non-primitive source to anchor the returned `nonescaping struct`; `vestrac` caught it and pushed us cleanly to `RegWindow.live()` (`@bounded(by: self)`).
   - `comptime if cfg.arch == ...` detected an unreachable trailing `else` branch across our 3 declared targets — proving exhaustive multi-ISA branching without `#else #error` clutter.
   - All 11 negative probes (Sky1 E03/E06/E07/E13/E17/E18, `BootPhase` in `static`, `@without(Sleepable)`, `@nopanic`, `@nofp`, missing `// Safety:`) were rejected with the exact right diagnostic tag and line number.
5. **Zero-unsafe FreeBSD ABI bridge (`packages/contract/abi/`):**
   377 verbatim FreeBSD headers, 98 errnos, 494 syscalls, 507 measured ioctls, and `@repr(C)` structs pinned by per-ISA `comptime { assert(Type.of(T).size == ... && offset == ...) }` all checked cleanly under `forbid RawMemory, Mmio, Asm, Extern` with zero unsafe discharges.

---

## 2. Compiler Bugs Hit (Fedora / Freestanding)

| ID | Host / Target | Phase | Summary | Minimal Repro | Workaround | Upstream Status |
|---|---|---|---|---|---|---|
| `BUG-M0-01` | All / `Vestra.toml` | Driver (Manifest) | `guard-size` key in `[[target]]` rejected as unknown key, though specified in `SPEC.md` §13.2 | `[[target]]` with `guard-size = 4096` | Omit `guard-size` (rely on target default) | **Fixed (`e4fcccf`, verified `b45aef0`)** |
| `BUG-M0-02` | All | Sema | `public const` declared inside `extension T { ... }` is not resolved as `mod.T.CONST` across modules (while `public const` inside `struct T { ... }` is accepted by Sema) | `extension Errno { public const OK: Errno = ... }` imported from another module | Declare as module-level `public const` (`VB-WORKAROUND-01`, removed) | **Fixed (`e4fcccf`, verified `b45aef0`)** |
| `BUG-M0-03` | All | MIR Lowering | Struct-valued associated `const` inside `struct T` (`errno.Errno.OK`) passes `vestrac check` cleanly, but fails `vestrac build` with `error[unimplemented]: code generation does not yet handle this name` | `packages/foundation/src/errno.vst` with `struct Errno { public const OK: Errno = ... }` referenced as `errno.Errno.OK` | Module-level `public const OK: Errno` (`VB-WORKAROUND-01`, removed) | **Fixed (`e4fcccf`, verified `b45aef0`)** |
| `BUG-M0-04` | All | MIR Verifier | `atomicFence(.acquire)` inside an `@nopanic` function passes Sema/VIL, then crashes codegen with `internal error: MIR rule 8 in ...: a check for atomicOrder` despite `.acquire` being a compile-time constant | `@nopanic func f() { atomicFence(.acquire) }` | Omit `@nopanic` on `RefCount.release` (`VB-WORKAROUND-02`, removed) | **Fixed (`e4fcccf`, verified `b45aef0`)** |
| `BUG-M0-05` | `vestrabsd-arm64` | LLVM Backend | Setting `cpu = "armv8.2-a"` in `[[target]]` (as shown in `docs/08-package-manifest.md` §4!) prints `'armv8.2-a' is not a recognized processor` and crashes `vestrac` with **SIGSEGV (Signal 11)** | `[[target]] name = "t" base = "aarch64-freestanding" cpu = "armv8.2-a"` + `vestrac build --emit-object` | Omit `cpu` and put `.arch armv8.2-a` in L1 module-level `asm` (`VB-WORKAROUND-03`, removed) | **Fixed (`e4fcccf`, verified `b45aef0`)** |
| `BUG-M0-06` | `vestrabsd-riscv64` | LLVM Backend | Under `[build] nofp = true`, `vestrac` emits `riscv64` objects stamped with ELF `EF_RISCV_FLOAT_ABI_DOUBLE` (`lp64d`) rather than `lp64`, causing `ld.lld` ABI mismatch against `-mabi=lp64` objects | `vestrac build --emit-object --target riscv64-freestanding` with `[build] nofp = true` | Eliminated `.S` files via pure Vestra module-level `asm`; built `empty.so` with `-mabi=lp64d` | **By Design** (RV64 baseline is `lp64d` per Vestra spec) |
| `BUG-M0-07` | `vestrabsd-amd64` | LLVM Backend | `x86_64-unknown-none-elf` with `pie = false` uses `LLVMRelocStatic` + `LLVMCodeModelDefault` (small, not kernel code model), which overflows 32-bit absolute relocations for high-half kernels (`0xffffffff80200000`) | Link high-half `x86_64` kernel without `pie = true` | Set `pie = true` on `[[image]]` so `vestrac` emits `LLVMRelocPIC` (RIP-relative), then link `ET_EXEC` at `KERNBASE` | Open (design note) |

### Detailed bug notes

#### `BUG-M0-03`: Cross-module `mod.Type.CONST` passes `check` but fails MIR lowering
- **Expected (`SPEC.md` §6.1, §10):** Associated `const` members on structs should lower identically to module-level `const`s across modules.
- **Observed:** `vestrac check --all-targets` accepted `errno.Errno.OK.isOk()`, while `vestrac run` / `build` failed with `error[unimplemented]: code generation does not yet handle this name`.
- **Workaround (`VB-WORKAROUND-01`):** `tools/vb/abi.py` emits module-level `public const OK: Errno`, `public const ENOMEM: Errno`, etc.

#### `BUG-M0-04`: MIR verifier ICE on `atomicFence(.acquire)` inside `@nopanic`
- **Expected (`SPEC.md` §9.1, §12.2):** Constant `MemoryOrder` arguments to `atomicFence` are validated at compile time and cannot trap, so `@nopanic` must accept them with no runtime `atomicOrder` check.
- **Observed:** `internal error: MIR rule 8 in _Vfoundation.sync.RefCount.release: a check for atomicOrder` (exit code 70).
- **Workaround (`VB-WORKAROUND-02`):** Dropped `@nopanic` from `RefCount.release()` until fixed.

#### `BUG-M0-05`: `cpu = "armv8.2-a"` causes LLVM SIGSEGV
- **Expected (`docs/08-package-manifest.md` §4):** Either validate `cpu` against LLVM's recognized CPU table with a clean diagnostic or distinguish `arch` vs `cpu` in `[[target]]`.
- **Observed:** LLVM prints `'armv8.2-a' is not a recognized processor for this target (ignoring processor)` six times, then `vestrac` crashes with Signal 11 inside Swift backtrace/LLVM emission.
- **Workaround (`VB-WORKAROUND-03`):** Omitted `cpu` in `packages/platform/Vestra.toml` and added `.arch armv8.2-a` to `packages/arch/src/start_arm64.vst`.

---

## 3. Language Friction & Ergonomics

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| `ERG-M0-01` | §13.2 | `packages/*/Vestra.toml` | Every freestanding package repeats the same `targets = ["vestrabsd-amd64", "vestrabsd-arm64", "vestrabsd-riscv64"]` and `[build] nofp = true`. Already anticipated in `docs/08-package-manifest.md` §7. | Medium (will grow to 20+ packages by M4) | Consider workspace-level defaults or inherited target lists post-freeze |
| `ERG-M0-02` | §8.1 | `foundation.mmio` | A function requesting `using RawMemory` purely as a permission gate (without dereferencing a pointer) triggers `warning[unused-capability]`, unlike zero-method `capability struct`s (Spike Backlog D4). | Low (easy to satisfy with `Ptr.fromAddress`), worth noting | Document or allow marker-capability gating without dummy pointer conversion |
| `ERG-M0-03` | §12.3 | `arch.console` | `vestrac audit --target vestrabsd-amd64` filters file-level `@when(cfg.arch == ...)` cleanly (`start_*.vst` shows 1 block), but still reports `asm` blocks inside inactive `comptime if cfg.arch == ...` branches in `console.vst` (reporting 15 instead of 5 per ISA). | Low (cosmetic noise in `unsafe-audit.tsv`) | Have `audit --target` skip inactive `comptime if` branches just like `@when` |
| `ERG-M0-04` | §13.2 | `vestrac audit` CLI | `vestrac audit --package packages/image` without `--target` defaults to the host OS (`x86_64-linux`) even when the package's `targets` list contains only freestanding targets, failing with `a program under an operating system has main, not entry`. | Medium (surprising default for bare-metal packages) | Default `--target` to the package's first listed target when host is not in `targets` |

---

## 4. Diagnostics, Stdlib & Tooling Feedback

- **Error messages (`--message-format short`):** Outstanding. Every negative probe (`[moved-while-borrowed]`, `[linear-not-consumed]`, `[forbidden-capability]`, `[nopanic]`, `[use-after-move]`) cited the exact `SPEC.md` section and secondary note span.
- **`VESTRAC_LOG` + `vestrac log`:** Genuinely useful! Recording every refusal automatically in `build/logs/vestrac.log` gave us an instant quantitative breakdown for this retrospective (`153 runs, 48 with an error`).
- **Build speed:** A debug build of `vestrac` checked all 5 kernel packages across all 3 targets + compiled & linked 3 freestanding ELF64 kernels + booted all 3 in QEMU in ~15 seconds total. Very snappy even before building `vestrac` in release mode!
- **Fedora + Swiftly gotcha (solved in `./vb`):** On Fedora 45, `~/.local/share/swiftly/bin/clang` shadows `/usr/bin/clang` (Clang 23.1.8) with Swift's `clang-21`. `./vb` detects `/usr/lib64/llvm23` explicitly so both `vestrac` and C ABI oracle tooling use LLVM 23 cleanly.

---

## 5. Active Workarounds Carried Forward

| Workaround ID | Location(s) | Reason | Removal Trigger |
|---|---|---|---|
| `VB-WORKAROUND-01` | `tools/vb/abi.py` → `packages/foundation/src/errno.vst` | `BUG-M0-02` & `BUG-M0-03`: cross-module `mod.Type.CONST` fails MIR lowering | Fix associated `const` lowering across modules |
| `VB-WORKAROUND-02` | `packages/foundation/src/sync.vst` (`RefCount.release`) | `BUG-M0-04`: MIR verifier rule 8 ICE on `atomicFence(.acquire)` in `@nopanic` | Fix MIR lowering to omit `atomicOrder` check for constant `MemoryOrder` |
| `VB-WORKAROUND-03` | `packages/platform/Vestra.toml` + `packages/arch/src/start_arm64.vst` | `BUG-M0-05`: `cpu = "armv8.2-a"` causes LLVM SIGSEGV | Validate `cpu` cleanly and/or support `arch` feature baseline in `[[target]]` |

---

## 6. Prioritized Recommendations for the Vestra Team

### P0 — Compiler bugs (no spec change)
1. **Fix `BUG-M0-04` (MIR rule 8 ICE):** Do not emit a runtime `check(atomicOrder)` for compile-time constant `MemoryOrder` arguments to `atomicFence` / `Atomic` methods so `@nopanic` code can use `atomicFence(.acquire)`.
2. **Fix `BUG-M0-05` (LLVM SIGSEGV on unknown `cpu`):** Validate `[[target]] cpu` before calling `LLVMCreateTargetMachine` and fix the `cpu = "armv8.2-a"` example in `docs/08-package-manifest.md`.
3. **Fix `BUG-M0-02` & `BUG-M0-03`:** Support `public const` in `extension`s and lower cross-module `mod.Type.CONST` in MIR.
4. **Fix `BUG-M0-01`:** Accept `guard-size` in `[[target]]` per `SPEC.md` §13.2.
5. **Fix `BUG-M0-06`:** Under `[build] nofp = true` on `riscv64-freestanding`, emit `lp64` soft-float ABI flags (or document `lp64d` with `-f,-d` explicitly).

### P1 — Diagnostics & tooling improvements (no freeze question)
1. **Default target in `vestrac audit --package` (`ERG-M0-04`):** Fall back to the package's first listed target when host target is not listed.
2. **Filter inactive `comptime if` branches in `vestrac audit --target` (`ERG-M0-03`):** Match `@when` filtering so per-ISA audits don't double-count other ISAs' inline `asm`.
3. **Add `x86_64-freestanding` boot test to `compiler/RunTests/boot/`:** VestraBSD M0 proved `x86_64-freestanding` works end-to-end under QEMU + `loader.efi`!

### P2 — Post-freeze RFD candidates
1. **Explicit `code-model = "kernel"` option in `[[image]]` (`BUG-M0-07`):** High-half x86-64 kernels (`-2 GiB`) currently rely on `pie = true` to get PIC/RIP-relative addressing; an explicit `code-model = "kernel"` (or defaulting bare-metal x86-64 to PIC/kernel) would make static high-half kernels work without `pie = true`.
2. **Workspace-shared target/build defaults in `Vestra.toml` (`ERG-M0-01`):** Avoid repeating target lists and `[build] nofp = true` across dozens of kernel packages.
