# LLD: Sky1 Display Chain & Component Aggregation (`display-chain`)

*Milestone: Track G3 (prerequisite for M8). Triggers: **I** (multi-device display aggregation), **C** (component hot-detach teardown races). Hardware timing and bring-up rules cross-checked against AbyssBSD-v2 (`drivers/gpu/arm/linlondp`, `sky1-dp-tx`, `sky1-usbdp-phy`).*

## 1. Purpose

Model and drive the CIX Sky1 multi-block display pipeline (Linlon-D6 DPU `CIXH5010` + DisplayPort TX `CIXH502F` + USB-C/DP Combo PHY `CIXH2033` + Panel `CIXH5040` + Backlight `CIXH5041`) as a strictly zero-unsafe machine-graph component aggregate with seamless UEFI GOP hand-over, fence-synchronized zero-copy atomic scan-out, power island management (`display-dpu`), and safe mid-stream teardown if any single component detaches.

## 2. Vestra Types, Packages, & `forbid` Ceilings

| Layer | Package / Module | `forbid` Ceiling | Role |
|---|---|---|---|
| L2 | `packages/lib/accel` (`accel_lib`) | `RawMemory, Mmio, Asm, Extern` | `CompAgg` component aggregation state machine, Linlon-D6 1PPC timing validation (`linlonBsRegs`, `linlonDownscaleFits`), DP link calculation (`dpCalcLink`) |
| L4 | `packages/drivers/bus` (`drivers.sky1_display`) | `RawMemory, Mmio, Asm, Extern` | 5-component Sky1 display chain aggregate, seamless `simpledrm` GOP hand-over, `display-dpu` power island hold, zero-copy fence-synchronized atomic commit, mid-stream unbind |

### Component Aggregation State Machine (`accel_lib.CompAgg`)

```vestra
public const COMP_WAITING: UInt8 = 0  // one or more required members not yet attached
public const COMP_BOUND: UInt8   = 1  // all required members attached; DRM card0 published
public const COMP_TEARING: UInt8 = 2  // member detached; draining & unbinding aggregate
public const COMP_UNBOUND: UInt8 = 3  // aggregate torn down; safe for member free
```

- `CompAgg` tracks named required slots (`sky1-dpu`, `sky1-dptx`, `sky1-phy`, `sky1-panel`, `sky1-backlight`).
- The aggregate DRM card (`/dev/dri/card0`, driver `"sky1_dpu"`) publishes **only** when `attachedMask == requiredMask`.
- If any single component detaches (e.g., USB-C DP unplug or forced `disp` unbind), the aggregate transitions `COMP_BOUND -> COMP_TEARING -> COMP_UNBOUND` via its `core.lease` 10-step ending before the detaching component releases its state.

### Hardware Timing & Bring-Up Rules (Verified Against AbyssBSD-v2 `linlondp`)

- **Linlon-D6 1PPC limits (`accel_lib.linlonBsRegs`):** maximum single-link 1PPC pixel clock `600_000` kHz; interlaced and double-scan modes refused with `EINVAL`; field widths validated strictly (`hdisplay <= 8191`, `vdisplay <= 8191`, `hfp <= 4095`, `hbp <= 1023`, `hsw <= 1023`, `vfp <= 16383`, `vbp <= 255`, `vsw <= 255`) rather than truncated; `PROG_LINE = 4`, `PREFETCH_LINE = 5`.
- **Clock & downscale guard (`accel_lib.linlonDownscaleFits`):** `aclk` (800 MHz on Sky1) must satisfy integer horizontal/vertical downscale throughput bounds without floating-point arithmetic.
- **TBU / `aclk` rule:** `aclk` clocks the DPU translation buffer unit in front of `smmu1` and is never gated while scan-out is active; the `display-dpu` power island hold stays active across scan-out commits and releases only when idle or after teardown.

## 3. Zero-Copy Scan-Out & Fence Pipeline

- Atomic page-flip accepts a `dma-buf`-backed framebuffer (`core.accel_buf` `bufId`) plus an optional `inFenceId` (from Mali GPU or Linlon VPU) and produces a `vblank` `outFenceId` (`sync_file`).
- Execution path (`sky1DispAtomicCommit`):
  1. Validate commit purely via `accel_lib.kmsAtomicCheck(req)`.
  2. Enter `core.lease` gate (`leaseEnter`) and verify `compAggIsBound`.
  3. Acquire linear `power_islands.PowerHold` on `display-dpu` (guaranteed released via `powerRelease` along every path).
  4. Allocate `(vfence, vcomp)` via `accel_fence.fenceCreate` (`linear struct FenceCompleter` cannot leak).
  5. Wait for upstream `inFenceId`; if upstream failed (e.g., mid-stream GPU/VPU unbind), fail `vcomp` inside `withFenceSignalCtx` and return the error cleanly.
  6. Latch the shared `EngineBuffer` with **zero CPU copy** (`cpu_copy_bytes == 0`), record a handoff, release the previously scanned-out buffer reference, and signal `vcomp` inside `withFenceSignalCtx`.
- On initial bind, `accel_core.accelDrmHandoverFwfb(newOwner: "sky1_dpu")` seamlessly retires UEFI GOP `simpledrm` so `/dev/dri/card0` transitions cleanly without flicker.

## 4. Ownership, Lifetimes, & Lock Ordering

- Lock rank: `RANK_GPU (35)` on `gSky1Disp`; never acquired while holding `RANK_FENCE (38)`.
- `PowerHold` and `FenceCompleter` are both `linear struct` types checked by `vestrac` at compile time.
- Forced mid-stream unbind (`sky1DisplayUnbind`) runs `lease.leaseEnd(lid, cause: .gone)`, revoking `/dev/dri/card0`, dropping the pinned scan-out buffer reference, transitioning `CompAgg` to `COMP_UNBOUND`, and asserting `ledger_rem == 0`.

## 5. Failure Handling

- Invalid modes/timings/surfaces throw typed `errno.Errno` (`EINVAL`, `ERANGE`, `EOVERFLOW`).
- Detached aggregate or closed lease gate returns `ENXIO` to open `/dev/dri/card0` FDs without panicking or leaking `dma-buf`/fence references.

## 6. Verification Plan

- Host unit tests & 50k fuzz (`tests/host_g`): `CompAgg` bind/partial/detach/rebind lifecycles, `linlonBsRegs` field overflow rejection, `linlonDownscaleFits`, and DP link calculation.
- `check/` Model 31 (`display_comp_teardown`): verifies atomic commit vs concurrent member detach (+ planted bug caught).
- 3-ISA QEMU verification (`./vb heterotest`): 5/5 component bind, seamless GOP hand-over (`fwfb_handed_over=1`), GPU `in_fence` -> DPU `out_fence` `kqueue` wakeup, and live mid-stream unbind (`ENXIO`, `ledger_rem == 0`).

## 7. Non-Goals

- Dual-pipeline 2PPC composition (> 600 MHz), HDCP, and DisplayPort MST daisy-chaining.
