# LLD: Zero-Unsafe Native Vestra Radeon RDNA2 & Southern Islands GPU Driver (`radeon` / `amdgpu`)

*Milestone: Track G5 (ported from ModernBSD Track G5 `3af2ef1`, itself sourced from AbyssBSD-v2's BSD-2-Clause/MIT Radeon & Southern Islands driver notes and AMD's MIT `amdgpu_drm.h` UAPI). Triggers: **D** (GPU DMA through per-file GPUVM, ring/chip reset, Mac Pro 6,1 shared-heatsink thermal safety), **C** (submit vs. ring/chip reset vs. DPM worker), **I** (`amdgpu` 3.64 DRM UAPI, dynamic `amdgpu.ko`, dynamic sysctl registry).*

- **Status:** Accepted (2026-12-31)
- **Zero-unsafe guarantee:** every new package and module below carries `forbid RawMemory, Mmio, Asm, Extern` + `nofp`; **0** new `unsafe-audit.tsv` entries; **0** `.S` files.

## 1. Purpose

Implement a native Vestra `amdgpu` 3.64.0 DRM driver driving three parts with identical driver logic on `amd64`, `arm64`, and `riscv64`:

1. **RDNA2 APU — Raphael (`1002:164e`, Radeon 610M, X870E):** GC 10.3.6, SDMA 5.2.6, DCN 3.1.5, PSP/SMU 13.0.5, IH 5.2.1; BAR5 registers, BAR2 doorbells, BAR0 256 MiB WC window over 512 MiB carved VRAM at `0xF4_0000_0000`.
2. **RDNA2 dGPU — Navi 22 (`1002:73df`, RX 6700/6750 XT, Z690):** GC 10.3.2, SDMA 5.2.2, DCN 3.0.0, PSP/SMU 11.0.11; BAR0 256 MiB near window + far GDDR6 (12,272 MiB total) at `0x80_0000_0000`.
3. **Southern Islands — Tahiti XT (`1002:6798`, Mac Pro 6,1 dual FirePro D700):** GCN 1.0, GFX 6.0, DCE 6.0, DMA 1.0, SMC PowerPlay DPM; **BAR2** registers (256 KiB), BAR0 256 MiB near window + far GDDR5 (6,144 MiB total), sharing one heatsink and fan with the Xeon.

When no physical AMD GPU is enumerated (all QEMU guests), the driver attaches a simulated Raphael (`drmn0`) and a simulated FirePro D700 (`drmn1`) backed by the register-faithful `radeon_lib.sim` engine, exactly as `drivers.panthor` falls back to `PanthorSim`.

## 2. Packages, Layers & `forbid` Ceilings

| Layer | Package / Module | Ceiling | Role |
|---|---|---|---|
| L2 | `packages/lib/radeon` (`radeon_lib`, `radeon_lib.sim`) | `RawMemory, Mmio, Asm, Extern` + `nofp` | PCI identity, IP Discovery, VFCT/AtomBIOS, GPUVM (4-level & 2-level), Near/Far VRAM allocator, PM4/SDMA5/SI-DMA encoders, IH 5.2.1 codec, UAPI struct codecs, `MMR_ALLOW` lists, SI DPM planner, `RadeonSim` |
| L3 | `packages/core` (`core.sysctl_reg`) | `RawMemory, Mmio, Asm, Extern` | Dynamic lease-owned sysctl registry: `sysctlRegister`/`sysctlUnregister`/`sysctlUnregisterOwner`, in-flight refcount + lease enter/leave so a handler is never torn down mid-call |
| L4 | `packages/drivers/bus` (`drivers.radeon`) | `RawMemory, Mmio, Asm, Extern` | `amdgpu` 3.64 driver: per-file GPUVM, contexts, BO lists, CS across GFX/Compute/DMA rings, fences/syncobjs, watchdog worker, ring & chip reset, SI DPM + `plimit`, KMS atomic commit, `dev.drmn.<N>.*` sysctls |
| L5 | `packages/services/accel` | unchanged | `amdsync`: syncobj timeline wait/signal/query/transfer, `sync_file` merge/info, shared syncobj FDs |
| L6 | `packages/contract/{abi,syscall}` | unchanged | `amdgpu` ioctl layouts (`drm_layouts`), `DRM_COMMAND_BASE + nr` dispatch (`drm_ops`), sysctl tree consults `core.sysctl_reg` for `NAME2OID`/`NEXT`/`NAME`/`OIDFMT`/read/write |
| L7 | `modules/amdgpu` (`amdgpu.ko`) | `RawMemory, Mmio, Asm, Extern` in `impl.vst` | Loadable W^X module attaching `drmn0`/`drmn1` via `kapi.kldCallSym("vb_radeon_attach")`, detaching with `ledger_rem == 0` |

Key value types (`radeon_lib`): `RadeonPart` (`RAPHAEL = 0`, `NAVI22 = 1`, `TAHITI = 2`), engines (`GFX = 0`, `DMA0 = 1`, `COMPUTE0..7 = 2..9`, `DMA1 = 10`), and `Reach` (`NEVER`, `NEEDED`, `UNSAID_MOVABLE`, `UNSAID_SHARED`). The driver uses `RadeonRegs`/`RadeonTables` protocols so real BAR `mmio.LiveRegs` and `RadeonSim` run identical logic.

## 3. Layer 2 Pure Hardware Engine (`radeon_lib`)

Zero-allocation, zero-float, tested by `tests/host_g5` + 50,000-iteration fuzz:

1. **IP Discovery parser + synthetic builder:** 10 KiB VRAM region, `0x28211407` signature, 16-bit byte-sum checksums on header/IPDS/HARV/GC tables, die/IP counts, segment bases, harvest, GC topology. Every offset and count is bounds-checked against the span.
2. **ACPI `VFCT` + AtomBIOS:** two-pass bus-matching extraction (exact PCI bus match wins — Mac Pro 6,1 D700s on buses 2 and 6), `0x55 0xAA` + `"ATOM"` validation, command/data table lookup, boot clocks (data table 4), SI `BIOS_SCRATCH_4` memory-module patch.
3. **RDNA2 4-level GPUVM:** 48-bit VA, 4 KiB pages, 512 entries/table, `VALID`/`SYSTEM`/`SNOOPED`/`EXECUTABLE`/`READABLE`/`WRITEABLE`/`PRT`/`PDE_IS_PTE`, MTYPE `NC`/`WC`/`CC`/`UC`, fragments up to 8 MiB, 2 MiB large PDEs.
4. **SI 2-level GPUVM:** 256 GiB VA, 512 KiB root + 8 KiB tables (4 MiB per block), video offset vs. bus address, 8 MiB fragments, shadow compare for VRAM survival across PCI-config reset.
5. **Near/Far VRAM allocator:** coalescing free runs, `Reach` placement, 1/4-pool single-allocation cap, 8 MiB far alignment, `NO_CPU_ACCESS` → `EPERM` on CPU map.
6. **Packet encoders + IH:** PM4 type-3 (`WRITE_DATA`, `WAIT_REG_MEM`, `INDIRECT_BUFFER`, `RELEASE_MEM`, `ACQUIRE_MEM`, `CONTEXT_CONTROL`, `SURFACE_SYNC`, `EVENT_WRITE_EOP`, `SWITCH_BUFFER`, `FILLER`), SDMA 5.2 (`WRITE`, `COPY`, `CONST_FILL`, `POLL_REGMEM`, `FENCE`, `TRAP`, `INDIRECT`), SI DMA 1.0 (`WRITE`, `COPY`, `NOP`), IH 5.2.1 32-byte entry decode.
7. **`amdgpu` 3.64 UAPI codecs:** `drm_amdgpu_info_device` (440 B), `drm_amdgpu_info_hw_ip` (40 B), `drm_amdgpu_memory_info` (96 B), `drm_amdgpu_info_vram_gtt` (24 B), firmware (8 B), and per-part `MMR_ALLOW` read allow-lists.
8. **SI PowerPlay DPM planner:** virtual-voltage resolution, no display-clock voltage floor unless a high-clock display is active, 450 µs GDDR5 vblank threshold, 120 °C hot / 90 °C cool hysteresis, persistent `platform_limit` (state, not edge) forcing the D700's 300 MHz battery state. Integer milli-units only.
9. **`RadeonSim`:** real 4-level/2-level page walks; PM4 (`WRITE_DATA`, `WAIT_REG_MEM`, `INDIRECT_BUFFER`) + SDMA 5.2 (`WRITE`, `COPY`, `CONST_FILL`, `POLL_REGMEM`) + SI DMA (`WRITE`, `COPY`) execution on GFX/Compute/DMA rings; IH delivery; ring reset; Mode-1/Mode-2 and PCI-config chip reset; SI DPM/thermal transitions.

## 4. `amdgpu` 3.64 UAPI & Driver Contract

- Driver name `"amdgpu"`, version `3.64.0`, `/dev/dri/card<N>` + `/dev/dri/renderD<128+N>` with collision-free dynamic minors.
- Driver ioctls (`DRM_COMMAND_BASE = 0x40` + nr): `0x00 GEM_CREATE`, `0x01 GEM_MMAP`, `0x02 CTX` (`ALLOC`/`FREE`/`QUERY`/`QUERY2`/`GET_STABLE_PSTATE`/`SET_STABLE_PSTATE`), `0x03 BO_LIST`, `0x04 CS` (chunks `IB`, `FENCE`, `DEPENDENCIES`, `SYNCOBJ_IN`, `SYNCOBJ_OUT`, `BO_HANDLES`, `SYNCOBJ_TIMELINE_WAIT`, `SYNCOBJ_TIMELINE_SIGNAL`), `0x05 INFO` (all queries listed in ModernBSD's LLD, incl. `DEV_INFO`, `HW_IP_INFO`, `MEMORY`, `VRAM_GTT`, `VBIOS`, `READ_MMR_REG`, `SENSOR`, `VRAM_LOST_COUNTER`), `0x06 GEM_METADATA` (288 B), `0x07 GEM_WAIT_IDLE`, `0x08 GEM_VA`, `0x09 WAIT_CS`, `0x10 GEM_OP`, `0x12 WAIT_FENCES`, `0x13 VM`, `0x14 FENCE_TO_HANDLE`; `0x16..0x18` (`USERQ*`) → `EOPNOTSUPP`.
- Generic DRM syncobj (`0xc1`/`0xc2` with `sync_file` flag 1 and shared object FD flag 0, `0xca`..`0xcd` timeline) and `SYNC_IOC_FILE_INFO` (56-byte `sync_file_info`, recursive merged-fence count) reused from G1–G2 and tightened where the ModernBSD port found gaps.
- Large ioctl payloads are copied in L6 through a bounded scratch (≤ 4 KiB) off the 16 KiB kernel stack.
- Sysctls: `hw.dri.<N>.{name,busid,modesetting}` and `dev.drmn.<unit>.{%desc,chip,vram,irq,resets,chip_reset,dpm,plimit,sink}`, registered dynamically through `core.sysctl_reg` and removed on detach.

## 5. Ownership, Lifetimes & Lock Ordering

Strictly ascending (enforced by `exec_rank` and `check/` models):

1. `resetLock` (sleep lock, GPU rank) — serializes ring/chip reset against submissions and VM updates.
2. `coreLock` (sleep lock) — per-file VMs, contexts, BO metadata, BO lists, ring submission.
3. `vramLock` (spin) — Near/Far free runs.
4. `stateLock` (spin) — DPM state, `platform_limit`, telemetry, worker wakeup.

Fence signalling never runs under a sleepable capability. A sysctl handler is entered under the owner's lease (`lease enter/leave`) with an in-flight count; `sysctlUnregisterOwner` waits for in-flight handlers to drain before the driver frees its state. `amdgpu.ko` `detach` unregisters DRM nodes and sysctls, stops the worker, ends child leases, and frees every DMA grant before the module lease ends (`ledger_rem == 0`).

## 6. Failure Handling & Recovery

- **RDNA2 ring hang (2 s watchdog):** reset the hung ring only. Guilty context reads `STATE_RESET | STATE_GUILTY (0x5)` and later `CS` fails `ECANCELED`; contexts queued behind it on that ring read `STATE_RESET (0x1)` and fail `ECANCELED`; idle and new contexts continue.
- **RDNA2 chip reset (`chip_reset=1` or failed ring reset):** halt rings, Mode-2 (Raphael) or Mode-1 (Navi 22, `VRAM_LOST_COUNTER++`) + `ASIC_Init`, rewrite client page tables from shadows, resume scan-out.
- **SI chip reset (10 s watchdog or `chip_reset=1`):** stop SMC DPM first, leave RLC alone after fault, PCI-config reset, preserve `BIOS_SCRATCH_4`, compare VRAM page tables against shadows (set `VRAM_LOST` only on difference), keep idle contexts alive.
- **Mac Pro 6,1 thermal safety:** `platform_limit` is evaluated as state under `stateLock` (including at DPM start) and holds the D700 at 300 MHz until `platform_limit == false` **and** temperature `< 90 °C`.
- Memory referenced by a ring that failed to reset is retained (quarantined), never freed while the GPU might still DMA into it.

## 7. Verification Plan

- `tests/host_g5`: unit tests for every `radeon_lib` component + `RadeonSim`, and a 50,000-iteration fuzz over IP Discovery, VFCT/VBIOS, GPUVM, the VRAM allocator, the DPM planner and the IB simulator.
- `check/` Model 38 (`radeon_reset_vs_submit`) and Model 39 (`radeon_si_thermal_plimit`), each with a planted bug.
- `./vb radtest amd64 arm64 riscv64`: `kldload amdgpu.ko`, dynamic `hw.dri.*`/`dev.drmn.*` sysctls, Raphael UAPI (`VERSION`/`INFO`/`DEV_INFO`/`HW_IP_INFO`/`MEMORY`/`VRAM_GTT`/`VBIOS`/`READ_MMR_REG`/`SENSOR`/`USERQ` → `EOPNOTSUPP`), GEM/VA/CTX/BO_LIST/CS/WAIT_CS on GFX + Compute + SDMA, `amdsync` (`poll`/`kqueue`/merge/info/shared FDs/timeline), 2-FD GPUVM isolation, PRIME, KMS atomic commit, ring hang recovery (`5`/`1`/`ECANCELED`/idle survival), Mode-2 chip reset, D700 far VRAM `EPERM`, SI 2-level GPUVM + SI-DMA rings, `plimit` clamp `850 → 300 → 850 MHz`, SI PCI-config chip reset, `kldunload amdgpu` (`ledger_rem == 0`, sysctls gone), clean `halt -p`.
- Regressions: `./vb drmtest`, `./vb panthtest`, `./vb heterotest`, `./vb modtest`.

## 8. Non-Goals

- VCN / UVD / VCE video engines and user-mode queues (`USERQ`).
- Interlaced modes, HDMI 2.1 FRL / SCDC scrambling above 340 MHz.
- Shader compilation (lives in Mesa `radeonsi`/`radv`).
