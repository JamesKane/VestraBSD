# Track K1 Retrospective: Native Vestra Loadable Kernel Modules (`.ko`)

- **Date:** 2026-12-31
- **Vestra compiler commit:** `265b00e` (initial Track K1); follow-up verified on `5983672` (`vestrac` release build on Fedora Linux `x86_64`)
- **Targets built & tested:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` + host `x86_64-linux`
- **Active compiler workarounds:** **0**
- **Design / LLD / Bring-up:** [15-modules.md](../design/15-modules.md), [module-linking.md](../lld/module-linking.md), [track-k-modules.md](../bringup/track-k-modules.md)

---

## 1. What Went Well

1. **Zero ICEs across the entire Track K1 implementation.** Compiling 3 kernels, 15 `.ko` artifacts (5 modules x 3 ISAs), a 50k host ELF fuzzer, and 2 new concurrency models triggered zero compiler crashes.
2. **`[[image]] pie = true` + relative witness tables worked out of the box across all 3 ISAs.** `vestrac` emits clean position-independent ELF64 objects with `no-jump-tables` and relative tables on `amd64`, `arm64`, and `riscv64`. Linking them with `ld.lld -shared -Bsymbolic -z now -z defs --hash-style=sysv -T ld/module.ld` yielded 3-segment W^X `ET_DYN` `.ko` files with zero undefined symbols and only `R_*_RELATIVE` relocations.
3. **Zero-unsafe enforcement extended cleanly to loadable `.ko` modules.** Splitting each module into `src/impl.vst` (`forbid RawMemory, Mmio, Asm, Extern`) and a 15-line L7 `src/entry.vst` shim allowed `vestrac audit` (gated in `./vb check`) to prove **0 unsafe discharges** across all five driver and filesystem implementations.
4. **Native Vestra ABI across the kernel/module entry boundary.** Passing `kapi.Kapi` and `inout kapi.ModuleOps` via `vb_ko_entry` (guarded by the 7-dimension `VB_MODULE_ABI_HASH` covering compiler version, target, processor baseline, stack factor, fiber reserve, build settings, and every shared `kapi` type) gives full compile-time type checking on both sides without flattening callbacks through C-ABI `void *` trampolines.
5. **Checked integer conversions caught a real fuzzing bug.** During bring-up, `tests/host_k`'s 50,000-iteration ELF fuzzer immediately trapped on the checked conversion `doff.to[Int]()` for an out-of-range fuzzed `.dynsym` `st_value`, catching a bounds check omission in `kldFindExportedSym` before any QEMU test even ran.

---

## 2. Compiler Bugs Found

### BUG-K-01 (Fixed in `a8cf6e1` + `4b6e9ae`): `pie = true` Hid Every Definition & `@visibility(.default)` Failed to Parse

- **Symptom:** Compiling a `[[image]] pie = true` module caused `vestrac` to emit `STV_HIDDEN` on every definition regardless of `@visibility`, and `@visibility(.default)` did not parse. As a result, `__vb_module_desc` could not be exported from `.vb_module` into `.dynsym` directly from Vestra source, initially requiring a linker-script workaround (`__vb_module_desc = .;` in `ld/module.ld`).
- **Resolution (`5983672`):** Fixed in `a8cf6e1` and `4b6e9ae`. Every `modules/*/src/entry.vst` now exports the descriptor directly via:
  ```vestra
  @section(".vb_module")
  @symbol("__vb_module_desc")
  @visibility(.protected)
  public static gModuleDesc: kapi.ModuleHeader = impl.makeHeader()
  ```
  `__vb_module_desc = .;` has been removed from `ld/module.ld`, and `CheckModule` verifies `PROTECTED` visibility in `llvm-readelf --dyn-syms` across all 15 `.ko` modules (5 modules x 3 ISAs).

### BUG-K-02 (Fixed in `5983672`): `vestrac check` Did Not Evaluate `static` Initializers

- **Symptom:** `vestrac check` skipped compile-time evaluation of `static` initializers, so illegal `static` initializers (such as embedding function pointers in a `comptime` `static` descriptor) passed `check` silently and failed only later during `vestrac build`.
- **Resolution (`5983672`):** `vestrac check` now evaluates `static` initializers directly, catching invalid initializers at check time.

---

## 3. Language Ergonomics & Spec Feedback (Follow-Up Resolutions)

### ERG-K-01 (P2 — Spec Alignment): `SPEC §13.4` `loadable` Images vs Unloadable Kernel `.ko` Modules

- **Status:** Keep `kind = "program"` with `pie = true`. SPEC §13.4 `loadable` images are never unmapped and are not built by `vestrac` yet; an unloadable kernel module profile would require a formal RFD in `Vestra/docs/rfd/`.

### ERG-K-02 (Reclassified -> `BUG-K-01`, Fixed)

- Moved to §2 (`BUG-K-01`); resolved via `@visibility(.protected)` in `5983672`.

### ERG-K-03 (Closed — Intended): `fn(...)` Function Pointers in `comptime static` Initializers

- **Status:** The restriction stands (and surfaced `BUG-K-02` above). The two-phase descriptor design (pure-data `@repr(C) ModuleHeader` in `.vb_module` validated pre-relocation + runtime `vb_ko_entry` populating `ModuleOps`) is retained.

### ERG-K-04 (Closed — Intended): `@section` / `@symbol` Require `Extern` Under `forbid`

- **Status:** Intended behavior. The clean `src/impl.vst` (zero-unsafe) / `src/entry.vst` (15-line L7 shim) split is retained.

### ERG-K-05 (Withdrawn): Unused Large `read` Parameters

- **Status:** Withdrawn. Unused parameters produce no warning in `vestrac`, so no `let _ = ...` suppression is needed. Removed all `let _ = kap.ticksNow` lines from `modules/*/src/impl.vst`.

---

## 4. Verification Summary (Re-verified on `vestrac 5983672`)

- `llvm-readelf --dyn-syms`: Confirmed `GLOBAL PROTECTED __vb_module_desc` on all 15 `.ko` artifacts (5 modules x `amd64`, `arm64`, `riscv64`) with no linker-script symbol definition.
- `./vb check`: PASS across all 37 kernel packages (including `static` initializer evaluation) + 5 `.ko` module impl audits (0 unsafe discharges in `lib/kld`, `drivers/`, `services/`, `contract/`, and all 5 `modules/*/src/impl.vst`).
- `./vb test`: PASS (`tests/host_k` 3-ISA ELF64 + 7-way `abiHash` mismatch refusal + non-RX `e_entry` refusal + 50,000 malformed-ELF fuzz iterations; `check/` 25/25 clean models, 34/34 planted bugs caught).
- `./vb modtest`: PASS on `amd64`, `arm64`, and `riscv64` (unmodified `loader.efi` preload, ABI mismatch `ENOEXEC`, `kldsym` + cross-module calls + reverse-dep `EBUSY`, 4-thread concurrent driver unload stress, 4-thread concurrent FS forced `kldunload -f` stress, `last_unload_ledger_rem == 0`, stock `kldload`/`kldstat`/`kldunload` CLI, clean `halt -p`).
- `./vb metaltest`: Regression PASS across `amd64`, `arm64`, and `riscv64`.
