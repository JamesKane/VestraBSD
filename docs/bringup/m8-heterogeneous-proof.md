# Milestone M8 Heterogeneous Proof Bring-Up & Verification Report

*Published: 2026-12-31.*

VestraBSD Milestone M8 (building on Track G3 Sky1 Display Chain and Track G4 Arm Mali-G720-Immortalis CSF GPU) proves an end-to-end zero-copy heterogeneous multimedia pipeline — **Sky1 Linlon VPU (`/dev/media/vpu0`) → Arm Mali-G720 CSF GPU (`/dev/dri/renderD128`) → Sky1 Linlon-D6 Display Chain (`/dev/dri/card0`)** plus **Sky1 Zhouyi NPU (`/dev/accel/npu0`)** — under a single unified `soc-package` thermal budget, with zero CPU buffer copies, graceful thermal degradation, idle break-even island power-down, and live mid-stream single-engine unbinds across `amd64`, `arm64`, and `riscv64`.

## 1. Architecture & Zero-Unsafe Scope

- **Track G3 Sky1 Display Chain ([`packages/lib/accel/src/accel.vst`](../../packages/lib/accel/src/accel.vst), [`packages/drivers/bus/src/sky1_display.vst`](../../packages/drivers/bus/src/sky1_display.vst)):** 100% zero-unsafe.
  - 5-component aggregate (`sky1-dpu`, `sky1-dptx`, `sky1-phy`, `sky1-panel`, `sky1-backlight`) governed by `CompAgg`.
  - AbyssBSD-verified Linlon-D6 1PPC timing validation (`linlonBsRegs`, `linlonDownscaleFits`), seamless UEFI GOP hand-over (`simpledrm -> sky1_dpu` on `/dev/dri/card0`, `hw.dri.fwfb_handed_over=1`), `disp-dpu` power island hold, and fence-synchronized zero-copy atomic scan-out.
- **Track G4 Arm Mali-G720-Immortalis CSF GPU ([`track-g4-panthor.md`](track-g4-panthor.md)):** 100% zero-unsafe (`panthor_lib`, `drivers.panthor`, `modules/panthor`), exposing Panthor 1.6 UAPI and the M8 zero-copy composite path (`0x5f`) coupled to `power_thermal` (`gpu-mali` demand & island hold).
- **Milestone M8 Media VPU & Zhouyi NPU ([`packages/drivers/bus/src/sky1_media.vst`](../../packages/drivers/bus/src/sky1_media.vst), [`packages/contract/abi/src/drm_layouts.vst`](../../packages/contract/abi/src/drm_layouts.vst), [`packages/contract/syscall/src/drm_ops.vst`](../../packages/contract/syscall/src/drm_ops.vst)):** 100% zero-unsafe.
  - `/dev/media/vpu0` (`'M'` ioctls `MEDIA_IOC_QUERY_CAPS` & `MEDIA_IOC_SUBMIT_DECODE`, `vpu-linlon` island) and `/dev/accel/npu0` (`'N'` ioctls `NPU_IOC_QUERY_CAPS` & `NPU_IOC_SUBMIT_JOB`, `npu-zhouyi` island, 28.8 TOPS).
  - Unified `soc-package` thermal coupling (`power_thermal.thermalSetEngineDemand` + `accel_lib.heteroEvalQos`): under tight power/temperature limits, VPU, GPU, and NPU degrade QoS tier (`0 -> 2`) while keeping `allocated_mw <= group_budget_mw`.

## 2. Automated Verification (`./vb heterotest`)

```sh
./vb heterotest amd64 arm64 riscv64
```

Verified on all three ISAs (`amd64`, `arm64`, `riscv64`) on 2026-12-31 using the unmodified FreeBSD 16.0 binary [`tests/m8/m8_hetero_test.c`](../../tests/m8/m8_hetero_test.c) and [`tests/m8/m8_hetero_inspect.sh`](../../tests/m8/m8_hetero_inspect.sh):

| Check | `amd64` | `arm64` | `riscv64` |
| :--- | :---: | :---: | :---: |
| Seamless GOP hand-over (`simpledrm -> sky1_dpu`, `fwfb_handed_over=1`) | PASS | PASS | PASS |
| All 5 engines online (`sky1_dpu`, `virtio_gpu`, `panthor`, `sky1-linlon-vpu`, `sky1-zhouyi-npu`) | PASS | PASS | PASS |
| 12-frame zero-copy pipeline (VPU -> Mali GPU -> Display + `kqueue` `EVFILT_READ`) | `12/12`, `cpu_copy_bytes=0` | `12/12`, `cpu_copy_bytes=0` | `12/12`, `cpu_copy_bytes=0` |
| Zhouyi NPU tensor job on shared `dma-buf` (`28.8 TOPS`) | PASS (`npu_jobs=1`) | PASS (`npu_jobs=1`) | PASS (`npu_jobs=1`) |
| Tight thermal cap (`5000 mW @ 83 °C`): graceful QoS degradation (`0 -> 2`, `alloc <= budget`) | `3300 <= 3500 mW` | `3300 <= 3500 mW` | `3300 <= 3500 mW` |
| Live mid-stream open-FD unbind of `vpu`, `gpu`, `disp` -> `ENXIO`, `ledger_rem=0` | PASS | PASS | PASS |
| Post-unbind resource leak check (`active_dmabufs=0`, `active_fences=0`) | PASS | PASS | PASS |
| Idle break-even power island power-down (`islands_off >= 1`) | PASS | PASS | PASS |
| Clean `halt -p` power-off | PASS | PASS | PASS |

## 3. Regressions & Static Audit

- **`./vb check`:** 0 new `unsafe-audit.tsv` entries across all 3 ISAs (locked at 156 audited entries; **79.7%** whole-kernel zero-unsafe across 94,976 LOC).
- **`./vb test`:** `abi --check` (380 headers, 98 errnos, 494 syscalls, 577 ioctls), 16/16 compiler probes, all 12 host/fuzz suites (`tests/host_g4` 50,000-iter fuzz), `check/` **34/34 clean models passed, 43/43 planted bugs caught** (Models 31–34 added for display component teardown, mid-stream unbind, panthor fault lock ordering, and panthor hang recovery), and 9/9 negative build gates.
- **Cross-subsystem regressions:** `./vb drmtest amd64`, `./vb modtest amd64`, and `./vb powertest amd64` all PASS.
