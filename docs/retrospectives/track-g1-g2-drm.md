# Milestone Retrospective: Track G1–G2 (Native DRM Core, UEFI GOP `simpledrm`, Buffers, Linear Fences, `dma-buf`, `sync_file`, & `virtio-gpu`)

*Published: 2026-12-31 — Feedback to the Vestra Language Team (Charter D17).*

## Toolchain Snapshot

- **Vestra commit:** `5983672` (`main`, `Evaluate static initializers in check`, `@visibility(.protected)` pie fix)
- **Host OS / Arch:** Fedora Linux `x86_64` (`vestrac` built in `--release` mode)
- **Targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (plus host `x86_64-linux` for `tests/host_g`, `check/`, and 14/14 compiler probes)
- **Kernel footprint after Track G1–G2:** 81,841 LOC across 39 packages + `check/`, 0 `.S` files, **63,026 zero-unsafe LOC (77.0%)**, **5,016 new Track G1–G2 LOC at 100% zero-unsafe (0 new unsafe discharges in `unsafe-audit.tsv`)**

---

## 1. What Went Well

1. **`linear struct FenceCompleter` beats C23 `[[nodiscard]]` + cleanup macros outright.**
   - In ModernBSD (C23), single-use fence completion had to rely on `[[nodiscard]]` + `MB_CLEANUP(...)` runtime cleanup to fail an abandoned fence on early return.
   - In Vestra (`packages/core/src/accel_fence.vst`), `public linear struct FenceCompleter` turns fence completion into a **compile-time proof obligation**: any control-flow path (early `return`, `throw`, or branch) that drops a `FenceCompleter` without calling `.signal()`, `.fail(err:)`, or `.cancel()` fails compilation with `[linear-not-consumed]` (verified by `tests/probes/neg_dropped_fence_completer.vst`).
2. **Closed capability rows enforce the fence-signalling non-sleeping rule at compile time.**
   - `withFenceSignalCtx(_ body: sink nonescaping linear () using FenceSignalCtx -> R) -> R` grants `FenceSignalCtx` without `exec_sched.Sleepable`, so calling any sleeping lock, wait, or allocation inside a fence-signalling closure is rejected at compile time with `[missing-capability]` (verified by `tests/probes/neg_sleep_in_fence.vst`).
3. **Zero-unsafe Layer 3 primitives (`core.accel_fence`, `core.accel_buf`).**
   - Both new Layer 3 modules declare `forbid RawMemory, Mmio, Asm, Extern` and compose cleanly over `sync.SpinLock`, `core.mem_vmobj`, `core.exec_sched`, and `accel_lib` — adding zero entries to `unsafe-audit.tsv` while delivering full zero-copy `mmap`, `PRIME` `dma-buf`, `SCM_RIGHTS` cross-process sharing, `sync_file` merging, `kqueue` readiness, and `WwMutex` reservation locks.
4. **Multi-optional tuple `match` and `try?` + `defer` kept driver code compact and leak-free.**
   - Matching all three VirtIO modern PCI capabilities in a single `match (cap1, cap2, cap3) { case (let c?, let n?, let i?): { ... } case _: { ... } }` expression in `virtio_gpu.vst` eliminated three levels of nested `if let`.
   - Pairing `try?` with `defer { accel_buf.bufRelease(bid) }` / `defer { lease.leaseLeave(gate) }` across `drm_ops.vst`, `accel_svc.vst`, and `virtio_gpu.vst` produced `active_dmabufs=0`, `active_fences=0`, and `ledger_rem=0` on all 3 ISAs on the very first QEMU run.
5. **Real hardware VirtIO GPU `controlq` + IOMMU DMA worked cleanly on first attach.**
   - Negotiating `VIRTIO_F_ACCESS_PLATFORM` and switching between `dma.MemView.forPci(...)` and `dma.MemView.default64()` gave live `VIRTIO_GPU_CMD_GET_DISPLAY_INFO` (`ctrlq=ok`, `1280x800`) through real Intel VT-d (`amd64`) and ARM SMMUv3 (`arm64`) hardware IOMMUs as well as `riscv64`.

---

## 2. Compiler Bugs Found

**None.** Zero ICEs, zero miscompilations, and zero compiler bugs were encountered across all 5,016 LOC of new Track G1–G2 code, 14 probes, 50,000-iteration host fuzz, 27 `check/` models, and 3-ISA QEMU builds.

---

## 3. Language Ergonomics & Spec Feedback

### ERG-G-01 (P2): `@without(Cap)` transitivity across generic higher-order helpers and `fn` callbacks
- **Observation:** Marking `withFenceSignalCtx` or `fenceCompletePlaceholder` with `@without(exec_sched.Sleepable)` caused `vestrac` to reject calls to `gFences.withLock(...)`, `exec_sched.wchanWakeAll(...)`, `accel_lib.fenceCoreSignal(...)`, and indirect `fn() -> Unit` callbacks (`error[forbidden-capability]: a @without(Sleepable) function cannot call withLock, which is not` / `cannot make this indirect call`).
- **Context:** Because Vestra capability rows are closed, omitting `exec_sched.Sleepable` from `withFenceSignalCtx`'s closure signature ALREADY statically forbids calling any `using Sleepable` function (`[missing-capability]`). However, `@without(Sleepable)` is even stronger (it also forbids constructing/introducing `with Sleepable = ...` inside the call tree).
- **Suggestion (post-freeze RFD candidate):** Consider allowing generic higher-order functions like `SpinLock.withLock` to preserve `@without` polymorphism, or allowing `@without(C)` to be inferred/checked for pure non-generic helpers that neither take `using C` nor construct `C` (and allowing `@without(C)` on `fn` types).

### ERG-G-02 (P2): Compile-time `static` initializer evaluation time on nested `[T.empty(); N]` arrays
- **Observation:** With `5983672` evaluating `static` initializers during `check`, a `static` `SpinLock[AccelSvcState]` containing `[32]DrmClientSlot` × `[32]DrmSyncobjSlot` × `[16]DrmTimelinePt` (16,384 nested struct elements built via `[empty(); N]`) pushed `vestrac audit --target vestrabsd-amd64 --package packages/image` over 15 s (our previous `run_capture` timeout). Trimming the nested table to `16 × 16 × 8` (2,048 elements) and raising `run_capture`'s timeout to 60 s brought full 3-ISA `audit` back to 45 s.
- **Suggestion (compiler performance):** Evaluating `[expr; N]` in `ComptimeEvaluator` by computing `expr` once and storing a compact repeated/zero-filled representation (especially for `.bss`-eligible zero initializers) would noticeably speed up `vestrac check` / `audit` on kernel-sized static tables.

### ERG-G-03 (P2): Keyword collision with C/UAPI field names (`capability`)
- **Observation:** FreeBSD/DRM's `struct drm_get_cap` names its first field `capability`, which is a Vestra keyword (`error[syntax]: capability is a keyword, so it cannot be a name`). We renamed the field to `cap` in `@repr(C) struct DrmGetCap`. Minor friction only; noted in case escaped/raw identifiers are ever considered for C-ABI interop.

---

## 4. Tracked Workarounds

**None (`0` active workarounds).**

---

## 5. Summary Scorecard

| Metric | Value |
|---|---|
| Compiler ICEs / bugs | 0 / 0 |
| Active compiler workarounds | 0 |
| New unsafe discharges | **0** (`unsafe-audit.tsv` unchanged across 3 ISAs) |
| Track G1–G2 zero-unsafe ratio | **5,016 / 5,016 LOC (100.0%)** |
| Whole-kernel zero-unsafe ratio | **63,026 / 81,841 LOC (77.0%)** |
| Compiler probes | 14 / 14 passing (+2 new G2 probes) |
| Host fuzz iterations (`tests/host_g`) | 50,000 (0 panics) |
| `check/` concurrency models | 27 / 27 clean, 36 / 36 planted bugs caught (+2 new G2 models) |
| QEMU 3-ISA `./vb drmtest` | PASS on `amd64`, `arm64`, `riscv64` |
