# Track K1 Retrospective: Native Vestra Loadable Kernel Modules (`.ko`)

- **Date:** 2026-12-31
- **Vestra compiler commit:** `265b00e` (`vestrac` release build on Fedora Linux `x86_64`)
- **Targets built & tested:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` + host `x86_64-linux`
- **Active compiler workarounds:** **0** (all prior `VB-WORKAROUND-*` entries were deleted before Track K)
- **Design / LLD / Bring-up:** [15-modules.md](../design/15-modules.md), [module-linking.md](../lld/module-linking.md), [track-k-modules.md](../bringup/track-k-modules.md)

---

## 1. What Went Well

1. **Zero compiler bugs and zero ICEs across the entire Track K1 implementation.** Compiling 3 kernels, 15 `.ko` artifacts (5 modules x 3 ISAs), a 50k host ELF fuzzer, and 2 new concurrency models triggered zero compiler crashes and required zero workarounds.
2. **`[[image]] pie = true` + relative witness tables worked out of the box across all 3 ISAs.** `vestrac` already emits clean position-independent ELF64 objects with `no-jump-tables` and relative tables on `amd64`, `arm64`, and `riscv64`. Linking them with `ld.lld -shared -Bsymbolic -z now -z defs --hash-style=sysv -T ld/module.ld` immediately yielded 3-segment W^X `ET_DYN` `.ko` files with zero undefined symbols and only `R_*_RELATIVE` relocations.
3. **Zero-unsafe enforcement extended cleanly to loadable `.ko` modules.** Splitting each module into `src/impl.vst` (`forbid RawMemory, Mmio, Asm, Extern`) and a 15-line L7 `src/entry.vst` shim allowed `vestrac audit` (now gated in `./vb check`) to prove **0 unsafe discharges** across all five driver and filesystem implementations.
4. **Native Vestra ABI across the kernel/module entry boundary.** Omitting `@extern("C")` on `@symbol("vb_ko_entry")` let both the kernel linker (`core/kld.vst`) and every `.ko` pass rich Vestra structs (`kapi.Kapi`, `inout kapi.ModuleOps`) directly with full compile-time type checking, rather than flattening callbacks through C-ABI `void *` trampolines.
5. **Exclusivity (`§5.4`) and checked integer conversions caught a real fuzzing bug.** During bring-up, `tests/host_k`'s 50,000-iteration ELF fuzzer immediately trapped on `doff.to[Int]()` for an out-of-range fuzzed `.dynsym` `st_value`, catching a bounds check omission in `kldFindExportedSym` before any QEMU test even ran.

---

## 2. Compiler Bugs Found

**None (0 new compiler bugs, 0 ICEs).**

---

## 3. Language Ergonomics & Spec Feedback for the Language Team

### ERG-K-01 (P2 — Spec Alignment): `SPEC §13.4` `loadable` Images vs Unloadable Kernel `.ko` Modules

- **Context:** `SPEC §13.4` defines `kind = "loadable"` for dynamically loaded libraries, noting runtime unloading is generally not assumed when global metadata/witnesses escape. In an OS kernel, however, `kldunload(2)` MUST unmap and reclaim module text/data pages once the kernel's lease `Gate` drains all callers (`kmapEnd` after `leaseEnd` reports `ledger_rem == 0`).
- **What we did:** Built `.ko` modules as `[[image]] kind = "program", entry = "vb_ko_entry", pie = true` linked into `ET_DYN` with `ld/module.ld`, and isolated all dynamic module state behind lease-gated `ModCdevOps`/`ModFsOps`/`ModPciDriver` function-pointer tables so no witness table or reference ever escapes the module's lease lifetime.
- **Feedback:** Consider documenting a freestanding `kind = "module"` (or `unloadable = true` flag on `loadable`) profile in a future spec revision that:
  1. Emits position-independent `ET_DYN`-ready objects without requiring a dummy `@panic_handler` per `.ko`, and
  2. Guarantees no implicit registration into process-global runtime tables (so unmapping after caller drain is unconditionally sound).

### ERG-K-02 (P2 — Visibility): `pie = true` Marks `@symbol` Exports `STV_HIDDEN`

- **Context:** When compiling with `pie = true`, `VestraLLVM/CodeGen.swift` sets `STV_HIDDEN` on emitted globals/functions. For `.ko` ELF64 `ET_DYN` modules, our kernel linker needs `__vb_module_desc` visible in `.dynsym` (and hashed in `DT_HASH`) so `kldFindExportedSym` can locate the pure-data `ModuleHeader` before relocating or executing any code.
- **What we did:** Exported `__vb_module_desc = .;` from `ld/module.ld` inside `.vb_module` (linker-script symbols default to `GLOBAL DEFAULT`) and set `ENTRY(vb_ko_entry)` so `ehdr.e_entry` directly locates the entry function.
- **Feedback:** A `@visibility(.default)` or `@export` attribute (separate from `@extern("C")`) would let `.ko` modules export specific symbols into `.dynsym` cleanly without relying on linker-script symbol definitions.

### ERG-K-03 (P2 — Comptime): `fn(...)` Function Pointers in `comptime static` Descriptors

- **Context:** In C/FreeBSD `DECLARE_MODULE`, a static `moduledata_t` struct embeds function pointers (`evhand`) directly in `.rodata`/`.data.rel.ro`. In Vestra, function pointers cannot be evaluated inside `comptime static` initializers.
- **What we did:** Split module metadata cleanly into:
  1. Pure-data `@repr(C) ModuleHeader` in `@section(".vb_module")` (zero pointers — actually a **security win**, because `kldParseModuleHeader` validates magic, version, and `abiHash` with zero relocations and zero code execution!), and
  2. Runtime `vb_ko_entry(_ kapi: Kapi, _ out: inout ModuleOps)` that populates `attach`/`quiesce`/`detach` and exported symbol handlers.
- **Feedback:** Surprisingly, this restriction pushed us to a cleaner, safer two-phase design (pure-data pre-relocation descriptor + runtime ops fill). Still, allowing static function-pointer addresses in `const`/`static` tables (with `R_*_RELATIVE` relocations under PIE) would reduce boilerplate for read-only dispatch tables in drivers.

### ERG-K-04 (P2 — Capabilities): `@section` / `@symbol` Require `Extern` Under `forbid`

- **Context:** `@symbol("vb_ko_entry")` and `@section(".vb_module")` are gated on the `Extern` capability, so a module with `forbid RawMemory, Mmio, Asm, Extern` cannot declare its own ELF entry point or descriptor section.
- **What we did:** Placed 100% of driver/FS logic in `src/impl.vst` (`forbid RawMemory, Mmio, Asm, Extern`) and kept a 15-line `src/entry.vst` shim per `.ko`.
- **Feedback:** This two-file split works well and keeps `vestrac audit` crisp. No urgent change needed; worth noting if a future `kind = "module"` image synthesizes the entry/header glue automatically.

### ERG-K-05 (P1 — Ergonomics): Unused Large `read` Parameters (`let _ = kap`)

- **Context:** Writing `let _ = kap` to silence an unused-parameter warning on a large struct (`kapi.Kapi`, >64 bytes) fails with `error[move-out-of-borrow]: cannot move out of read parameter kap (§5.7)`.
- **What we did:** Used `let _ = kap.ticksNow` (discarding a small scalar/fn field instead of moving the whole struct).
- **Feedback:** Treating `let _ = x` as a pure no-op / borrow-discard rather than a move would eliminate a small papercut when implementing callback signatures that ignore a large struct parameter.

---

## 4. Verification Summary

- `./vb check`: PASS across all 33 kernel packages + 5 `.ko` module impl audits (0 unsafe discharges in `lib/kld`, `drivers/`, `services/`, `contract/`, and all 5 `modules/*/src/impl.vst`).
- `./vb test`: PASS (`tests/host_k` 3-ISA ELF64 + 50,000 malformed-ELF fuzz iterations; `check/` 23/23 clean models, 31/31 planted bugs caught).
- `./vb modtest`: PASS on `amd64`, `arm64`, and `riscv64` (unmodified `loader.efi` preload, ABI mismatch `ENOEXEC`, `kldsym` + cross-module calls + reverse-dep `EBUSY`, 4-thread concurrent driver unload stress, 4-thread concurrent FS forced `kldunload -f` stress, `last_unload_ledger_rem == 0`, stock `kldload`/`kldstat`/`kldunload` CLI, clean `halt -p`).
- `./vb metaltest`: Regression PASS across `amd64`, `arm64`, and `riscv64`.
