# Milestone M6 First-Metal Bring-Up Guide

VestraBSD Milestone M6 builds flashable UEFI GPT metal images for all three 64-bit targets (`amd64`, `arm64`, `riscv64`) with real PCIe hardware drivers, hardware IOMMU isolation, native Vestra ACPI AML evaluation, and capacity/thermal-aware scheduling.

## 1. Building Flashable Metal Images

```sh
./vb metalimg amd64 arm64 riscv64
```

This produces three self-contained UEFI GPT raw disk images (32 MiB FAT32 ESP with stock FreeBSD 16 `loader.efi` + UFS2 multi-user root partition):

- `build/amd64/metal/vestrabsd-amd64.img`
- `build/arm64/metal/vestrabsd-arm64.img`
- `build/riscv64/metal/vestrabsd-riscv64.img`

Flash to a USB stick, microSD card, or NVMe drive with `dd`:

```sh
sudo dd if=build/arm64/metal/vestrabsd-arm64.img of=/dev/sdX bs=4M status=progress conv=fsync
```

## 2. Target Reference Hardware

| Target | ISA | Firmware / Tables | IOMMU | Storage | Network | USB / Console |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Orange Pi 6 Plus** (CIX Sky1) | `arm64` | UEFI + ACPI/FDT (`IORT`, `PPTT`, `DSDT`, `arm,smmu-v3`, `arm,scmi`) | ARM SMMUv3 | NVMe (`nda0`), SDHCI (`mmcsd0`) | Realtek RTL8125/8126 (`rge0`) | xHCI (`xhci0`, `ukbd0`, `da0`), PL011/DW-APB UART (`ttyu0`) |
| **AMD Ryzen / X870E** | `amd64` | UEFI + ACPI (`DMAR`/`IVRS`, `MADT`, `MCFG`, `DSDT`/`SSDT`) | AMD-Vi / Intel VT-d | NVMe (`nda0`) | Intel `igc`/`igb`/`e1000e` (`em0`) / Realtek `rge0` | xHCI (`xhci0`, `ukbd0`, `da0`), 16550 UART (`ttyu0`) |
| **RISC-V 64 UEFI/FDT** | `riscv64` | UEFI + FDT (`riscv,plic0`, `pci-host-ecam-generic`) | Direct / FDT | NVMe (`nda0`), SDHCI (`mmcsd0`) | Intel `e1000e` (`em0`) / Realtek `rge0` | xHCI (`xhci0`, `ukbd0`, `da0`), NS16550A UART (`ttyu0`) |

## 3. Verifying Hardware Bring-Up

After logging in as `root` on the serial console (`115200 8N1`) or USB HID keyboard (`ukbd0`):

```sh
pciconf -l                         # PCIe ECAM devices & bound drivers
devinfo                            # Device tree including iommu0
gpart show                         # GPT layout on nda0 / da0 / mmcsd0
sysctl hw.iommu.backend hw.iommu.enabled hw.iommu.mapped_pages hw.iommu.iotlb_flushes
sysctl hw.acpi.aml_tables hw.acpi.aml_nodes hw.acpi.aml_devices
sysctl kern.sched.name kern.sched.cpu_classes kern.sched.steals
sysctl hw.usb.controllers hw.usb.keyboards hw.usb.disks
```

## 4. Automated Hardware-Emulation Verification

Run the full M6 QEMU hardware-emulation suite (NVMe root `nda0` + secondary `nda1`, Intel `e1000e` `em0` DHCP/ping/ping6/fetch/`pkg`, USB 3.0 `xhci0` + live HMP `sendkey` to `ukbd0` + `da0` R/W, SDHCI `mmcsd0` R/W, live ACPI AML, Intel VT-d + AMD-Vi + ARM SMMUv3, and forced `nvme1`/`xhci0` unbinds verifying `ledger_rem=0`):

```sh
./vb metaltest amd64 arm64 riscv64
```
