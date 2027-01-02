# LLD: Zero-Unsafe Native Vestra Qualcomm Adreno 690 (`msm`) & SC8280XP MDSS v8.1 Display (`adreno`)

*Milestone: Track G6 (Radxa Dragon Q8B — Qualcomm SC8280XP, cross-checked directly against hardware-verified drivers in [`AbyssBSD-v2/drivers/gpu/qualcomm/`](../../../AbyssBSD-v2/drivers/gpu/qualcomm/) and [`AbyssBSD-v2/docs/hardware/radxa-dragon-q8b/gpu-display.md`](../../../AbyssBSD-v2/docs/hardware/radxa-dragon-q8b/gpu-display.md), plus MIT `msm_drm.h`). Triggers: **I** (DRM `msm` v1.12/1.13 UAPI & MDSS KMS integration), **C** (GMU HFI v2 queues, OOB/IFPC fenced writes, 4-ring preemption, atomic DPU flush vs vsync, lease teardown), **D** (GPUCC CX GDSC power ordering before MMIO, SMMUv2 CB0/CB1 isolation, 32-bit `< 4 GiB` SSPP scanout constraint, TrustZone PIL Zap PAS 13).*

- **Status:** Accepted (2027-01-02)
- **Zero-unsafe guarantee:** every new package and module below carries `forbid RawMemory, Mmio, Asm, Extern` + `nofp`; **0** new `unsafe-audit.tsv` entries; **0** `.S` files.

## 1. Purpose & Hardware-Verified Scope (Radxa Dragon Q8B / SC8280XP)

Implement a native Vestra `msm` DRM/KMS driver for the **Qualcomm Adreno 690** 3D GPU and **SC8280XP MDSS v8.1** display pipeline, running identical driver logic on `amd64`, `arm64`, and `riscv64` (using `adreno_lib.sim` on QEMU guests without physical SC8280XP silicon):

1. **Power & Clocks (`GPUCC` / `GCC`, AbyssBSD-v2 `adreno/hw/src/power.rs`):**
   - `GCC` PLL sources `0x0015_2000` (bits 15, 16), bus clocks `0x0017_1004` (`gpu_cfg_ahb`) & `0x0017_115C` (`ddrss_gpu_axi`), CX GDSC `0x106C` (clear `SW_COLLAPSE`, poll `0x1540` bit 31, set `RETAIN_FF` bit 11), RCGs `0x1120` (`0x602` = 200 MHz GMU) & `0x117C` (`0x505` = 200 MHz hub), branch clocks (`0x0017_1010` `gcc_gpu_memnoc_gfx` strictly after CX GDSC, `0x0017_1020` `gcc_gpu_snoc_dvm` for GPU SMMU).
   - Guard: any 3D/GMU/SMMU register access while `powerState < CX_ON` returns `ENXIO` (preventing ARM64 External Abort).
2. **GPU SMMU (Arm MMU-500 at `0x03DA_0000`, AbyssBSD-v2 `adreno/hw/src/smmu.rs`):**
   - 4 KiB granule, 48-bit VA (`VA_START = 0x1_0000_0000`, `VA_SIZE = (1<<48) - VA_START`), 36-bit PA reach (`1<<36`).
   - Bank 0 (`CB0`, 3D core): split `TTBR0` (per-process) / `TTBR1` (kernel upper half `1<<48`), `TCR_SPLIT = 0xB510_3510`, `MAIR0 = 0xBBFF_4400`, `MAIR1 = 0x0044_F004`, stream IDs `(0, 0xc00)` and `(1, 0xc00)`.
   - Bank 1 (`CB1`, GMU): privileged 32-bit IOVA (`icache=0x4000`, `dummy=0x6000_0000`, `debug=0x6040_0000`), stream ID `(5, 0xc00)`.
3. **GMU & HFI v2 (AbyssBSD-v2 `adreno/hw/src/hfi.rs` & `gmu_fw.rs`):**
   - 16 KiB shared HFI table (6-word table header + 2× 12-word queue headers + 2× 1024-word rings), mandatory 4-dword `0xFAFA_FAFA` command-ring padding, A690 `PERF_TABLE` (9 GX OPPs `0..690 MHz`, 3 CX OPPs `0..500 MHz`), `BW_TABLE`, `FEATURE_CTRL(IFPC)`, `CORE_FW_START`, `START`.
   - `a660_gmu.bin` block parser + synthetic builder; `FW_INIT_RESULT & 0x1ff == 0x100` (GMU v3.1.10).
   - OOB v2 handshake (`OOB_GPU = 1`, `OOB_PERFCOUNTER = 3`) and IFPC fenced writes (`GMU_AHB_FENCE_STATUS` bit 0/1 retry on GX collapse).
4. **3D Core & CP PM4 (AbyssBSD-v2 `adreno/hw/src/ring.rs` & `core3d.rs`):**
   - Chip ID `0x0000_FFFF_0609_0000`, `GMEM = 4 MiB`, `HBB = 16`, `UBWC_SWIZZLE = 6`, `MACROTILE = 1`, `UCHE_TRAP_BASE = 0x1_FFFF_FFFF_F000`.
   - Odd-parity `PKT4` (`0x4000_0000 | ...`) and `PKT7` (`0x7000_0000 | ...`) headers; 4 priority rings (`32 KiB`, `CP_RB_CNTL = 0x0000_020C`); `CP_ME_INIT`, `CP_SMMU_TABLE_UPDATE`, `CP_INDIRECT_BUFFER`, `CP_MEM_WRITE`, `CP_WAIT_REG_MEM`, `CP_EVENT_WRITE`, `CP_SET_PROTECTED_MODE`, `CP_SET_SECURE_MODE` (Zap shader `PAS ID 13` at `0x8BF0_0000`).
   - Relocations forbidden (`nr_relocs != 0` → `EINVAL`).
5. **SC8280XP MDSS v8.1 Display & DP (AbyssBSD-v2 `dpu/hw/src/regs.rs` & `gpu-display.md`):**
   - Hardware-verified Q8B offsets: `MDSS_HW_VERSION = 0x8000_0000`, `DPU = 0x1000`, `INTR_EN = DPU + 0x10`, `INTR_STATUS = DPU + 0x14`, `INTR_CLEAR = DPU + 0x18`, `CTL_0..5` (`+0x15000..+0x1A000`), `VIG0..3`/`DMA0..3`, `LM_0..5`, `INTF_0..8` (`INTF_6` frame bit 17), DP controllers (`0x90000`, `0x98000`, `0x9A000`, `0xA0000`), Q8B DP AUX (+16 B: `0x230..0x244`, `DP_AUX_NATIVE_DONE = 1<<3`) and DP timing (+4 B: `0x41C..0x428`).
   - UEFI pipeline adoption (`VIG2 -> LM_2 -> CTL_2 -> INTF_6 -> DP2 -> CH7218A`, `0xC620_0000`, `1920x1080` `XRGB8888`), 2-pixel widebus (`>> 1`) validation (rejects interlaced & odd horizontal timings), `< 4 GiB` SSPP 32-bit scanout address guard, `DISP_CC` rational `M/N/D` pixel clock solver, and DP TU / Boundary Moderation solver.

## 2. Packages, Layers & `forbid` Ceilings

| Layer | Package / Module | Ceiling | Role |
|---|---|---|---|
| L2 | `packages/lib/adreno` (`adreno_lib`, `adreno_lib.sim`) | `RawMemory, Mmio, Asm, Extern` + `nofp` | Power/GPUCC, SMMUv2 CB0/CB1 48-bit page tables, GMU FW & HFI v2 ring codec, A690 OPPs/votes, odd-parity PM4 `PKT4`/`PKT7` encoder, MDSS/DPU1/widebus/`DISP_CC`/DP-AUX/TU solvers, `msm` UAPI codecs, `AdrenoSim` |
| L4 | `packages/drivers/bus` (`drivers.adreno`) | `RawMemory, Mmio, Asm, Extern` | `msm` v1.13.0 DRM/KMS driver: per-file SMMU CB0 tables, GEM BOs, submitqueues, 4-ring submit & preemption, IFPC fenced writes, hang/SMMU-fault recovery, MDSS atomic commit + `< 4 GiB` SSPP guard, dynamic `dev.msm.0.*` sysctls via `core.sysctl_reg` |
| L6 | `packages/contract/{abi,syscall}` | unchanged | `msm` ioctl layouts (`drm_layouts`, `0x40..0x4e`), `vb_adreno_attach` & `msm` unload in `kld_ops` |
| L7 | `modules/msm` (`msm.ko`) | `RawMemory, Mmio, Asm, Extern` in `impl.vst` | Loadable W^X module attaching `msm0` via `kapi.kldCallSym("vb_adreno_attach")`, detaching cleanly with `ledger_rem == 0` |

## 3. `msm` v1.13.0 UAPI Contract (`0x40..0x4e`)

- Driver name `"msm"`, version `1.13.0`, `/dev/dri/card<N>` + `/dev/dri/renderD<128+N>`.
- Private ioctls (`DRM_COMMAND_BASE = 0x40` + nr):
  - `0x40 GET_PARAM` (all A690 params: `GPU_ID`, `GMEM_SIZE`, `CHIP_ID`, `MAX_FREQ`, `TIMESTAMP`, `PRIORITIES`, `PP_PGTABLE`, `FAULTS`, `SUSPENDS`, `VA_START`, `VA_SIZE`, `HIGHEST_BANK_BIT`, `UBWC_SWIZZLE`, `MACROTILE_MODE`, `UCHE_TRAP_BASE`, `EN_VM_BIND`)
  - `0x41 SET_PARAM` (`SYSPROF`, `COMM`, `CMDLINE`)
  - `0x42 GEM_NEW`, `0x43 GEM_INFO` (`GET_OFFSET`, `GET_IOVA`, `SET_NAME`, `GET_NAME`, `SET_IOVA`, `GET_FLAGS`, `SET_METADATA`, `GET_METADATA`), `0x44 GEM_CPU_PREP`, `0x45 GEM_CPU_FINI`
  - `0x46 GEM_SUBMIT` (relocs forbidden → `EINVAL`; `sync_file` in/out + binary/timeline `syncobj` in/out; real 48-bit CB0 page walks executing PM4 `CP_MEM_WRITE`, `CP_WAIT_REG_MEM`, `CP_INDIRECT_BUFFER`)
  - `0x47 WAIT_FENCE`, `0x48 GEM_MADVISE` (`WILLNEED`/`DONTNEED`)
  - `0x4A SUBMITQUEUE_NEW`, `0x4B SUBMITQUEUE_CLOSE`, `0x4C SUBMITQUEUE_QUERY` (`QUEUE_PARAM_FAULTS`)
  - `0x4D VM_BIND` (explicit 48-bit VA map/unmap on per-file SMMU CB0), `0x4E PERFCNTR_CONFIG`
- Dynamic sysctls (`dev.msm.0.*` via `core.sysctl_reg`): `%desc`, `chip_id`, `power_state`, `freq_mhz`, `ifpc_count`, `faults`, `resets`, `display_mode`, `vblanks`, `hang_test`.

## 4. Lock Ordering & Failure Handling

Strictly ascending: `coreLock` -> `resetLock` -> `gAdreno` spinlock -> `gAdrenoPt` / `gAdrenoBoMap` leaf spinlocks -> fence signalling (never under a sleepable capability).
- **IFPC Fenced Write Recovery:** `CP_RB_WPTR` writes check `GMU_AHB_FENCE_STATUS`; if GX collapsed mid-write, driver wakes via `OOB_GPU_SET` and retries up to bounded limit (`ETIMEDOUT` on exhaustion).
- **GPU Hang & SMMU Stall Fault:** halts SQE, terminates stalled CB0, increments per-queue fault counter (observable via `SUBMITQUEUE_QUERY`), fails guilty fence with `ECANCELED`, and recovers cleanly so subsequent submits succeed.
- **SSPP 32-bit Guard:** rejects scanout buffer addresses `>= 4 GiB` with `EINVAL`.

## 5. Verification Plan

- `tests/host_g6`: unit tests for every `adreno_lib` + `AdrenoSim` component + 50,000-iteration fuzz over GMU FW blocks, HFI v2 ring codec, PM4 odd-parity validator, SMMUv2 48-bit walker, DP AUX/TU solver, and `DISP_CC` `M/N/D` solver.
- `check/` Model 40 (`adreno_gmu_ifpc_fence`) and Model 41 (`mdss_atomic_vsync_flip`), each with a planted bug (41/41 clean, 50/50 planted bugs caught).
- `./vb adrentest amd64 arm64 riscv64`: `kldload msm.ko`, dynamic `dev.msm.0.*` sysctls, `VERSION` (`msm` 1.13.0), `GET_PARAM`/`SET_PARAM`, `GEM_NEW`/`INFO`/`CPU_PREP`/`FINI`/`MADVISE`, `VM_BIND`, `SUBMITQUEUE_NEW`/`QUERY`/`CLOSE`, `GEM_SUBMIT` (`CP_MEM_WRITE`, `sync_file` in/out, timeline `syncobj`), `WAIT_FENCE`, reloc rejection (`EINVAL`), 2-FD CB0 VA isolation, PRIME, KMS atomic commit + widebus/vsync, GPU hang & SMMU fault recovery (`QUEUE_PARAM_FAULTS` increment + `ECANCELED` + post-recovery submit), `kldunload msm` (`ledger_rem == 0`, sysctls gone), clean `halt -p`.
- Regressions: `./vb radtest amd64`, `./vb panthtest amd64`, `./vb drmtest amd64`, `./vb modtest amd64`.
