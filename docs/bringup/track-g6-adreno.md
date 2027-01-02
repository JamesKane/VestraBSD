# Track G6 Bring-Up & Verification Report: Qualcomm Adreno 690 (`msm`) & SC8280XP MDSS v8.1 Display

*Published: 2027-01-02.*

VestraBSD Track G6 delivers a hardware-verified, strictly zero-unsafe native Vestra `msm` v1.13.0 DRM/KMS driver for the **Qualcomm Adreno 690** 3D GPU and **SC8280XP MDSS v8.1** display pipeline (Radxa Dragon Q8B), cross-checked directly against the hardware-verified drivers in [`AbyssBSD-v2/drivers/gpu/qualcomm/`](../../../AbyssBSD-v2/drivers/gpu/qualcomm/) and [`AbyssBSD-v2/docs/hardware/radxa-dragon-q8b/gpu-display.md`](../../../AbyssBSD-v2/docs/hardware/radxa-dragon-q8b/gpu-display.md), packaged as a zero-unsafe W^X loadable module (`msm.ko`).

## 1. Architecture & Zero-Unsafe Scope

- **Layer 2 pure hardware engine & simulator ([`packages/lib/adreno/`](../../packages/lib/adreno/Vestra.toml)):** 846 LOC (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`).
  - [`src/adreno.vst`](../../packages/lib/adreno/src/adreno.vst): Hardware-verified SC8280XP GCC/GPUCC CX GDSC & clock ordering (`0x0015_2000`, `0x0017_1004`/`115C`/`1010`/`1020`, `0x106C`/`1540`, RCGs `0x1120`/`0x117C`), power access guard (`ENXIO` if CX off or 3D without active/OOB_GPU), 9-level A690 GX OPP table (`0..690 MHz`), GPU SMMUv2 (Arm MMU-500 at `0x03DA_0000`) 48-bit CB0/CB1 4-level page-table walker (`TCR_SPLIT = 0xB510_3510`, `MAIR0 = 0xBBFF_4400`, `MAIR1 = 0x0044_F004`, stream IDs `0/1/5`), `a660_gmu.bin` block parser, HFI v2 4-dword `0xFAFA_FAFA` padded packet codec, odd-parity CP PM4 `PKT4`/`PKT7` encoder (`CP_MEM_WRITE`, `CP_WAIT_REG_MEM`, `CP_INDIRECT_BUFFER`, `CP_SET_SECURE_MODE` Zap PAS 13), and hardware-verified Q8B MDSS v8.1 offsets (`MDSS_HW_VERSION = 0x8000_0000`, `INTR_EN = 0x1010`, `INTR_STATUS = 0x1014`, DP2 AUX `+16 B` `0x230..0x244` & timing `+4 B` `0x41C..0x428`), `< 4 GiB` SSPP 32-bit scanout guard, 2-pixel widebus validation, `DISP_CC` rational `M/N/D` solver (`11/200` for 1080p60), and integer DP TU solver.
  - [`src/sim.vst`](../../packages/lib/adreno/src/sim.vst): Register-faithful `AdrenoSim` implementing GMU/IFPC GX collapse & `GMU_AHB_FENCE_STATUS` fenced doorbell recovery, real 48-bit SMMU CB0 page walks executing PM4 `CP_MEM_WRITE` and `CP_WAIT_REG_MEM`, SQE/CB0 hang recovery, and MDSS atomic flip validation.
- **Layer 4 zero-unsafe GPU/KMS driver ([`packages/drivers/bus/src/adreno.vst`](../../packages/drivers/bus/src/adreno.vst)):** 1,070 LOC (`forbid RawMemory, Mmio, Asm, Extern`), **0 new entries in `unsafe-audit.tsv`**.
  - Implements `msm` v1.13.0 UAPI (`0x40..0x4e`: `GET_PARAM`, `SET_PARAM`, `GEM_NEW`, `GEM_INFO`, `GEM_CPU_PREP`/`FINI`, `GEM_SUBMIT`, `WAIT_FENCE`, `GEM_MADVISE`, `SUBMITQUEUE_NEW`/`CLOSE`/`QUERY`, `VM_BIND`, `PERFCNTR_CONFIG`), forbids relocations (`nr_relocs != 0` → `EINVAL`), isolates per-file 48-bit SMMU CB0 tables over real `EngineBuffer` pages, validates MDSS v8.1 atomic flips, and registers dynamic `dev.msm.0.*` sysctls via `core.sysctl_reg`.
- **Layer 7 zero-unsafe loadable module ([`modules/msm/`](../../modules/msm/Vestra.toml)):** 98 LOC (`msm.impl` strictly zero-unsafe), verified W^X ELF64 `ET_DYN` on `amd64`, `arm64`, and `riscv64`.

## 2. Automated Verification (`./vb adrentest`)

```sh
./vb adrentest amd64 arm64 riscv64
```

Verified on all three ISAs (`amd64`, `arm64`, `riscv64`) on 2027-01-02 using [`tests/g6/adren_job.c`](../../tests/g6/adren_job.c) and [`tests/g6/g6_adreno_inspect.sh`](../../tests/g6/g6_adreno_inspect.sh):

| Check | `amd64` | `arm64` | `riscv64` |
| :--- | :---: | :---: | :---: |
| `kldload /boot/kernel/msm.ko` + dynamic `dev.msm.0.*` sysctls (`690 MHz`, `active`, MDSS pipeline) | PASS | PASS | PASS |
| IFPC GX collapse (`dev.msm.0.ifpc_count=1`) → fenced doorbell wake on submit (`active`) | PASS | PASS | PASS |
| `VERSION` (`msm` 1.13), `GET_PARAM` (`0xffff06090000`, 4 MiB GMEM, 690 MHz, HBB 16, UBWC 6, `EN_VM_BIND`), `SET_PARAM` | PASS | PASS | PASS |
| `GEM_NEW`/`INFO` (NAME/OFFSET/IOVA)/`CPU_PREP`/`FINI`/`MADVISE`, explicit `VM_BIND` on 48-bit SMMU CB0 | PASS | PASS | PASS |
| `SUBMITQUEUE_NEW`, `GEM_SUBMIT` (PM4 `CP_MEM_WRITE`, `sync_file` out-fence `poll`, timeline `syncobj` `QUERY`), `WAIT_FENCE` | PASS | PASS | PASS |
| Relocations forbidden (`nr_relocs != 0` → `EINVAL`) | PASS | PASS | PASS |
| 2-FD SMMU CB0 VA isolation + PRIME zero-copy share + MDSS v8.1 atomic flip (`vblanks > 0`) | PASS | PASS | PASS |
| Hang/SMMU fault recovery (`WAIT_FENCE` → `ECANCELED`, `SUBMITQUEUE_QUERY` `faults == 1`, post-recovery submit succeeds) | PASS | PASS | PASS |
| `kldunload msm` (`ledger_rem == 0`, `dev.msm.0.*` sysctls removed) + clean `halt -p` | PASS | PASS | PASS |

## 3. Host, Fuzz, Model-Checker, & Regression Verification

- **`tests/host_g6`:** Unit tests for every `adreno_lib` + `AdrenoSim` component + 50,000-iteration deterministic fuzz (`VB_HOST_G6_OK`).
- **`check/` Models 40 & 41:** `adreno-gmu-ifpc-fence` (IFPC fenced doorbell retry) and `mdss-atomic-vsync-flip` (VSYNC latch before old FB reuse), bringing the suite to **41/41 clean models & 50/50 planted bugs caught**.
- **Regressions:** `./vb radtest amd64`, `./vb panthtest amd64`, `./vb drmtest amd64`, and `./vb modtest amd64` all PASS.
