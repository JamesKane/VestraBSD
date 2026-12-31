# Milestone Retrospective: Track G3–G4 & Milestone M8 (Sky1 Display Chain, Mali-G720 CSF GPU, & Heterogeneous Proof)

*Published: 2026-12-31 — Feedback to the Vestra Language Team (Charter D17).*

## Toolchain Snapshot

- **Vestra commit:** `d85b0f0` (`main`)
- **Host OS / Arch:** Fedora Linux `x86_64` (`vestrac` built in `--release` mode)
- **Targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (plus host `x86_64-linux` for `tests/host_g4`, `check/`, and 16/16 compiler probes)
- **Kernel footprint after G3–G4–M8:** 94,976 LOC across 42 kernel+`check/` packages + 6 loadable `.ko` modules, 0 `.S` files, **75,743 zero-unsafe LOC (79.7%)**, **0 new unsafe discharges in `unsafe-audit.tsv` across all 3 ISAs** (7,000+ new G3/G4/M8 LOC at **100.0% zero-unsafe**)

---

## 1. What Went Well

1. **A full register-faithful Arm Mali-G720-Immortalis CSF GPU driver (`panthor_lib` + `drivers.panthor` + `panthor.ko`) compiled at 100% zero-unsafe with zero `unsafe-audit.tsv` drift.**
   - Writing the entire hardware engine (`packages/lib/panthor`: 4-level LPAE MMU, untrusted `mali_csffw.bin` parser, 64-bit CSF ring builder, v3/v4 shared interface, 10 ms turn scheduler with 100 ms starvation boost, 5 s watchdog with `AT_ONCE = 4`, and register-faithful CSF+LPAE simulator) in a `forbid RawMemory, Mmio, Asm, Extern` Layer 2 package meant the exact same code ran in kernel space across all 3 ISAs AND in native host unit + 50,000-iteration fuzz tests (`tests/host_g4`).
   - In Layer 4 (`packages/drivers/bus/src/panthor.vst`), backing the simulator's `PanthorPhys` protocol over `core.dma` (`dmaReadU8`/`dmaWriteU8`) and `core.accel_buf` (`bufRead`/`bufWrite`) completely eliminated raw pointer casts — even for 4-level GPU page-table walks and user BO memory reads/writes.
2. **Factoring `archSmcCall` on `arm64` out of `archSmpStartCpu` added zero new `unsafe-audit.tsv` entries.**
   - Reusing the existing audited `smc #0` site in `packages/arch/src/platform_hw.vst` provided real ARM64 SCMI/PSCI SMC transport for Sky1 without expanding the audited unsafe surface.
3. **Vestra's move/borrow checker caught real accidental struct moves inside `SpinLock.withLock` closures.**
   - When reading `st.info` (`GpuInfo`, a non-`Copy` struct containing `[4]UInt32`) or `pt.extents[i]` out of a `SpinLock`-guarded `inout` state inside `withLock({ st => ... })`, `vestrac` immediately rejected implicit moves (`[use-after-move]`) and required explicit `copy` or field projection. That eliminated partial-state corruption inside spinlock critical sections at compile time.
4. **Protocol-generic hardware abstraction (`PanthorRegs`, `PanthorDelay`, `PanthorTables`, `PanthorShared`, `PanthorPhys`) worked smoothly with zero runtime overhead.**
   - `panthor_lib` parameterized every hardware sequence (`probe`, `softReset`, `l2PowerUp`, `mmuMap`, `mmuEnable`, `csfCsg`, etc.) over protocols, letting the kernel bind `PtRegAdapter`/`PtVmTableAdapter`/`KernelPhysBridge` and `tests/host_g4` bind `SimHostRegs`/`HostRam` with static dispatch and zero dynamic allocation.
5. **3-ISA QEMU testing (`riscv64` TCG) caught a genuine physical-address recycling bug in `gPhysTbl`.**
   - Running the full AbyssBSD-derived `pt_job` suite on `riscv64` exposed stale `PHYS_BUF` extents colliding with recycled `dmaAllocCoherent` pages across consecutive `pt_job` invocations; evicting overlapping extents in `physRegDma` and unregistering dropped `bufId`s in `ptDropVmLocked` fixed it cleanly across all 3 ISAs.

---

## 2. Compiler Bugs Found

**None.** Zero compiler ICEs, zero miscompilations, and zero compiler bugs were encountered across 7,000+ new LOC of G3/G4/M8 code, 6 loadable `.ko` modules, 50,000-iteration host fuzzing, 34 `check/` concurrency models, and 3-ISA QEMU verification.

---

## 3. Language Ergonomics & Spec Feedback

### ERG-M8-01 (P2): `MutSpan[T]` lacks `.span()` read-only view conversion and `.sliceMut(from:to:)`
- **Observation:** In `packages/drivers/bus/src/panthor.vst` and `packages/lib/panthor/src/sim.vst`, helper functions that read little-endian integers (`uRd32(_ b: Span[UInt8], ...)`) cannot be called directly with an `inout MutSpan[UInt8]` argument because `MutSpan[T]` does not have a `.span()` method to borrow a read-only `Span[T]`, nor `.sliceMut(from:to:)` for chunked sub-writes.
- **What we did:** Added tiny `mRd32`/`mRd64` wrappers accepting `MutSpan[UInt8]` in `panthor.vst` and used a 64-byte stack staging buffer in `simVaRead`.
- **Suggestion:** Adding a zero-cost read-only `func span() -> Span[T]` (or implicit `MutSpan[T]` -> `Span[T]` reborrow) and `inout func sliceMut(from: Int, to: Int) -> MutSpan[T]?` to the stdlib would cut boilerplate in binary protocol/ioctl decoders.

### ERG-M8-02 (P2): `let _ = param` on a `read` non-`Copy` parameter triggers `[move-out-of-borrow]`
- **Observation:** In three driver init functions (`sky1DisplayInit(_ g: graph.Graph)`, `panthorInit`, `sky1MediaInit`) and `modules/panthor/src/impl.vst` (`fillOps(_ kap: kapi.Kapi, ...)`), writing `let _ = g` out of Rust/C habit fails with `cannot move out of 'read' parameter`. As the compiler team previously clarified for `ERG-K-05`, unused parameters produce no warning in Vestra, so deleting `let _ = g` is the idiomatic solution.
- **Suggestion:** A short hint on `[move-out-of-borrow]` when the target is `let _ = <param>` (e.g. "unused parameters do not warn; remove `let _ = ...`") would help newcomers coming from Rust/Swift.

### ERG-M8-03 (P2): Optional fixed-size array syntax (`([8]UInt32)?` vs `[8]UInt32?`)
- **Observation:** `[8]UInt32?` parses as an array of 8 optional `UInt32`s rather than an optional `[8]UInt32`, requiring parentheses `([8]UInt32)?` or `throws(errno.Errno) -> [8]UInt32`. Using `throws(errno.Errno) -> [8]UInt32` turned out cleaner anyway (`sky1SyscFromPairs`).

---

## 4. Tracked Workarounds

**None (`0` active workarounds).**

---

## 5. Summary Scorecard

| Metric | Value |
|---|---|
| Compiler ICEs / bugs | 0 / 0 |
| Active compiler workarounds | 0 |
| New unsafe discharges | **0** (`unsafe-audit.tsv` locked at 156 entries across 3 ISAs) |
| G3 / G4 / M8 new code zero-unsafe ratio | **~7,000 / ~7,000 LOC (100.0%)** (`panthor.ko` `impl.vst` also 100% zero-unsafe) |
| Whole-kernel zero-unsafe ratio | **75,743 / 94,976 LOC (79.7%)** across 42 packages + `check/` |
| Loadable `.ko` modules audited | **6 / 6** (`vb_preload_drv`, `vb_sample_drv`, `vb_dep_drv`, `vb_sample_fs`, `vb_bad_abi`, `panthor`) with 0 unsafe discharges in `impl` |
| Compiler probes | **16 / 16 passing** |
| Host fuzz iterations (`tests/host_g4`) | 50,000 (0 panics across `fwParse`, Linlon-D6, Media/NPU, QoS, `mmuLockaddr`, `sky1Harvested`) |
| `check/` concurrency models | **34 / 34 clean, 43 / 43 planted bugs caught** (+4 new models: 31–34) |
| QEMU 3-ISA `./vb panthtest` | **PASS** on `amd64`, `arm64`, `riscv64` |
| QEMU 3-ISA `./vb heterotest` | **PASS** on `amd64`, `arm64`, `riscv64` |
| Cross-subsystem regressions | `./vb drmtest amd64`, `./vb modtest amd64`, `./vb powertest amd64` **PASS** |
