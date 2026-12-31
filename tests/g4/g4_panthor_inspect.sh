#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# Track G4 In-Guest Arm Mali-G720-Immortalis CSF GPU Verification Suite.

set -e

echo "=== Track G4: Lazy MCU pre-boot check ==="
MCU_PRE=$(sysctl -n dev.panthor.0.mcu)
PWR_PRE=$(sysctl -n dev.panthor.0.power)
echo "pre-boot mcu: $MCU_PRE"
echo "pre-boot power: $PWR_PRE"
case "$MCU_PRE" in
    *"MCU not started"*) ;;
    *) echo "FAIL expected lazy MCU not started, got: $MCU_PRE"; exit 1 ;;
esac
case "$PWR_PRE" in
    *"off, switched off 0 times"*) ;;
    *) echo "FAIL expected pre-boot power off/0, got: $PWR_PRE"; exit 1 ;;
esac

echo "=== Track G4: Basic UAPI, LATEST_FLUSH_ID, Tiler OOM, Timeline & MMU Fault ==="
/vb/pt_job basic

MCU_POST=$(sysctl -n dev.panthor.0.mcu)
echo "post-boot mcu: $MCU_POST"
case "$MCU_POST" in
    *"MCU running, interface 3.13"*) ;;
    *) echo "FAIL expected MCU running interface 3.13 after lazy boot, got: $MCU_POST"; exit 1 ;;
esac

echo "=== Track G4: 3x 90ms idle autosuspend/resume (work register preservation) ==="
/vb/pt_job idle 3 90
PWR_IDLE=$(sysctl -n dev.panthor.0.power)
echo "post-idle power: $PWR_IDLE"
case "$PWR_IDLE" in
    *"switched off 0 times"*) echo "FAIL GPU never autosuspended during 90ms idle"; exit 1 ;;
esac

echo "=== Track G4: Hang recovery (kind=1 status IRQ, kind=2 masked IRQ + ping) ==="
/vb/pt_job hang 1
/vb/pt_job hang 2

echo "=== Track G4: 5 s watchdog (3 stuck groups terminated, zero GPU reset) ==="
/vb/pt_job limit 3

echo "=== Track G4: 10 ms turn scheduler & 100 ms starvation boost ==="
/vb/pt_job share 3 1

echo "=== Track G4: Forced unbind -> kldload panthor.ko -> job -> kldunload panthor ==="
sysctl debug.vb.drm.unbind=panthor
REM1=$(sysctl -n hw.dri.last_unbind_ledger_rem)
echo "panthor unbind ledger_rem=$REM1"
if [ "$REM1" != "0" ]; then
    echo "FAIL panthor unbind leaked grants: $REM1"
    exit 1
fi

kldload /boot/kernel/panthor.ko
kldstat | grep panthor
/vb/pt_job basic
kldunload panthor
REM2=$(sysctl -n kern.vb.modules.last_unload_ledger_rem)
echo "panthor.ko unload ledger_rem=$REM2"
if [ "$REM2" != "0" ]; then
    echo "FAIL panthor.ko unload leaked grants: $REM2"
    exit 1
fi

echo "VB_G4_PANTHOR_TEST_OK"
echo "TRACK_G4_ALL_PASS"
