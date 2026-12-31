# LLD: Arm Mali-G720-Immortalis CSF GPU Driver (`panthor`)

*Milestone: Track G4 (hardware-faithful Mali-G720 CSF driver, cross-checked directly against AbyssBSD-v2's BSD-2-Clause `drivers/gpu/arm/panthor/{hw,driver}` and Collabora's MIT Panthor 1.6 UAPI). Triggers: **I** (Panthor 1.6 DRM UAPI + dynamic `panthor.ko` module boundary), **C** (10 ms turn scheduler, 5 s watchdog, MMU fault lock ordering, hang recovery, 50 ms idle autosuspend), **D** (Sky1 5-step power/reset/RCSU sequence, 4-level LPAE GPU MMU isolation, never freeing mapped memory while a stuck GPU runs).*

## 1. Purpose

Implement a complete, hardware-faithful, strictly zero-unsafe native Vestra Arm Mali-G720-Immortalis (`CIXH5000`) Command Stream Frontend (`panthor`) GPU driver across Layer 2 (`packages/lib/panthor`), Layer 4 (`packages/drivers/bus/src/panthor.vst`), and Layer 7 (`modules/panthor/panthor.ko`), adding **zero** new `unsafe-audit.tsv` entries across all three ISAs (`amd64`, `arm64`, `riscv64`).

## 2. Vestra Types, Packages, & `forbid` Ceilings

| Layer | Package / Module | `forbid` Ceiling | Role |
|---|---|---|---|
| L1 | `packages/arch` (`arch.platform_hw`) | Audited L1 (0 new entries) | `archSmcCall` on `arm64` (reuses existing `smc #0` primitive), `archDelayUs` |
| L2 | `packages/machine` (`machine.{graph,fdt}`) | `RawMemory, Mmio, Asm, Extern` | `BLK_GPU`, `BLK_RESET`, `BLK_POWER`, FDT `arm,mali-valhall-csf` recognition, Sky1 `CIXH5000`/`CIXHA020` metadata |
| L2 | `packages/lib/panthor` (`panthor_lib`) | `RawMemory, Mmio, Asm, Extern` | Register map, probe/harvesting, Sky1 coherency & `SYSC_ALLOC`, soft reset / L2 power / cache flush, 4-level AArch64 LPAE GPU MMU, untrusted `mali_csffw.bin` parser + synthetic v3.13.0 builder, 64-bit CSF ring instruction & 16-word job encoder, CSF v3.x/v4.x shared interface, 10 ms `plan` turn scheduler (100 ms starvation boost), 5 s `watch` watchdog (`AT_ONCE = 4`), and register-faithful `PanthorSim` CSF + LPAE simulator |
| L4 | `packages/drivers/bus` (`drivers.panthor`) | `RawMemory, Mmio, Asm, Extern` | Full Panthor 1.6 driver (`/dev/dri/renderD128`), Sky1 5-step power sequence, lazy MCU boot, 50 ms idle autosuspend/resume, per-file VMs + `VM_BIND`, groups/queues/rings, tiler heaps with `CS_TILER_OOM` growth, MMU fault AS disable before core lock, hang recovery, M8 zero-copy composite (`0x5f`), `dev.panthor.0.*` sysctls |
| L7 | `modules/panthor` (`panthor.ko`) | `RawMemory, Mmio, Asm, Extern` (in `impl.vst`) | Loadable W^X `.ko` module dynamically attaching/detaching `panthor0` via `kapi.kldCallSym` with `ledger_rem == 0` |

Key value types (`packages/lib/panthor/src/panthor.vst`):
- `PT_GRP_CREATED = 0`, `PT_GRP_ACTIVE = 1`, `PT_GRP_TERMINATED = 2`
- `PT_PWR_OFF = 0`, `PT_PWR_ON = 1`, `PT_PWR_FAULTED = 2`, `PT_PWR_CLOSED = 3`
- `PT_LOOK_IDLE = 0`, `PT_LOOK_UNTIL = 1`, `PT_LOOK_OVERDUE = 2`
- `PT_FW_CACHE_NONE = 0`, `PT_FW_CACHE_CACHED = 1`, `PT_FW_CACHE_UNCACHED_COH = 2`, `PT_FW_CACHE_CACHED_COH = 3`
- `PanthorRegs` / `PanthorTables` / `PanthorShared` / `PanthorPhys`: protocol-based zero-unsafe abstractions allowing real Sky1 `mmio.LiveRegs` and `PanthorSim` (backed by zero-unsafe `core.dma` + `core.accel_buf` handles) to run identical driver logic on `amd64`, `arm64`, and `riscv64`.

## 3. Sky1 Hardware Facts & 5-Step Power-On Sequence (Verified Against AbyssBSD-v2)

- **Hardware identity:** `CIXH5000`, `GPU_ID = 0xC8700008` (Arch 12.8 rev 7, Mali-G720-Immortalis), `L2_FEATURES = 0x8130306`, `TILER_FEATURES = 0x809`, `MEM_FEATURES = 0x301`, `MMU_FEATURES = 0x2830` (48-bit GPU VA, 40-bit PA), `AS_PRESENT = 0xff`, `shader_present = 0x550555` (10 cores masked by `RCSU_FUSES` `0x304` bits `[27:4]`), RCSU `0x15000000`, GPU `0x15010000`, S5 reset `0x16000000`, GSIVs `0x10D` JOB / `0x10E` MMU / `0x10F` GPU.
- **Strict 5-step power-on order (hardware faults/SErrors if violated):**
  1. SCMI power domain 21 ON via TF-A SMC `0xC2000001` (shmem `0x84380000`).
  2. SCMI clocks `gpu_clk_core` (31), `gpu_clk_stacks` (32), `gpu_clk_200M` (272), `gpu_clk_400M` (30) enabled.
  3. `GPUP` (`CIXH5001`) `_PR0._ON` unconditionally (even when `_STA` reads on), enabling RCSU `PGCTRL` power gates and SRAM memory repair (`DMRP`).
  4. S5 reset controller `0x16000000` line 9 pulsed 20 µs. **Never pulse `gpu_rcsu_reset` (119).**
  5. RCSU `PGCTRL` (`0x218`) bit 0 set to enable Q-channel clock gating.
- **Coherency & System Cache:** Non-coherent CPU mappings + `COHERENCY_ACE_LITE | (coherency_features & COHERENCY_SHAREABLE_CACHE)`. `SYSC_PBHA_OVERRIDE3 = 0x22000000` and `SYSC_ALLOC[0..7]` programmed before L2 power-up. Firmware shader power-off timer set to 30 minutes (`SHADERS_OFF_US = 30 * 60 * 1_000_000`, matching AbyssBSD-v2's Sky1 hardware finding).

## 4. Panthor 1.6 UAPI & Syncobj Contract

- Driver-private ioctls (`'d'`, `0x40..0x4e`): `DEV_QUERY` (`0x40`: `GPU_INFO`, `CSIF_INFO`, `TIMESTAMP_INFO`, `GROUP_PRIORITIES_INFO`), `VM_CREATE` (`0x41`), `VM_DESTROY` (`0x42`), `VM_BIND` (`0x43`: `MAP`, `UNMAP`, `SYNC_ONLY`, sync/async), `VM_GET_STATE` (`0x44`), `BO_CREATE` (`0x45`), `BO_MMAP_OFFSET` (`0x46`), `GROUP_CREATE` (`0x47`), `GROUP_DESTROY` (`0x48`), `GROUP_SUBMIT` (`0x49` with binary & timeline sync ops), `GROUP_GET_STATE` (`0x4a`), `TILER_HEAP_CREATE` (`0x4b`), `TILER_HEAP_DESTROY` (`0x4c`), `BO_SET_LABEL` (`0x4d`), `SET_USER_MMIO_OFFSET` (`0x4e`), plus M8 zero-copy composite (`0x5f`).
- `LATEST_FLUSH_ID` read-only `mmap` page at `USER_MMIO_64 = 1 << 56` (default) or `USER_MMIO_32 = 1 << 43`.
- Sysctls: `hw.dri.2.{name,busid}` and `dev.panthor.0.{mcu,power,resets,test_hang,mcu_boot}`.

## 5. Ownership, Lifetimes, Lock Hierarchy, Scheduling, & Recovery

- **Lock order:**
  1. `powerLock` (sleep lock): serializes lazy MCU boot, runtime power-on, and 50 ms idle autosuspend.
  2. `coreLock` (sleep lock): protects VMs, groups, queues, CSG/AS slots, and firmware state.
  3. `stateLock` (`RANK_GPU = 35`): protects status snapshots, pending faults/hangs, and wait notifications.
- **MMU fault lock-ordering invariant:** On an MMU fault, the fault handler disables the faulting AS slot (`mmuDisable`) **before** acquiring `coreLock`, preventing deadlock with a thread holding `coreLock` while waiting on the stalled firmware.
- **Memory safety invariant:** GPU-mapped BOs, page tables, rings, suspend buffers, and tiler heap chunks are never freed while mapped on an active GPU or if `softReset` fails (`stuck == true`, retained in quarantine).
- **10 ms Turn Scheduler (`panthor_lib.plan`):** Rotates equal-priority groups every 10 ms; idle resident groups stay ahead of equals for low-latency bursts; a starved lower-priority group (waiting ≥ 100 ms) leads ahead of all non-realtime groups for one turn (at most once per 100 ms).
- **5 s Watchdog (`panthor_lib.watchLook`):** Advances only when resident and not `heldBack` (by a higher user priority or ≥ 4 higher-CSG-priority busy groups). Overdue groups terminate with `STATE_TIMEDOUT (0x1)` without resetting the GPU.
- **50 ms Idle Autosuspend & Hang Recovery:** After 50 ms idle, resident groups suspend to their suspend buffers, L2 flushes (`SUSPEND`), MCU halts & stops, AS slot 0 unbinds, L2 powers down, soft reset runs, and the `gpu-mali` power hold releases. Unexpected `MCU_STATUS != 1`, unanswered ping, or `CS_UNRECOVERABLE (0x41)` triggers reset-before-fail recovery marking on-firmware groups `STATE_TIMEDOUT | STATE_INNOCENT (0x5)` while preserving suspended groups.

## 6. Verification Plan

- Host unit tests & 50,000-iteration fuzz (`tests/host_g4`): probe/harvesting, soft reset/L2/flush, 4-level LPAE MMU, untrusted `mali_csffw.bin` parser, CSF ring & v3/v4 shared interface, `plan` fairness & starvation, `watch` & `heldBack`, and `PanthorSim`.
- `check/` Models 33 & 34:
  - Model 33 (`panthor_fault_lock_order`): proves AS disable before `coreLock` prevents deadlock (+ planted bug caught).
  - Model 34 (`panthor_hang_recovery`): proves reset-before-failing-jobs and retaining memory on failed reset prevent DMA UAF (+ planted bug caught).
- 3-ISA QEMU `./vb panthtest`: lazy MCU pre-boot sysctls, `DEV_QUERY`, 64-bit & 32-bit `LATEST_FLUSH_ID` mmap, basic `[TARGET]+=5`, binary & timeline syncobj, tiler heap + `CS_TILER_OOM` growth, MMU fault (`STATE_FATAL_FAULT`), 3× 50 ms idle autosuspend/resume with preserved work registers, `hang 1` & `hang 2` (`0x5`), 5 s watchdog `limit`, 10 ms turn scheduler `share`, and live `unbind` -> `kldload panthor.ko` -> GPU test -> `kldunload panthor` (`ledger_rem == 0`).

## 7. Non-Goals

- Protected mode (DRM content protection), Arch 14 PWR block delegation, and userspace shader compilation (lives in Mesa `panfrost`/`panvk`).
