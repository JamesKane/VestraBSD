# Track G4 Bring-Up & Verification Report: Arm Mali-G720-Immortalis CSF GPU (`panthor`)

*Published: 2026-12-31.*

VestraBSD Track G4 delivers a hardware-faithful, strictly zero-unsafe native Vestra driver for the Arm Mali-G720-Immortalis CSF GPU (`panthor`), cross-checked directly against [AbyssBSD-v2](../../../AbyssBSD-v2/docs/graphics/panthor.md) (BSD-2-Clause) and Collabora MIT `panthor_drm.h` (Panthor UAPI 1.6), packaged both as a built-in driver and as a zero-unsafe W^X loadable module (`panthor.ko`).

## 1. Architecture & Zero-Unsafe Scope

- **Layer 2 pure hardware engine & simulator ([`packages/lib/panthor/`](../../packages/lib/panthor/Vestra.toml)):** 2,648 LOC (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`).
  - [`src/panthor.vst`](../../packages/lib/panthor/src/panthor.vst): Mali CSF register map (`0x000..0x2400`, doorbells `0x80000+`), carry-safe 64-bit counters, `probe()` + CIX Sky1 RCSU `0x304` bits `[27:4]` shader-core harvesting (`0x0055_0555` 10-core MC10) and `gpu_rcsu_reset` (line 119) refusal, SYSC PBHA/ALLOC programming, soft reset / L2 power / cache flush, 4-level LPAE page-table mapper/walker/`mmuLockaddr`, untrusted `mali_csffw.bin` parser + synthetic builder (`fwParse`/`fwBuildSynth`), 64-bit CSF 16-word ring builder (`MOV48`/`MOV32`/`WAIT`/`CALL`/`FLUSH_CACHE2`/`SYNC_ADD64`/`ERROR_BARRIER`), CSF v3.x/v4.x shared interface, 10 ms turn scheduler (`plan`) with 100 ms starvation boost, and 5 s per-queue watchdog (`watchLook`, `AT_ONCE = 4` `heldBack`).
  - [`src/sim.vst`](../../packages/lib/panthor/src/sim.vst): Register-faithful Mali-G720-Immortalis CSF + 4-level LPAE MMU simulator implementing `MOV48`, `MOV32`, `BRANCH`, `CALL`, `SYNC_ADD64`, and `CS_TILER_OOM` (`0x3e`) over the zero-unsafe `PanthorPhys` protocol.
- **Layer 4 zero-unsafe GPU driver ([`packages/drivers/bus/src/panthor.vst`](../../packages/drivers/bus/src/panthor.vst)):** 3,464 LOC (`forbid RawMemory, Mmio, Asm, Extern`), **0 new entries in `unsafe-audit.tsv`**.
  - Implements Panthor 1.6 UAPI (`0x40..0x4e`: `DEV_QUERY` 0..3, `VM_CREATE`/`DESTROY`/`BIND`/`GET_STATE`, `BO_CREATE`/`MMAP_OFFSET`/`SET_LABEL`, `GROUP_CREATE`/`DESTROY`/`SUBMIT`/`GET_STATE`, `TILER_HEAP_CREATE`/`DESTROY`, `SET_USER_MMIO_OFFSET`) plus 64-bit (`1 << 56`) & 32-bit (`1 << 43`) `LATEST_FLUSH_ID` mmap page, and M8 zero-copy composite hook (`0x5f`).
  - Enforces lazy MCU boot on first render request, 50 ms idle autosuspend/resume preserving all 128 CSF work registers, AS-disable-before-`coreLock` MMU fault handling (verified by `check/` Model 33), reset-before-failing-jobs hang recovery (verified by `check/` Model 34), 5 s per-group watchdog without GPU reset, and `dev.panthor.0.{mcu,power,resets,test_hang,mcu_boot}` sysctls.
- **Layer 7 zero-unsafe loadable module ([`modules/panthor/`](../../modules/panthor/Vestra.toml)):** 107 LOC (`panthor.impl` strictly zero-unsafe, `@visibility(.protected)` `gModuleDesc` in `entry.vst`), verified W^X ELF64 `ET_DYN` on `amd64`, `arm64`, and `riscv64`.

## 2. Automated Verification (`./vb panthtest`)

```sh
./vb panthtest amd64 arm64 riscv64
```

Verified on all three ISAs (`amd64`, `arm64`, `riscv64`) on 2026-12-31 using the unmodified FreeBSD 16.0 binary [`tests/g4/pt_job.c`](../../tests/g4/pt_job.c) and [`tests/g4/g4_panthor_inspect.sh`](../../tests/g4/g4_panthor_inspect.sh):

| Check | `amd64` | `arm64` | `riscv64` |
| :--- | :---: | :---: | :---: |
| Lazy MCU pre-boot (`MCU not started`, `off, switched off 0 times`) | PASS | PASS | PASS |
| `DEV_QUERY` (`GPU_INFO` arch 12.8 / 10 cores, `CSIF_INFO`, `TIMESTAMP_INFO`, `GROUP_PRIORITIES`) | PASS | PASS | PASS |
| `LATEST_FLUSH_ID` 64-bit & 32-bit `mmap` page (`flush_id=2`) | PASS | PASS | PASS |
| `MOV48+SYNC_ADD64`, `CS_TILER_OOM` chunk growth, & timeline syncobj (`target=10`) | PASS | PASS | PASS |
| Unmapped VA MMU fault -> `STATE_FATAL_FAULT (0x2)` | PASS | PASS | PASS |
| 3× 90 ms idle autosuspend/resume preserving work registers (`switched off 3 times`) | PASS | PASS | PASS |
| `hang 1` (status IRQ) & `hang 2` (masked IRQ + ping) -> `0x5` + `kept` & `after` survival | PASS | PASS | PASS |
| 5 s watchdog terminating 3 stuck groups with zero GPU reset (`resets` unchanged) | PASS | PASS | PASS |
| 10 ms turn scheduler + 100 ms starvation boost (`3 med + 1 low`, 20/20 each) | PASS | PASS | PASS |
| Live `debug.vb.drm.unbind=panthor` -> `kldload panthor.ko` -> job -> `kldunload panthor` (`ledger_rem=0`) | PASS | PASS | PASS |
| Clean `halt -p` power-off | PASS | PASS | PASS |

## 3. Host, Fuzz, & Model-Checker Verification

- **`tests/host_g4`:** Unit tests + 50,000-iteration deterministic fuzz covering `fwParse`, `linlonBsRegs`, `linlonDownscaleFits`, `mmuLockaddr`, `sky1Harvested`, `sky1S5ResetBit(119)` refusal, `plan`, `watchLook`/`heldBack`, and `PanthorSim`.
- **`check/` Models 33 & 34:** `panthor-fault-lock-order` (AS disable before `coreLock`) and `panthor-hang-recovery` (reset before failing jobs & releasing DMA) both pass clean and catch their planted bugs.

## 4. Physical Sky1 Hardware Readiness (Orange Pi 6 Plus)

`panthor_lib` encodes the verified CIX Sky1 hardware integration parameters from AbyssBSD-v2 (`RCSU 0x1500_0000`, `GPU 0x1501_0000`, `S5_RESET 0x1600_0000`, `SCMI PD 21`, clocks `31/32/272/30`, reset line `9`, explicit refusal of `gpu_rcsu_reset` line `119`, SYSC PBHA override `0x2200_0000` and 8 `SYSC_ALLOC` words, IRQs `0x10d/0x10e/0x10f`, and `arm64` `smc #0` factored out of `archSmpStartCpu` with 0 new `unsafe-audit.tsv` entries).
