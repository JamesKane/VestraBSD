#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# Milestone M8 In-Guest Heterogeneous Pipeline & Power/Unbind Verification Suite.

set -e

echo "=== M8: Engine discovery & seamless UEFI GOP handover check ==="
ENGINES=$(sysctl -n hw.dri.engines)
HO=$(sysctl -n hw.dri.fwfb_handed_over)
echo "engines: $ENGINES"
echo "fwfb_handed_over: $HO"
if [ "$HO" != "1" ]; then
    echo "FAIL expected seamless UEFI GOP handover (fwfb_handed_over=1), got $HO"
    exit 1
fi
ls -l /dev/dri/card0 /dev/dri/renderD128 /dev/media/vpu0 /dev/accel/npu0

echo "=== M8: 12-frame zero-copy VPU -> Mali GPU -> Sky1 Display + NPU + thermal cap + unbind ==="
/vb/m8_hetero_test

echo "=== M8: Post-pipeline telemetry & zero-leak assertions ==="
CPY=$(sysctl -n hw.dri.cpu_copy_bytes)
HOFFS=$(sysctl -n hw.dri.zero_copy_handoffs)
VPUF=$(sysctl -n hw.dri.vpu_frames)
GPUF=$(sysctl -n hw.dri.gpu_frames)
FLIPS=$(sysctl -n hw.dri.disp_flips)
NPUJ=$(sysctl -n hw.dri.npu_jobs)
REM=$(sysctl -n hw.dri.last_unbind_ledger_rem)
ABUF=$(sysctl -n hw.dri.active_dmabufs)
AFNC=$(sysctl -n hw.dri.active_fences)

echo "cpu_copy_bytes=$CPY handoffs=$HOFFS vpu=$VPUF gpu=$GPUF flips=$FLIPS npu=$NPUJ ledger_rem=$REM bufs=$ABUF fences=$AFNC"

if [ "$CPY" != "0" ]; then echo "FAIL cpu_copy_bytes=$CPY != 0"; exit 1; fi
if [ "$VPUF" -lt 12 ]; then echo "FAIL vpu_frames=$VPUF < 12"; exit 1; fi
if [ "$GPUF" -lt 12 ]; then echo "FAIL gpu_frames=$GPUF < 12"; exit 1; fi
if [ "$FLIPS" -lt 12 ]; then echo "FAIL disp_flips=$FLIPS < 12"; exit 1; fi
if [ "$NPUJ" -lt 1 ]; then echo "FAIL npu_jobs=$NPUJ < 1"; exit 1; fi
if [ "$REM" != "0" ]; then echo "FAIL last_unbind_ledger_rem=$REM != 0"; exit 1; fi
if [ "$ABUF" != "0" ]; then echo "FAIL active_dmabufs=$ABUF != 0"; exit 1; fi
if [ "$AFNC" != "0" ]; then echo "FAIL active_fences=$AFNC != 0"; exit 1; fi

echo "=== M8: Idle break-even power island check ==="
sleep 1
ISLOFF=$(sysctl -n hw.vb.power.islands_off)
echo "islands_off=$ISLOFF"
if [ "$ISLOFF" -lt 1 ]; then
    echo "FAIL expected idle islands powered down, got islands_off=$ISLOFF"
    exit 1
fi

echo "M8_HETERO_ALL_PASS"
