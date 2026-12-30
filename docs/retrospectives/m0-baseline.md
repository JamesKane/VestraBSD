# M0 Pre-Kickoff Baseline: Vestra Readiness for VestraBSD

- **Date:** 2026-12-30
- **Vestra spec/compiler surveyed:** `../../lang/Vestra` (`SPEC.md`, `PRIMER.md`, `ENFORCEMENT.md`, `SWIFT-GAPS.md`, `docs/03-roadmap.md`, `docs/07-dynamic-linking.md`, `docs/09-backend.md`, `docs/11-spike-backlog.md`)
- **Purpose:** Establish a clear day-0 baseline of what Vestra already gives VestraBSD out of the box, which known compiler/spec gaps affect upcoming milestones, and what M0 will test first.

---

## 1. Ready on Day 0 (Major Architectural Wins vs C23)

All eight planned phases of `vestrac` have reached their exit criteria (257 conformance cases + 346 end-to-end run tests, including freestanding `aarch64` and `riscv64` kernels booted in QEMU). The following features are built and directly unlock VestraBSD's rigid architecture:

1. **Package & module-level `forbid RawMemory, Mmio, Asm, Extern` (`SPEC.md` §8.4):** Replaces C23's `raw-boundary.tsv` regex/annotation check with compiler-enforced capability bans across L2, L4, L5, `lib/*`, and non-ABI L6.
2. **True `linear` types + `[N]Linear?` tables + `for x in sink table` (`SPEC.md` §5.5):** Enables unforgeable, non-droppable `PowerHold`, `DmaLoan`, `FenceCompleter`, `BioRequest`, and `SpinGuard`/`MutexGuard` handles — solving the E07 hazard that neither C23 nor Rust's `Drop` solves cleanly.
3. **User-defined `nonescaping struct` + `@bounded` + `@disjoint` (`SPEC.md` §5.4):** Enables `LiveRegs` tied to `PowerHold`/`Lease` (E06) and bump `Arena` allocators without `'a` lifetime annotations.
4. **`capability struct` barred from `static`/`const` + `using`/`with` rows (`SPEC.md` §8.1–§8.3):** Enables one-way `BootPhase`, compile-time execution contexts (`Sleepable`, `IrqCtx`, `EpochCtx`, `PinnedCtx`, `MaskedCtx`, `FenceSignalCtx`), and structural `AuthToken` authorization.
5. **Rank-2 generative branding (`[Brand]`, `SPEC.md` §7.4):** Prevents runtime-discovered device queue/ring mix-ups (E17) at compile time with zero runtime overhead.
6. **Whole-build `[build] nofp = true`, `@nopanic`, `@without(Cap)`, `@repr(C)`, `@repr(packed(N))`, `@bits(N)`, `Span.loadAs[T]`, `Span.slice`, `Str.from(utf8:)`, `Atomic[T]`, `RawCell[T]`:** Directly match kernel requirements; `@bits(N)` narrowing traps consistently in all profiles.
7. **`comptime` reflection (`Type.of(T).size`, `.alignment`, `.field(name).offset`, `.fields`) + `@when(cfg.arch == ...)`:** Enables compile-time verification of FreeBSD ABI layouts and multi-ISA builds checked via `vestrac check --all-targets`.
8. **`vestrac audit` (`--unsafe`, `--capabilities`, `--asm`, `--linkage`, `--stack`):** Provides built-in audit reporting that previously required custom tooling.

---

## 2. Known Compiler & Spec Gaps Affecting VestraBSD

Tracked from `Vestra/docs/03-roadmap.md` §3.0, `docs/09-backend.md` §9.12, `SWIFT-GAPS.md`, and `SPEC.md` §16:

| ID | Gap | First Milestone Affected | VestraBSD Strategy / Risk Mitigation |
|---|---|---|---|
| `GAP-01` | **Remaining macOS compiler bugs & Linux host `vestrac` execution unverified** (Linux binaries currently link via `zig cc` and have never been executed; `vestrac` itself builds with Swift 6.4 on macOS) | **M0** | Track macOS vs Linux host repros explicitly in `m0-foundations.md`. Keep `./vb` front door portable so development can run smoothly across both hosts while Linux `vestrac` is validated. |
| `GAP-02` | **`x86_64` freestanding has never been booted under `vestrac`** (`aarch64` and `riscv64` have QEMU boot tests; `x86_64` freestanding has none yet) | **M0 (Step 2)** | Make the 3-ISA `loader.efi` experiment in M0 Step 2 an immediate test of `x86_64-freestanding` codegen, `probe-stack`, `[build] nofp = true`, and `ld.lld` linking. |
| `GAP-03` | **`--emit-object` omits weak runtime symbols** (`memcpy`, `memmove`, `memset`, `memcmp`, 128-bit helpers) | **M0** | Provide explicit `@nofp` runtime symbols in `packages/foundation/` (or link as a `program` image via `Vestra.toml` `[[image]]` with `objects` and `linker-script`). |
| `GAP-04` | **No C header importer / C-layout cross-check in Vestra** (`SWIFT-GAPS.md` #11, `SPEC.md` §16) | **M0 (Step 5)** | Build `./vb abi` using Clang 23 targeting FreeBSD as a C layout oracle to emit `@repr(C)` Vestra structs with `comptime { assert(...) }` for every `sizeof` and field `offset`. |
| `GAP-05` | **Hardware-entered `@interrupt` works on `riscv64` only** | **M1** | Use the stub-entered form `@interrupt func handleTrap(_ frame: inout TrapFrame)` uniformly across all 3 ISAs (matching L1's `.S` / `@naked` trap-entry design). |
| `GAP-06` | **Repeat literals of non-copyable values capped at 1024** (`03-roadmap.md` §3.0) | **M1 / M3** | Large static tables (e.g., frame arrays, vnode/socket pools) either initialize via `@noinit static` + audited `foundation` pool initialization or split into ≤1024 chunks; report real kernel table sizes to the language team. |
| `GAP-07` | **No heap containers of `nonescaping` views** (`SPEC.md` §16) | **M2–M5** | Store typed integer indices/handles into arena or table storage instead of `Vec[Str]` / `Map[Str, V]`, following Vestra's design guidance. |
| `GAP-08` | **Destroying abstract types in `@nopanic` / `@without` requires `Trivial`** (`SPEC.md` §16) | **M1 / M3** | Avoid holding non-`Trivial` generic types across scope exits in `@nopanic` / `@without(Alloc)` combinators until Vestra decides on a no-drop marker or instantiation-time check. |
| `GAP-09` | **No `test` declaration in Vestra yet** (`SPEC.md` §16, `08-package-manifest.md` §7) | **M0 / M1** | Write host unit tests and the stateless model checker (`check/`) as ordinary Vestra programs/libraries (also validating Vestra Spike S6). |
| `GAP-10` | **Dynamic linking / `loadable` images (§13.1, §13.4) not yet implemented in `vestrac`** | **Track K (after M4)** | M0–M4 link a single freestanding kernel image. Track K coordinates directly with `vestrac` §13.4 `loadable` images or an interim ELF64 `.ko` registration entry. |
| `GAP-11` | **Stack-probe support (`probe-stack=inline-asm`) and `@nofp` on all 3 freestanding ISAs** | **M0 / M1** | Verify disassembled kernel prologues on `amd64`, `arm64`, and `riscv64` in M0 Step 2 & Step 7 to confirm zero FP/SIMD registers and valid guard-page probing. |
| `GAP-12` | **`comptime` currently lacks `match inout`, `if`/`while inout`, `Result`, `deinit`, and software IEEE-754 floats** | **M0–M3** | Kernel uses `[build] nofp = true` (no floats), and `comptime` code will stick to pure scalar/struct/array/reflection checks; report any `comptime` step-budget or feature friction as encountered. |

---

## 3. Specific Questions M0 Will Answer for the Vestra Team

1. Does `vestrac` cleanly emit and link `ET_EXEC` + `PT_DYNAMIC` + W^X ELF64 kernels under `loader.efi` for **`x86_64`**, **`aarch64`**, and **`riscv64`** with `[build] nofp = true`?
2. How does `vestrac` scale when checking **hundreds of generated `@repr(C)` ABI structs** and thousands of `comptime { assert(...) }` layout assertions across all 3 targets (`--all-targets`)?
3. How ergonomic is `Vestra.toml` across a 10+ package layered kernel workspace (repeating `targets`, shared `[build] nofp = true`, `forbid` lists)?
4. Which remaining macOS compiler bugs surface first when writing real multi-module kernel code (`foundation` + `arch` + `contract.abi`), and what is needed to run the full VestraBSD check/build/test loop cleanly on Linux too?
