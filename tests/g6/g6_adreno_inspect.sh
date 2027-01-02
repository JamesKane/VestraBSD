#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# Track G6 In-Guest Qualcomm Adreno 690 (`msm.ko`) & SC8280XP MDSS v8.1 Suite.

set -e

echo "=== Track G6: kldload msm.ko & dynamic dev.msm.0.* sysctls ==="
kldload /boot/kernel/msm.ko
kldstat | grep msm

FREQ=$(sysctl -n dev.msm.0.freq_mhz)
PWR=$(sysctl -n dev.msm.0.power_state)
DISP=$(sysctl -n dev.msm.0.display_mode)
echo "msm0 freq=${FREQ}MHz power=${PWR} display=${DISP}"
[ "$FREQ" = "690" ] || { echo "FAIL expected 690 MHz, got $FREQ"; exit 1; }
[ "$PWR" = "active" ] || { echo "FAIL expected active, got $PWR"; exit 1; }

echo "=== Track G6: Trigger IFPC GX collapse -> fenced doorbell wake on submit ==="
sysctl dev.msm.0.ifpc_count=1
[ "$(sysctl -n dev.msm.0.power_state)" = "ifpc" ] || { echo "FAIL expected ifpc state"; exit 1; }

echo "=== Track G6: msm v1.13 UAPI, VM_BIND, PM4, sync_file, timeline, 2-FD isolation, PRIME, MDSS atomic, hang recovery ==="
/vb/adren_job

[ "$(sysctl -n dev.msm.0.power_state)" = "active" ] || { echo "FAIL expected active after IFPC wake"; exit 1; }
VB=$(sysctl -n dev.msm.0.vblanks)
echo "post-test vblanks=$VB resets=$(sysctl -n dev.msm.0.resets)"
[ "$VB" != "0" ] || { echo "FAIL expected vblanks > 0"; exit 1; }

echo "=== Track G6: kldunload msm (ledger_rem == 0, sysctls removed) ==="
kldunload msm
REM=$(sysctl -n kern.vb.modules.last_unload_ledger_rem)
echo "msm.ko unload ledger_rem=$REM"
if [ "$REM" != "0" ]; then
    echo "FAIL msm.ko unload leaked grants: $REM"
    exit 1
fi
if sysctl -n dev.msm.0.freq_mhz >/dev/null 2>&1; then
    echo "FAIL dev.msm.0.freq_mhz still present after kldunload msm"
    exit 1
fi

echo "VB_G6_ADRENO_TEST_OK"
echo "TRACK_G6_ALL_PASS"
