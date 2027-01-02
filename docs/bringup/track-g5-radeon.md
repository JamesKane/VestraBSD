# Track G5 Bring-Up & Verification Report: Radeon RDNA2 & Southern Islands GPU (`radeon` / `amdgpu`)

*Published: 2027-01-02.*

VestraBSD Track G5 delivers a hardware-faithful, strictly zero-unsafe native Vestra `amdgpu` 3.64.0 DRM driver driving AMD RDNA2 APUs (**Raphael** `1002:164e`, Radeon 610M), RDNA2 dGPUs (**Navi 22** `1002:73df`, RX 6700/6750 XT), and Southern Islands GPUs (**Tahiti XT** `1002:6798`, Mac Pro 6,1 FirePro D700), packaged as a zero-unsafe W^X loadable kernel module (`amdgpu.ko`) backed by a new Layer 3 lease-owned dynamic sysctl registry (`core.sysctl_reg`).

## 1. Architecture & Zero-Unsafe Scope

- **Layer 2 pure hardware engine & simulator ([`packages/lib/radeon/`](../../packages/lib/radeon/Vestra.toml)):** 2,963 LOC (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`).
  - [`src/radeon.vst`](../../packages/lib/radeon/src/radeon.vst): PCI identity, 10 KiB IP Discovery parser & synthetic builder (16-bit byte-sum checksums), two-pass ACPI `VFCT` bus matcher (Mac Pro 6,1 dual D700s on buses 2 and 6) + AtomBIOS parser & `BIOS_SCRATCH_4` memory-module patcher, 4-level RDNA2 GPUVM (48-bit VA, 2 MiB large PDEs, fragments) and 2-level SI GPUVM (256 GiB VA + shadow compare), Near/Far VRAM coalescing allocator (1/4-pool single-alloc cap, 8 MiB far alignment, `NO_CPU_ACCESS` → `EPERM`), PM4 / SDMA 5.2 / SI DMA 1.0 packet builders, IH 5.2.1 32-byte codec, `amdgpu` 3.64 UAPI codecs (`DEV_INFO` 440 B, `HW_IP_INFO` 40 B, `MEMORY` 96 B, `VRAM_GTT` 24 B, firmware 8 B), per-part `MMR_ALLOW` read allow-lists, and integer-only SI PowerPlay DPM planner (450 µs GDDR5 vblank threshold, 120 °C / 90 °C hysteresis, persistent `platform_limit` forcing 300 MHz battery state).
  - [`src/sim.vst`](../../packages/lib/radeon/src/sim.vst): Register-faithful `RadeonSim` executing real 4-level and 2-level page walks, PM4 (`WRITE_DATA`, `WAIT_REG_MEM`, `INDIRECT_BUFFER`), SDMA 5.2 (`WRITE`, `COPY`, `CONST_FILL`, `POLL_REGMEM`), and SI DMA 1.0 (`WRITE`, `COPY`) across 11 rings, IH delivery, isolated ring reset, Mode-1/Mode-2/PCI-config chip reset, and SI DPM/thermal transitions.
- **Layer 3 dynamic lease-owned sysctl registry ([`packages/core/src/sysctl_reg.vst`](../../packages/core/src/sysctl_reg.vst)):** 791 LOC (`forbid RawMemory, Mmio, Asm, Extern`).
  - Replaces hardcoded driver OIDs for `hw.dri.*`, `dev.panthor.0.*`, and `dev.drmn.<N>.*` with lease-gated dynamic leaves (`sysctlRegister`, `sysctlRegisterUnit`, `sysctlUnregisterOwner`) that drain in-flight handlers before teardown.
- **Layer 4 zero-unsafe GPU driver ([`packages/drivers/bus/src/radeon.vst`](../../packages/drivers/bus/src/radeon.vst)):** 2,127 LOC (`forbid RawMemory, Mmio, Asm, Extern`), **0 new entries in `unsafe-audit.tsv`**.
  - Implements `amdgpu` 3.64.0 UAPI (`0x40..0x54`, `USERQ*` `0x56..0x58` → `EOPNOTSUPP`), per-file GPUVM over real `EngineBuffer` pages, contexts, BO lists, GFX/Compute/SDMA/SI-DMA CS, fences/syncobjs, isolated ring reset (`0x5` guilty / `0x1` queued innocent / `ECANCELED` / idle survival), Mode-2/Mode-1/PCI-config chip reset, SI `plimit` thermal clamp, KMS atomic commit, and dynamic `dev.drmn.<N>.{%desc,chip,vram,irq,resets,chip_reset,dpm,plimit,sink}` sysctls.
- **Layer 7 zero-unsafe loadable module ([`modules/amdgpu/`](../../modules/amdgpu/Vestra.toml)):** 106 LOC (`amdgpu.impl` strictly zero-unsafe, `@visibility(.protected)` `gModuleDesc` in `entry.vst`), verified W^X ELF64 `ET_DYN` on `amd64`, `arm64`, and `riscv64`.

## 2. Automated Verification (`./vb radtest`)

```sh
./vb radtest amd64 arm64 riscv64
```

Verified on all three ISAs (`amd64`, `arm64`, `riscv64`) on 2027-01-02 using the unmodified FreeBSD 16.0 binary [`tests/g5/rad_job.c`](../../tests/g5/rad_job.c) and [`tests/g5/g5_radeon_inspect.sh`](../../tests/g5/g5_radeon_inspect.sh):

| Check | `amd64` | `arm64` | `riscv64` |
| :--- | :---: | :---: | :---: |
| `kldload /boot/kernel/amdgpu.ko` + dynamic `dev.drmn.{0,1}.*` sysctls | PASS | PASS | PASS |
| Raphael `VERSION` (`amdgpu` 3.64), `INFO` (`DEV_INFO`/`HW_IP_INFO`/`MEMORY`/`VRAM_GTT`/`VBIOS`/`READ_MMR_REG`/`SENSOR`), `USERQ` → `EOPNOTSUPP` | PASS | PASS | PASS |
| `GEM_CREATE`/`MMAP`/`METADATA` (288 B)/`VA`/`CTX`/`BO_LIST` + GFX, Compute, & SDMA5 CS + `WAIT_CS`/`WAIT_FENCES` | PASS | PASS | PASS |
| `amdsync`: `FENCE_TO_HANDLE`, `poll`/`kqueue`, `SYNC_IOC_MERGE` + `FILE_INFO` (`num_fences==2`), timeline syncobjs | PASS | PASS | PASS |
| 2-FD GPUVM isolation + PRIME zero-copy export/import + KMS atomic commit | PASS | PASS | PASS |
| Isolated ring hang recovery (guilty `0x5`, queued innocent `0x1`, later CS `ECANCELED`, idle context survival) | PASS | PASS | PASS |
| Raphael Mode-2 chip reset (`VRAM_LOST_COUNTER == 0`) | PASS | PASS | PASS |
| FirePro D700 far VRAM `NO_CPU_ACCESS` → `EPERM`, SI 2-level GPUVM, SI-DMA ring | PASS | PASS | PASS |
| Mac Pro 6,1 `plimit` thermal clamp (`850 → 300 → 850 MHz`) & SI PCI-config chip reset (shadow compare clean) | PASS | PASS | PASS |
| `kldunload amdgpu` (`ledger_rem == 0`, `dev.drmn.*` sysctls removed) + clean `halt -p` | PASS | PASS | PASS |

## 3. Host, Fuzz, Model-Checker, & Regression Verification

- **`tests/host_g5`:** Unit tests for every `radeon_lib` + `RadeonSim` component + 50,000-iteration deterministic fuzz campaign (`VB_HOST_G5_OK`).
- **`check/` Models 38 & 39:** `radeon-reset-vs-submit` (reset serialization & DMA quarantine) and `radeon-si-thermal-plimit` (persistent `platform_limit` state under `stateLock`), bringing the suite to **39/39 clean models & 48/48 planted bugs caught**.
- **Regressions:** `./vb drmtest amd64`, `./vb panthtest amd64`, `./vb heterotest amd64`, and `./vb modtest amd64` all PASS.
