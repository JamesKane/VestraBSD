# LLD: Hardware IOMMU & DMA Isolation (`iommu`)

*Status: Accepted (2026-12-30). Milestone: M6 (First metal).*

## 1. Purpose and Scope

Implement the Layer 3 IOMMU core (`packages/core/src/mem_iommu.vst`) with three hardware backends — **Intel VT-d** (`DMAR`), **AMD-Vi** (`IVRS`), and **ARM SMMUv3** (`IORT`/FDT) — wired transparently into `core.dma` (`dmaAllocCoherent`, `dmaMapBuffer`, `dmaUnmapBuffer`, `dmaFreeCoherent`) and `core.lease` Step 5 device isolation. Every zero-unsafe Layer 4 driver (`nvme`, `e1000`, `rge`, `xhci`, `sdhci`, `virtio-*`) gains full hardware DMA isolation with zero driver changes.

## 2. Vestra Types & Hardware Backends

```vestra
public enum IommuBackend: UInt8 {
    case none = 0
    case intelVtd = 1
    case amdVi = 2
    case armSmmuv3 = 3
}

public struct IommuDomain {
    public var active: Bool
    public var domainId: UInt16
    public var ptRootPa: UInt64   // 4-level 48-bit I/O page table root
    public var nextIova: UInt64   // starts at 0x1000_0000 (IOVA 0 unmapped)
    public var mappedPages: UInt64
    public var unmappedPages: UInt64
    public var iotlbFlushes: UInt64
}
```

### Hardware Backends
1. **Intel VT-d (`IommuBackend.intelVtd`)**:
   - Discovered from ACPI `DMAR` DRHD descriptors in `packages/machine`.
   - Allocates 4 KiB Root Table + per-bus Context Tables mapping PCI `(bus, dev, func)` to a 4-level Second-Level Page Table (48-bit AGAW, 4 KiB pages, `R|W` permissions).
   - Executes `GCMD.SRTP`, global context-cache invalidation (`CCMD`), global/domain `IOTLB` invalidation (`IOTLB_REG`), and enables `GCMD.TE` translation (plus `IRTA` detection when `ECAP.IR` is set).
2. **AMD-Vi (`IommuBackend.amdVi`)**:
   - Discovered from ACPI `IVRS` IVHD descriptors in `packages/machine`.
   - Programs Device Table Base (`DTE` per PCI BDF: `V|TV|IR|IW|Mode=4`), Command Buffer + Event Log rings in coherent physical memory, issues `INVALIDATE_DEVTAB_ENTRY` and `INVALIDATE_IOMMU_PAGES` commands, and enables `Control.IommuEn`.
3. **ARM SMMUv3 (`IommuBackend.armSmmuv3`)**:
   - Discovered from ACPI `IORT` or FDT `arm,smmu-v3` in `packages/machine`.
   - Programs Linear Stream Table (`STRTAB_BASE`, STE per PCI/platform `StreamID`), Stage-1 Context Descriptor (`CD`, 48-bit TTBR0, 4 KiB granule), `CMDQ` + `EVENTQ`, issues `CMD_CFGI_STE`, `CMD_TLBI_NH_ALL`, and `CMD_SYNC`, and enables `CR0.SMMUEN | CR0.CMDQEN | CR0.EVENTQEN`.

## 3. DMA & Lease Teardown Integration

- `iommuAttachPci(bus: UInt8, dev: UInt8, funcNum: UInt8) -> UInt16` binds a PCI function to a dedicated `IommuDomain` when an IOMMU backend is active.
- `core.dma`:
  - `dmaAllocCoherent` and `dmaMapBuffer` allocate aligned IOVAs starting at `0x1000_0000` (leaving IOVA `0` permanently unmapped to trap null-pointer DMA), install direction-restricted I/O PTEs (`TO_DEVICE` = RO, `FROM_DEVICE` = WO, `BIDIR` = RW), and return `busAddr = iova` inside the handle / `linear struct DmaLoan`.
  - `dmaFreeCoherent` and `dmaUnmapBuffer` clear PTEs and execute synchronous `iommuFlushIotlb(domainId)` **before** freeing physical frames back to `mem_frames` (preventing DMA use-after-free).
- On Step 5 of `core.lease` ending (`pciIsolateDev`), the device's VT-d Context / AMD-Vi DTE / SMMUv3 STE is cleared and flushed synchronously.

## 4. Capability & Lock Order

- `packages/core/src/mem_iommu.vst` sits in Layer 3 (audited `RawMemory`/`Mmio` strictly for hardware IOMMU tables/registers, every discharge carrying a `// Safety:` comment).
- Lock rank: `sync.RANK_IOMMU = 48` (strictly below `RANK_FRAMES = 50`, above `RANK_ZONE = 40` and all L4 driver locks).

## 5. Verification Plan

- Stateless model checker `check/`: Model 19 (`iommu-iova-race`, verifying IOTLB invalidation occurs strictly before frame reuse; planted bug skips IOTLB flush and is caught).
- `tests/host_m6`: fuzzes ACPI `DMAR`/`IVRS`/`IORT` table parsers.
- Live QEMU verification (`./vb metaltest`):
  - `amd64` primary boot with `-device intel-iommu,intremap=on` (VT-d active for NVMe, `e1000e`, `xhci`, `sdhci`).
  - `amd64` secondary boot with `-device amd-iommu` (AMD-Vi active).
  - `arm64` boot with `-machine virt,iommu=smmuv3` (SMMUv3 active for NVMe, `e1000e`, `xhci`, `sdhci`).
  - `hw.iommu.{backend,domains,mapped_pages,iotlb_flushes}` verified non-zero via `sysctl`.

## 6. Explicit Non-Goals

- SVA / PASID / PRI shared virtual addressing for GPUs/NPUs (deferred to Track G2 / M8).
