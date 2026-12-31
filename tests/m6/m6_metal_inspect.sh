#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# M6 Hardware-Emulation Verification Script (runs inside VestraBSD booted on
# real NVMe root nda0, secondary NVMe nda1, Intel e1000e em0, USB 3.0 xhci0 +
# ukbd0 + da0, SDHCI mmcsd0, live ACPI AML, and hardware IOMMU VT-d / AMD-Vi / SMMUv3).
set -e
trap 'echo "M6_INSPECT_FAILED"' EXIT

echo "=== M6_METAL_BEGIN ==="

echo "[1] PCIe device discovery (pciconf -l)"
pciconf -l | head -n 20
pciconf -l | grep -q "nvme0@" || { echo "FAIL: nvme0 missing from pciconf"; exit 1; }
pciconf -l | grep -q "em0@" || { echo "FAIL: em0 missing from pciconf"; exit 1; }
pciconf -l | grep -q "xhci0@" || { echo "FAIL: xhci0 missing from pciconf"; exit 1; }
pciconf -l | grep -q "sdhci0@" || { echo "FAIL: sdhci0 missing from pciconf"; exit 1; }
echo "PCI_OK"

echo "[2] Device tree (devinfo)"
devinfo | head -n 20

echo "[3] GEOM NVMe root, USB disk, and SDHCI card"
gpart show | head -n 20
test -c /dev/nda0 || { echo "FAIL: /dev/nda0 missing"; exit 1; }
test -c /dev/nda1 || { echo "FAIL: /dev/nda1 missing"; exit 1; }
test -c /dev/da0 || { echo "FAIL: /dev/da0 missing"; exit 1; }
test -c /dev/mmcsd0 || { echo "FAIL: /dev/mmcsd0 missing"; exit 1; }
test -c /dev/ukbd0 || { echo "FAIL: /dev/ukbd0 missing"; exit 1; }
echo "GEOM_DEVS_OK"

echo "[4] USB BOT/SCSI (/dev/da0) and SDHCI (/dev/mmcsd0) block R/W verification"
dd if=/dev/zero of=/tmp/pat_da0 bs=512 count=1
printf 'VESTRABSD_USB_DA0_BLOCK_OK_2026' | dd of=/tmp/pat_da0 bs=31 count=1 conv=notrunc
dd if=/tmp/pat_da0 of=/dev/da0 bs=512 count=1
DA0_RD=$(dd if=/dev/da0 bs=512 count=1 | head -c 31)
[ "$DA0_RD" = "VESTRABSD_USB_DA0_BLOCK_OK_2026" ] || { echo "FAIL: da0 readback mismatch: '$DA0_RD'"; exit 1; }
echo "USB_DA0_RW_OK"

dd if=/dev/zero of=/tmp/pat_sd0 bs=512 count=1
printf 'VESTRABSD_SDHCI_MMCSD0_OK_2026!' | dd of=/tmp/pat_sd0 bs=31 count=1 conv=notrunc
dd if=/tmp/pat_sd0 of=/dev/mmcsd0 bs=512 count=1
SD0_RD=$(dd if=/dev/mmcsd0 bs=512 count=1 | head -c 31)
[ "$SD0_RD" = "VESTRABSD_SDHCI_MMCSD0_OK_2026!" ] || { echo "FAIL: mmcsd0 readback mismatch: '$SD0_RD'"; exit 1; }
echo "SDHCI_MMCSD0_RW_OK"

echo "[5] IOMMU, ACPI AML, Scheduler, and USB sysctls"
IOMMU_BE=$(sysctl -n hw.iommu.backend)
IOMMU_EN=$(sysctl -n hw.iommu.enabled)
IOMMU_MP=$(sysctl -n hw.iommu.mapped_pages)
IOMMU_FL=$(sysctl -n hw.iommu.iotlb_flushes)
AML_T=$(sysctl -n hw.acpi.aml_tables)
AML_N=$(sysctl -n hw.acpi.aml_nodes)
AML_D=$(sysctl -n hw.acpi.aml_devices)
SCH_NM=$(sysctl -n kern.sched.name)
SCH_CL=$(sysctl -n kern.sched.cpu_classes)
USB_HC=$(sysctl -n hw.usb.controllers)
USB_KB=$(sysctl -n hw.usb.keyboards)
USB_DK=$(sysctl -n hw.usb.disks)
echo "IOMMU backend=$IOMMU_BE enabled=$IOMMU_EN mapped_pages=$IOMMU_MP flushes=$IOMMU_FL"
echo "ACPI aml_tables=$AML_T aml_nodes=$AML_N aml_devices=$AML_D"
echo "SCHED name=$SCH_NM cpu_classes=$SCH_CL"
echo "USB controllers=$USB_HC keyboards=$USB_KB disks=$USB_DK"
[ "$USB_HC" -ge 1 ] || { echo "FAIL: no xhci controllers"; exit 1; }
[ "$USB_KB" -ge 1 ] || { echo "FAIL: no ukbd keyboards"; exit 1; }
[ "$USB_DK" -ge 1 ] || { echo "FAIL: no usb disks"; exit 1; }

echo "[6] Intel e1000e (em0) networking over hardware IOMMU: DHCP, ping, ping6, fetch, pkg"
ifconfig em0 up
dhclient em0
ifconfig em0 | grep -q "inet 10.0.2.15" || { echo "FAIL: em0 DHCP lease missing"; exit 1; }
ping -c 2 10.0.2.2 >/dev/null || { echo "FAIL: ping over em0 failed"; exit 1; }
ping6 -c 2 fd00:5642::2 >/dev/null || { echo "FAIL: ping6 over em0 failed"; exit 1; }
FETCH_OUT=$(fetch -q -o - http://10.0.2.2/test.txt)
[ "$FETCH_OUT" = "VESTRABSD_MIRROR_OK" ] || { echo "FAIL: fetch over em0 got '$FETCH_OUT'"; exit 1; }
mkdir -p /etc/pkg /usr/local/sbin /usr/local/bin
fetch -q -o /tmp/pkg.pkg http://10.0.2.2/Latest/pkg.pkg
tar -xf /tmp/pkg.pkg -C /
/usr/local/sbin/pkg-static install -y vbhello >/dev/null
PKG_OUT=$(/usr/local/bin/vbhello)
[ "$PKG_OUT" = "VBHELLO_PKG_OK" ] || { echo "FAIL: vbhello pkg output '$PKG_OUT'"; exit 1; }
echo "E1000E_NET_OK"

echo "[7] Forced unbind of secondary NVMe (nvme1)"
NV_REM=$(sysctl -n kern.vestrabsd.nvme_unbind=1 2>/dev/null || sysctl kern.vestrabsd.nvme_unbind=1 | awk '{print $NF}')
echo "NVME1_UNBIND_REM=$NV_REM"
test ! -c /dev/nda1 || { echo "FAIL: /dev/nda1 survived forced unbind"; exit 1; }
echo "NVME1_UNBIND_OK"

trap - EXIT
echo "=== M6_READY_FOR_USB_KEY ==="
