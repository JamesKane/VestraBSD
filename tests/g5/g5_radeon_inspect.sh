#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# Track G5 In-Guest Radeon RDNA2 (Raphael) & Southern Islands (FirePro D700)
# `amdgpu.ko` Verification Suite.

set -e

echo "=== Track G5: kldload amdgpu.ko & dynamic sysctls ==="
kldload /boot/kernel/amdgpu.ko
kldstat | grep amdgpu

CHIP0=$(sysctl -n dev.drmn.0.chip)
CHIP1=$(sysctl -n dev.drmn.1.chip)
echo "drmn0 chip=$CHIP0 vram=$(sysctl -n dev.drmn.0.vram) sink=$(sysctl -n dev.drmn.0.sink)"
echo "drmn1 chip=$CHIP1 vram=$(sysctl -n dev.drmn.1.vram) dpm=$(sysctl -n dev.drmn.1.dpm)"
[ "$CHIP0" = "raphael" ] || { echo "FAIL expected drmn0=raphael, got $CHIP0"; exit 1; }
[ "$CHIP1" = "tahiti" ] || { echo "FAIL expected drmn1=tahiti, got $CHIP1"; exit 1; }

echo "=== Track G5: Raphael UAPI, GFX/Compute/SDMA, amdsync, 2-FD isolation, PRIME, KMS, Ring Hang ==="
/vb/rad_job raphael

echo "=== Track G5: Raphael Mode-2 chip reset (VRAM preserved) ==="
sysctl dev.drmn.0.chip_reset=1
/vb/rad_job vram_lost 0 0
/vb/rad_job raphael

echo "=== Track G5: FirePro D700 Far VRAM EPERM, SI 2-level GPUVM, SI-DMA ==="
/vb/rad_job d700

echo "=== Track G5: Mac Pro 6,1 plimit clamp (850 -> 300 -> 850 MHz) ==="
/vb/rad_job sclk 1 850
sysctl dev.drmn.1.plimit=1
/vb/rad_job sclk 1 300
DPM_CLAMP=$(sysctl -n dev.drmn.1.dpm)
echo "D700 clamped dpm: $DPM_CLAMP"
sysctl dev.drmn.1.plimit=0
/vb/rad_job sclk 1 850
echo "D700 restored dpm: $(sysctl -n dev.drmn.1.dpm)"

echo "=== Track G5: SI PCI-config chip reset (shadow compare, VRAM preserved) ==="
sysctl dev.drmn.1.chip_reset=1
/vb/rad_job vram_lost 1 0
/vb/rad_job d700

echo "=== Track G5: kldunload amdgpu (ledger_rem == 0, sysctls removed) ==="
kldunload amdgpu
REM=$(sysctl -n kern.vb.modules.last_unload_ledger_rem)
echo "amdgpu.ko unload ledger_rem=$REM"
if [ "$REM" != "0" ]; then
    echo "FAIL amdgpu.ko unload leaked grants: $REM"
    exit 1
fi
if sysctl -n dev.drmn.0.chip >/dev/null 2>&1; then
    echo "FAIL dev.drmn.0.chip still present after kldunload amdgpu"
    exit 1
fi

echo "VB_G5_RADEON_TEST_OK"
echo "TRACK_G5_ALL_PASS"
