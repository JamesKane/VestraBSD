#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
set -eu

echo "=== Track G1-G2 /dev/dri & sysctl inspection ==="
ls -l /dev/dri
sysctl hw.dri.count hw.dri.0.name hw.dri.0.busid hw.dri.1.name hw.dri.1.busid hw.dri.engines hw.dri.vt_master

echo "=== Running /vb/g_drm_test ==="
/vb/g_drm_test

echo "=== Post-unbind sysctl verification ==="
sysctl hw.dri.count hw.dri.fwfb_handed_over hw.dri.last_unbind_ledger_rem hw.dri.active_dmabufs hw.dri.active_fences hw.dri.zero_copy_handoffs hw.dri.cpu_copy_bytes
echo "TRACK_G_ALL_PASS"
