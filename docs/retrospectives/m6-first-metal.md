# Milestone M6 Retrospective: First Metal

**Date:** 2026-12-30  
**Milestone:** M6 — First metal (Native Vestra AML, Intel VT-d / AMD-Vi / ARM SMMUv3 IOMMUs, zero-unsafe NVMe / Intel `e1000e`+`igb`+`igc` / Realtek `rge` / USB 3.0 xHCI + `ukbd0` + `da0` / SDHCI / Platform Bus + SCMI v2.0, capacity/thermal-aware scheduler, interleaved NVMe benchmarks, flashable UEFI metal images)  
**Vestra toolchain snapshot:** `../../lang/Vestra` @ `32403fa` → updated to `265b00e` (`c9f32ba` linear `try?` fix + `fe04d1b` numeric `?.` methods + `std.math`/`std.text`/`std.fmt`) (`vestrac` release build)  
**Host environment:** Fedora Linux `x86_64` (Clang 23 + `ld.lld`, QEMU `x86_64`/`aarch64`/`riscv64`, EDK2)  
**Targets built & verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64`

---

## 1. Executive Summary

Milestone M6 added **+7,624 LOC** of pure-Vestra kernel and verification code, bringing VestraBSD to **65,891 LOC across 32 packages + `check/`** with **zero `.S` assembly files** and **49,847 LOC (75.7%) strictly zero-unsafe** (`forbid = ["RawMemory", "Mmio", "Asm", "Extern"]`).

- **Compiler stability:** **0 ICEs during M6 bring-up** across a 1,512-line native ACPI AML interpreter (`packages/lib/aml`), three hardware IOMMU backends (`packages/core/src/mem_iommu.vst`), and six real hardware drivers (`nvme`, `e1000`, `rge`, `xhci`, `sdhci`, `platform_bus`). **1 MIR codegen bug (`BUG-M6-01`)** found during post-M6 `try?` cleanup on `linear` return types was fixed upstream in `c9f32ba` (`265b00e`); both `VB-WORKAROUND-09` and M5's `VB-WORKAROUND-08` have been removed (**0 active compiler workarounds**).
- **Freestanding `std` adoption (`std = { toolchain = true }`):** Adopted zero-unsafe `std.endian`, `std.math`, and `std.text` across 14 packages (`foundation`, `arch`, `core`, `machine`, `lib/{mem,elf,geom,fs_ufs,fs_msdos,netparse,aml}`, `services/{fs_ufs,net}`, `contract/syscall`) with **0 added unsafe discharges**, replacing hand-rolled byte-order/text helpers and fixing overflow-wrapping alignment (`alignedUp(to: 4096)` / `dividedRoundingUp(by: 4096)`) in `mem_vmspace.vst`, `lease.vst`, and `dma.vst`.
- **Unsafe budget:** Every single M6 Layer 2 library (`lib/aml`, `lib/sched`, `machine` ACPI/FDT extensions), **all six Layer 4 metal drivers** (`packages/drivers/bus/src/{nvme,e1000,rge,xhci,sdhci,platform_bus}.vst`), and all Layer 5/6 projections (`/dev/pci`, `/dev/ukbd0`, `hw.acpi.*`, `hw.iommu.*`, `hw.usb.*`, `kern.sched.*`, forced unbind sysctls) carry **0 unsafe discharges**. Only `packages/core/src/mem_iommu.vst` added **11 audited `RawMemory` lines** (0 `Mmio` discharges — hardware IOMMU registers themselves are accessed exclusively through lease-granted `LiveRegs`!) to walk 4-level I/O page tables.
- **Verification bar:**
  - `./vb metaltest` passed on **all 3 ISAs** (`amd64` with both Intel VT-d AND AMD-Vi, `arm64` with ARM SMMUv3, `riscv64` with FDT): NVMe root `nda0` + secondary `nda1`, Intel `e1000e` `em0` DHCPv4/IPv6 SLAAC/`ping`/`ping6`/`fetch`/`pkg-static install vbhello`, USB 3.0 `xhci0` + live QEMU HMP `sendkey` into `ukbd0` verified in console `/bin/sh` + BOT/SCSI `da0` R/W, SDHCI `mmcsd0` R/W, live ACPI AML evaluation (`270` nodes / `40` devices on `amd64`, `247` nodes / `53` devices on `arm64`), `pciconf -l`/`devinfo`/`gpart show`, and forced `nvme1` + `xhci0` unbinds emptying their lease ledgers (`ledger_rem=0`).
  - `check/` expanded to **21/21 clean models, 28/28 planted bugs caught** (+3 M6 models: `iommu-iova-race`, `xhci-trb-unbind`, `sched-steal-thermal`).
  - `tests/host_m6` passed with **50,000 malformed AML table fuzz iterations** plus hybrid P/M/E + thermal + ISA-filter + misfit-steal scheduler tests.
  - `./vb bench` recorded interleaved VestraBSD vs. Stock FreeBSD 16 GENERIC NVMe benchmarks across all 3 ISAs in [`docs/benchmarks/m6-baseline.md`](../benchmarks/m6-baseline.md), and `./vb metalimg` generated flashable UEFI GPT images for all 3 ISAs.

---

## 2. What Went Well (Preserve These Vestra Strengths!)

1. **Zero-unsafe real metal drivers actually work cleanly at scale.** Writing NVMe 1.4 (`nda`), Intel `e1000e`/`igb`/`igc` (`em`/`igb`/`igc`), Realtek RTL8125/8126 (`rge`), USB 3.0 xHCI + HID boot keyboard (`ukbd0`) + BOT/SCSI (`da0`), SDHCI 3.0 (`mmcsd0`), and DW-I²C/GPIO/SCMI v2.0 under `forbid RawMemory, Mmio, Asm, Extern` was completely natural once `LiveRegs` and `DmaLoan`/`DmaCoherentHandle` were in place. Not a single metal driver needed a pointer cast or raw MMIO escape hatch.
2. **`defer` and `RawSpinLock.withLock` are required to protect manual spinlocks — `vestrac` does not guard manual `lock()`/`unlock()` pairs.** *(Correction from language team review)*: Inside `iommuAttachPci` and `iommuMapPages`, `vestrac` rejected a bare `return` inside `with RawMemory` only because the enclosing function returns a value — `return 0` while holding a manual `RawSpinLock` IS accepted and leaves the lock held. Auditing every manual `RawSpinLock` pair across the repository uncovered 3 real lock-leak bugs (`vmObjSetSize` in `mem_vmobj.vst`, plus `vmSpaceMunmap` and `vmSpaceMprotect` in `mem_vmspace.vst`, where early `return` bypassed `unlock()`). All safe manual pairs were converted to `defer { lock.unlock() }` or `RawSpinLock.withLock`.
3. **Exclusivity checking (`§5.4`) caught a stale `LiveRegs` borrow across `&mut` mutation.** In `initSmmuv3`, `lr = ic.regs.live()` was kept alive across `smmuSubmitCmd(&ic, ...)`; `vestrac` rejected reusing `lr` after mutating `ic` and forced re-acquiring a fresh `LiveRegs` borrow.
4. **Linear `DmaLoan` eliminated DMA unmap leaks across NVMe multi-page PRP transfers and xHCI BOT/SCSI transfers.** Every error path in `nvmeIoChunk` and `xhciMsdDoIo` is statically forced to call `loan.retire(...)` (which runs `iommuUnmapPages` + synchronous IOTLB flush before returning frames to the buddy allocator).
5. **Fast incremental workflow after `ERG-M4-01` fix.** Three-ISA `./vb check` (including full `vestrac audit --unsafe --asm --linkage` across `amd64`, `arm64`, and `riscv64`) now runs in ~20 seconds even at 65.9k LOC.

---

## 3. Compiler Bugs Found

| ID | Summary | Details & Workaround |
| :--- | :--- | :--- |
| **`BUG-M6-01`** | **`try?` on a `linear` return type trips MIR rule 6 (`_N is left holding a value`)** — **Fixed (`c9f32ba`)** | Discovered during post-M6 `try?` cleanup: calling `try?` on any function returning a `linear` type (`lease.leaseEnter` → `GateToken`, `dma.dmaAllocLoan` → `DmaLoan`, `enterProvider` → `(GateToken, ProviderInfo)`) passed `vestrac check`/`audit` cleanly, but failed MIR verification during codegen because the error path did not release the linear `Result`. **Fixed in `c9f32ba` (`265b00e`)**; all 19 `VB-WORKAROUND-09` sites (plus `VB-WORKAROUND-08` in `transport.vst`) have been deleted and converted directly to `try?`. |

Every other issue encountered during M6 bring-up was a kernel/hardware protocol bug (e.g., hoisting NVMe CQ1 head doorbell and xHCI ERDP/IMAN writes outside `SpinLock.withLock` caused a level-triggered INTx storm on `arm64` SMMUv3; missing `CTLFLAG_WR` bit in `CTL_SYSCTL_OIDFMT`; and missing `CTL_SYSCTL_NAME` entries for new M6 OIDs).

---

## 4. Language Ergonomics & Spec Friction

| ID | Priority | Summary | Concrete Kernel Example |
| :--- | :--- | :--- | :--- |
| **`ERG-M6-01`** | P2 (no change planned) | **Multi-binding `if let`** (`if let a = f(), let b = g()`) is not supported | In `packages/drivers/bus/src/e1000.vst`, reading 3 EEPROM words (`w0`, `w1`, `w2`) can be flattened with `match (f(), g(), h()) { case (let a?, let b?, let c?): ... case _: () }` (note: this evaluates all three calls even if the first returns `nil`). |
| **`ERG-M6-02`** | Intended (`§3`) | **Dot-leading line continuation (`§3`) with implicit enum case as block tail expression** | In `packages/core/src/exec_sched.vst`, putting `;` before the dot (`sawPerf = true; .perf`) separates the statements cleanly without spelling out `schedlib.CpuClass.perf`; `vestrac`'s diagnostic already suggests this. |
| **`ERG-M6-03`** | ~~P1~~ **Withdrawn** | ~~Optional inference in `if let r = do { try ... } catch _ { nil }`~~ | Vestra already provides `try?` (`SPEC §8`), e.g. `if let r = try? lease.leaseGrantRegs(...) { ... }`. All 54 single-`try` `do { try ... } catch _ { nil }` sites across the codebase (35 non-linear + 19 `linear` after `c9f32ba`) have been replaced with `try?` and their helper `*Opt` bindings removed. |

---

## 5. Active Workarounds

**None (0 active `VB-WORKAROUND-*` workarounds across the entire repository).** Both `VB-WORKAROUND-09` (`BUG-M6-01`, 19 linear `try?` sites) and `VB-WORKAROUND-08` (`BUG-M5-01`, `transport.vst` `Packet` allocation in `while` loop) were removed on `vestrac` `265b00e`.

---

## 6. Benchmark & Hardware Notes (Charter D12)

Interleaved A/B/A/B NVMe benchmarks (`./vb bench`, see [`docs/benchmarks/m6-baseline.md`](../benchmarks/m6-baseline.md)):

- **Wins on first metal:** VestraBSD M6 already beats Stock FreeBSD 16 GENERIC on `mmap_fault_ns` across **all 3 ISAs** (0.72x on `amd64`, 0.29x on `arm64`, 0.36x on `riscv64`), on `fork_exit_us` on `arm64` (0.37x) and `riscv64` (0.40x), and on **NVMe 4 KiB IOPS on `arm64` even with ARM SMMUv3 enabled** (7,094 vs 4,435 IOPS = **1.60x**).
- **Honest M7/M8 optimization targets:**
  - `getpid_ns` on `amd64` (7,905 ns vs 84 ns) reflects full trapframe save/restore + unoptimized `dispatchSyscall` + `SpinLock` table lookup without a lockless fastpath or vDSO.
  - `tcp_lo_mb_s` (6–8 MiB/s) reflects single-segment loopback pacing on the 10 ms tick rather than direct immediate RX worker wakeup.
  - `broad_ms` (1–2 ms vs 217–1647 ms) indicates `system(3)` returned early on VestraBSD and needs investigation in M7 so broad-workload comparisons are apples-to-apples.

---

## 7. Recommendations for the Vestra Team (Next Milestone: M7 Power Proof)

1. **Kernel-side idiom hygiene for M7:** Use `try?` (`SPEC §8`) for single-`try` fallible calls, prefer `defer { lock.unlock() }` / `RawSpinLock.withLock` over manual `lock()`/`unlock()` pairs, use `; .case` when a block tail expression is an implicit enum case, and use `match (f(), g(), h())` when flattening independent `Optional` checks.
2. **Preserve `forbid`, `linear`, `LiveRegs` exclusivity, and `vestrac audit` performance:** All four paid massive dividends during M6 real-hardware bring-up.
