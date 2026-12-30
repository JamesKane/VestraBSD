# Milestone M3 Retrospective: Disks and Files

- **Date:** 2026-12-30
- **Vestra commit:** **`2224998`** (`vestrac 0.5.0-phase5`, release build, with M0+M1 fixes `e4fcccf`/`9eba882`/`802f4fb`)
- **Host environment(s):** Fedora Linux 45 `x86_64` (Swift 6.3.1 via swiftly, LLVM/Clang 23.1.8, LLD 23.1.8, QEMU 11.1.3)
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (4-CPU SMP booting root-on-UFS2 + ESP `msdosfs` over PCIe `virtio-blk` + `virtio-rng` under stock `loader.efi` in QEMU)
- **VestraBSD packages built:** 25 kernel packages (+9 new packages in M3: `lib/{lease,epoch,geom,fs_ufs,fs_msdos}`, `drivers/bus`, `services/{geom,fs_ufs,fs_msdos}`), zero-unsafe stateless model checker (`check/`, 12 models / 18 planted bugs), and 4 native host unit + fuzz test suites (`host_foundation`, `host_m1`, `host_m2`, `host_m3` including 100k parser mutation fuzz runs) — **37,604 lines of pure Vestra in kernel+check (+10,121 LOC in M3; 39,758 LOC including host tests & probes), 0 `.S` assembly files**
- **`vestrac audit` summary:** `unsafe-audit.tsv` locked across all 3 ISAs — **0** unsafe/asm/linkage discharges in all **22,083 LOC** (58.7% of the entire kernel + model checker!) of zero-unsafe packages (`platform`, `abi`, all 11 `lib/*` packages, `machine`, **all L4 drivers `drivers/bus`**, **all L5 services `services/{geom,fs_ufs,fs_msdos,vfs,proc}`**, `contract/syscall`, `check`); **974+** cumulative compiler invocations logged via `VESTRAC_LOG` (+380+ runs in M3), **0 compiler crashes / ICEs**, **0 miscompilations**.

---

## 1. What Went Well

M3 delivered the first real hardware drivers and persistent crash-consistent storage stack in VestraBSD — PCIe ECAM + MSI-X/INTx, `virtio-blk`, `virtio-rng`, ten-step `Lease` + `Gate` + `[Brand]` device teardown, DMA bounce loans + frame quarantine, GEOM storage graph (`DISK`/`MD`/`PART`/`LABEL`, GPT/MBR tasting, `gpt/<label>`, orphan/spoil, `kern.geom.confxml`), lock-free Epoch/SMR name cache, unified L3 page cache + shrinkers, FreeBSD 16 UFS2 (Castagnoli CRC32C check-hashes, exact tail fragments + promotion, single/double indirect, ordered metadata + `VIRTIO_BLK_T_FLUSH` barriers, SU+J recovery), and ESP `msdosfs` (FAT12/16/32) — passing forced 4-CPU unbind, bidirectional UFS2/ESP round-trip with stock FreeBSD 16.0-CURRENT `fsck_ffs -p` + `fsck_ffs -f -n`, and 3× random QEMU `SIGKILL` power-cut recovery on **all 3 ISAs (`amd64`, `arm64`, `riscv64`)**:

1. **Zero-unsafe L4 drivers and L5 storage/filesystems worked on the first architecture pass:**
   Every single line of **L4 `packages/drivers/bus`** (1,614 LOC: PCIe ECAM, MSI-X + INTx fallback, `virtio-blk`, `virtio-rng`) and **L5 storage/filesystems** (`svc_geom` 840 LOC, `svc_ufs` 1,514 LOC, `svc_msdos` 509 LOC, `vfs` 3,140 LOC) plus all 5 new pure parsers/state machines (`lib/{lease,epoch,geom,fs_ufs,fs_msdos}`, 2,762 LOC) compiled cleanly under **`forbid RawMemory, Mmio, Asm, Extern`**. Zero raw pointers, zero volatile casts, zero inline assembly in any driver or filesystem.
2. **`linear struct` statically eliminated resource/DMA/BIO/token leaks at compile time:**
   M3 introduced four production `linear struct` types across L3/L4/L5:
   - `lease_core.GateToken` (must call `leave` / `consume()` on every exit path, including `throws(Errno)`)
   - `epoch_smr.EpochToken` (must exit read-side critical section before returning)
   - `core.dma.DmaLoan` (every `virtio-blk` / `virtio-rng` DMA transfer must settle `completeRead`/`completeWrite`/`abort` and unpin its bounce buffer — impossible to leak a DMA grant on an error path!)
   - `svc_geom.BioRequest` (every GEOM I/O must call `bio.complete(...)` on every normal or error path)
   The compiler caught multiple real early-return leak paths during authoring before the kernel ever booted!
3. **`using exec_sched.Sleepable` propagated automatically across the entire storage call graph:**
   When VFS operations gained disk-blocking UFS2/msdosfs paths in M3, adding `using exec_sched.Sleepable` caused `vestrac` to pinpoint every single caller in `vfs`, `proc.exec`, and `contract_syscall` that could now sleep — guaranteeing no spinlock-held or IRQ-context caller could accidentally invoke disk I/O.
4. **Scoped `with RawMemory` escape checking (`§5.4 [view-escapes]`) protected direct-mapped bounce frames:**
   When moving 4 KiB page-cache bounce buffers off the kernel stack into temporary physical frames in `core.page_cache`, Vestra's escape checker refused to let `Span`/`MutSpan` views escape the `with RawMemory` block past `defer { frameFree(...) }`, forcing tight lifetime scoping automatically.
5. **100% pure Vestra — STILL ZERO `.S` files across 37.6k LOC and 3 ISAs:**
   Even adding ARM64 `dc civac` + `dsb sy` non-coherent DMA cache maintenance and per-ISA PCI INTx/MSI-X IRQ wiring stayed cleanly inside audited inline `asm` in `packages/arch/src/platform_hw.vst`.
6. **Zero-unsafe `check/` model checker scaled smoothly to 12 models / 18 planted bugs (100% caught):**
   M3's three new models (`LeaseGateEndingModel`, `EpochSmrModel`, `GeomOrphanIoModel`) verified ten-step teardown, wait-for-drain, grace-period reclamation, and GEOM orphan/spoil cascades in pure zero-unsafe Vestra before any driver ran on QEMU.

---

## 2. Compiler Bugs & Codegen Issues Hit (Fedora / Freestanding)

**Highlight:** M3 hit **zero compiler crashes (ICEs)** and **zero miscompilations** across 37.6k LOC, 25 packages, and 3 freestanding ISAs. M3 uncovered **one rank-2 polymorphism type-checker bug (`BUG-M3-01`)** and re-confirmed the high impact of M2's stack-coloring gap (`BUG-M2-01`) on 16 KiB kernel stacks:

| ID | Host / Target | Phase | Summary | Minimal Repro | Workaround | Upstream Status |
|---|---|---|---|---|---|---|
| `BUG-M3-01` | All / All 3 ISAs | Sema (rank-2 type checker) | **Cannot forward a rank-2 `[Brand]` closure parameter directly to another function expecting an identical rank-2 `[Brand]` closure** — produces a self-contradictory `[type-mismatch]` error comparing identical printed types (missing alpha-equivalence for rank-2 type parameters when forwarded) | See minimal repro below (`withOuter` forwarding `body: linear [Brand](BrandedLease[Brand]) -> R` to `withInner`) | Invoked `body(lease_core.BrandedLease(leaseId: leaseId))` directly in `core.lease.withBrandedLease` instead of forwarding `body` to `lease_core.withBrandedLease` (`VB-WORKAROUND-07`) | Open |
| `BUG-M2-01` | All / All 3 ISAs | Codegen (`VestraLLVM` IR lowering) | Carried over from M2: **No `llvm.lifetime.start`/`end` for block-scoped locals + value-copy temporaries on large structs**, causing 16 KiB kernel stack overflows during deep storage/execve chains (`geomTaste` hit **29.3 KiB** from 3 stacked `PartTable` temporaries; `handleExecve -> buildExecImage -> mapElfImage -> fetchPageViaPager` hit `#DF` on `amd64`; `bootstrapSystem -> procLaunchInit -> buildExecImage -> ufsReadInode -> diskReadIntoBuf` exceeded 16 KiB by 224 B on `arm64`/`riscv64`) | See M2 retrospective `BUG-M2-01` + `PartTable.empty()` / `StringVec` value copies | In-place `resetPartTable(&out)`, `inout` for `PartTable`/`StringVec`, direct-mapped physical bounce frames in `core.page_cache`, 512 B leaf chunks in `geom`/`ufs`/`msdos`, and `@inline(.never)` annotations (`VB-WORKAROUND-06`) | Open |

### Minimal Repro for `BUG-M3-01` (Rank-2 `[Brand]` closure forwarding)

```vestra
public struct BrandedLease[Brand] {
    public let leaseId: UInt32
}

public func inner[R: Escapable](
    _ leaseId: UInt32,
    _ body: linear [Brand](BrandedLease[Brand]) -> R
) -> R {
    body(BrandedLease(leaseId: leaseId))
}

public func outer[R: Escapable](
    _ leaseId: UInt32,
    _ body: linear [Brand](BrandedLease[Brand]) -> R
) -> R {
    // Fails with:
    // error[type-mismatch]: cannot assign value of type
    //   @nofp nonescaping linear [Brand](BrandedLease[Brand]) -> R
    // to expected type
    //   @nofp nonescaping linear [Brand](BrandedLease[Brand]) -> R
    inner(leaseId, body)
}
```

**Expected per `SPEC.md`:** Forwarding a rank-2 polymorphic function value `body` to a parameter with an alpha-equivalent rank-2 signature should type-check cleanly.

---

## 3. Language Friction & Ergonomics

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| `ERG-M3-01` | §11, §10 | Workspace-wide (`25` packages) | Escalated from `ERG-M2-03`: `vestrac check --all-targets` across 25 packages now takes **~110 seconds** on release `vestrac` (was 16s at 9 pkgs in M1, 50s at 16 pkgs in M2) because upstream packages (`foundation`, `arch`, `core`, `vfs`, `geom`, `ufs`) are re-checked from scratch for every downstream package and large `[T; N]` static tables (`UfsMountData` 160 KiB, `MsdosMount` 80 KiB, `VfsState` 512 slots) are materialized element-by-element at comptime | **Critical for M4** (will exceed 3+ min at 35+ packages without caching) | (1) Cache checked dependency package artifacts across workspace `vestrac check`; (2) represent uniform `[v; N]` zero/constant repeat literals symbolically in comptime/MIR |
| `ERG-M3-02` | §13.2 | `packages/services/vfs/src/vnode.vst` | No module import aliasing (`import svc_ufs.ufs as ufs_mount` is unsupported), so sibling library and service packages (`fs_ufs` vs `svc_ufs`) cannot share a leaf module name like `ufs` and must pick distinct leaf names (`fs_ufs` vs `svc_ufs.ufs_fs`) | Low (easy naming convention once known) | Optional `import pkg.mod as alias` post-freeze |
| `ERG-M3-03` | §5.2, §5.7 | `packages/lib/geom/src/geom_part.vst`, `packages/services/proc/src/exec.vst` | Large structs containing fixed arrays (`PartTable` ~4 KiB, `StringVec` ~1.2 KiB, `Ufs2Dinode` 256 B) default to affine (requiring `derive(Clone) for T`), and assigning `out = PartTable.empty()` materializes a full-size stack temporary before copying into `out` — compounding `BUG-M2-01` on 16 KiB kernel stacks | Medium (recurring pattern in freestanding kernels) | Copy-elision / placement initialization (`RVO` / direct-init into `inout`) for `out = T.empty()`, plus `BUG-M2-01` lifetime markers |
| `ERG-M3-04` | §5.5 | `packages/core/src/lease.vst` | Passing a `linear` closure (`body: linear () -> R`) into a fallible wrapper (`withLease(...) throws(Errno)`) fails linearity checking when the wrapper returns early on `ENXIO` without invoking `body` — requiring `sink nonescaping ()` (affine) instead of `linear` | Low (spec is right — `linear` means *exactly once*, affine means *at most once*!) | Good spec behavior; worth a brief note in `PRIMER.md` contrasting `linear` vs affine closures for fallible `with*` wrappers |

---

## 4. Diagnostics, Stdlib & Tooling Feedback

- **Refusal log (`VESTRAC_LOG` / `./vb retro log`):** **974** cumulative runs across M0–M3 (+380 runs in M3), 191 total with errors (including automated negative compiler probe runs). Zero crashes, zero hangs, zero ICEs.
  - High-value compiler catches during M3:
    - `[linear-not-consumed]` caught uncompleted `BioRequest`, `DmaLoan`, and `GateToken` values on error/early-return branches in `virtio_blk`, `virtio_rng`, `svc_geom`, and `core.lease`.
    - `[missing-capability]` caught every VFS/proc/syscall caller missing `using exec_sched.Sleepable` once UFS2/GEOM I/O was wired in.
    - `[view-escapes]` caught `Span`/`MutSpan` views attempting to escape `with RawMemory` blocks in `core.page_cache`.
    - `[forbidden-capability]` enforced zero-unsafe across all 9 new L4/L5/lib packages automatically.
- **Check & build performance:**
  - Single-ISA `vestrac build` (compiling all 25 packages into `vestra.o` + `ld.lld` + `CheckLinked`): **~5–6 seconds** on release `vestrac` `2224998` — still remarkably fast!
  - Full `./vb check` (`vestrac check --all-targets` × 25 packages + `vestrac audit` × 3 ISAs): **~110 seconds** (dominated by quadratic re-checking of dependency packages without workspace cache).

---

## 5. Active Workarounds Carried Forward

| Workaround ID | Location(s) | Reason | Removal Trigger |
|---|---|---|---|
| `VB-WORKAROUND-05` | `packages/lib/*/Vestra.toml`, `packages/contract/syscall/Vestra.toml` | `ERG-M1-05` / `ERG-M2-05`: single-segment package names | Optional dotted package namespaces in `Vestra.toml` |
| `VB-WORKAROUND-06` | `packages/services/{vfs,geom,fs_ufs,fs_msdos,proc}`, `packages/core/src/page_cache.vst` | `BUG-M2-01`: missing `llvm.lifetime.start`/`end` & no placement-init for `out = T.empty()` caused oversized stack frames on 16 KiB kernel stacks | Emit `llvm.lifetime.start`/`end` for lexical-scope locals & placement-init in `VestraLLVM` |
| `VB-WORKAROUND-07` | `packages/core/src/lease.vst` (`withBrandedLease`) | `BUG-M3-01`: rank-2 `[Brand]` closure parameter cannot be forwarded directly to `lease_core.withBrandedLease` | Fix alpha-equivalence when forwarding rank-2 polymorphic function values |

---

## 6. Prioritized Recommendations for the Vestra Team

### P0 — Compiler bugs / target blockers
- **Zero P0 blockers!** Release `vestrac 2224998` compiled 37,604 LOC across 25 packages and 3 freestanding ISAs with zero ICEs and zero miscompilations, running root-on-UFS2 + ESP `msdosfs` + zero-unsafe PCIe `virtio-blk`/`virtio-rng` cleanly under random `SIGKILL` power cuts.

### P1 — High-impact bugs, codegen & build performance
1. **Workspace-level checked-package caching & symbolic `[v; N]` repeat literals (`ERG-M3-01`):** Now our #1 developer-velocity bottleneck — `./vb check` climbed from 16s (M1) → 50s (M2) → ~110s (M3). Caching checked dependency packages across workspace runs will drop M3/M4 `./vb check` back under 15s.
2. **Emit `llvm.lifetime.start`/`end` for lexical-scope locals + placement-init (`BUG-M2-01`):** Directly prevented 3 separate 16 KiB kernel stack overflows in M3 (`geomTaste`, `execve`→`fetchPageViaPager`, and `arm64`/`riscv64` `boot_stack` during root-on-UFS2 init). Also consider a compile-time `-Wframe-larger-than=<bytes>` / `[build] max-frame-size` warning.
3. **Fix rank-2 `[Brand]` closure forwarding alpha-equivalence (`BUG-M3-01`):** Small, localized type-checker fix with the 20-line repro above.

### P2 — Language / Spec RFD candidates (post-freeze)
1. **Module import aliasing (`import pkg.mod as alias`, `ERG-M3-02`).**
2. **Raw string literals (`r"""..."""`) for `asm` blocks (`ERG-M1-02`).**
3. **Dotted package namespaces (`ERG-M1-05`).**
