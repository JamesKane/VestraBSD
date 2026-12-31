#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# VestraBSD M7 Power Proof In-Guest Verification Script.
# Runs on amd64, arm64, and riscv64 in QEMU via `./vb powertest`.
set -eu

echo "=== M7_POWER_START ==="

# 1. Wait past break-even timers (~700ms) so all unused islands power OFF!
sleep 1
PEER=$(sysctl -n hw.vb.power.peer)
TOT=$(sysctl -n hw.vb.power.islands_total)
ON=$(sysctl -n hw.vb.power.islands_on)
OFF=$(sysctl -n hw.vb.power.islands_off)
FAIL=$(sysctl -n hw.vb.power.islands_failed)
IDLE_MW=$(sysctl -n hw.vb.power.idle_mw)
TRANS0=$(sysctl -n hw.vb.power.transitions)
echo "ISLANDS_IDLE peer=$PEER total=$TOT on=$ON off=$OFF failed=$FAIL idle_mw=$IDLE_MW trans=$TRANS0"
echo "ISLANDS_DETAIL $(sysctl -n hw.vb.power.islands)"

if [ "$OFF" -lt 4 ]; then
    echo "FAIL: expected at least 4 idle islands OFF, got $OFF"
    exit 1
fi
if [ "$FAIL" -ne 0 ]; then
    echo "FAIL: unexpected failed islands at idle: $FAIL"
    exit 1
fi

# 2. Demand wake on GPU (id=4) and NPU (id=5), verify clean resume + break-even power-off!
sysctl -n debug.vb.power.pulse_island=4 >/dev/null
sysctl -n debug.vb.power.pulse_island=5 >/dev/null
TRANS1=$(sysctl -n hw.vb.power.transitions)
sleep 1
OFF2=$(sysctl -n hw.vb.power.islands_off)
TRANS2=$(sysctl -n hw.vb.power.transitions)
echo "ISLANDS_DEMAND trans0=$TRANS0 trans1=$TRANS1 trans2=$TRANS2 off_after=$OFF2"
if [ "$TRANS2" -le "$TRANS0" ]; then
    echo "FAIL: power transitions did not advance on demand wake"
    exit 1
fi
if [ "$OFF2" -lt 4 ]; then
    echo "FAIL: islands did not return to OFF after break-even"
    exit 1
fi

# 3. Failure injection & rollback test on VPU island (id=6, fail at step 2 -> 6*256+2=1538)!
sysctl -n debug.vb.power.inject_fail=1538 >/dev/null
if sysctl -n debug.vb.power.pulse_island=6 >/dev/null 2>&1; then
    echo "FAIL: injected step failure should have failed hold"
    exit 1
fi
FAIL_NOW=$(sysctl -n hw.vb.power.islands_failed)
echo "ISLANDS_ROLLBACK failed=$FAIL_NOW"
if [ "$FAIL_NOW" -ne 1 ]; then
    echo "FAIL: expected islands_failed==1 after rollback, got $FAIL_NOW"
    exit 1
fi
# Reset failed island (-7 => island 6) and confirm clean wake!
sysctl -n debug.vb.power.inject_fail=-7 >/dev/null
sysctl -n debug.vb.power.pulse_island=6 >/dev/null
FAIL_REC=$(sysctl -n hw.vb.power.islands_failed)
echo "ISLANDS_RECOVERED failed=$FAIL_REC"
if [ "$FAIL_REC" -ne 0 ]; then
    echo "FAIL: island 6 did not recover after reset"
    exit 1
fi

# 4. Synthetic multi-engine heat load + tight thermal budget (8000 mW across 5 engines)
sysctl -n debug.vb.power.synth_load=100 >/dev/null
sysctl -n debug.vb.power.budget_cap_mw=8000 >/dev/null
sysctl -n debug.vb.power.synth_temp_mc=80000 >/dev/null
BUD=$(sysctl -n hw.vb.power.budget_mw)
ALLOC=$(sysctl -n hw.vb.power.allocated_mw)
FAN=$(sysctl -n hw.vb.power.fan_pct)
POLL=$(sysctl -n hw.vb.power.poll_ms)
TSTATE=$(sysctl -n hw.vb.power.thermal_state)
THROT=$(sysctl -n kern.sched.thermal_throttled)
echo "THERMAL_LOAD state=$TSTATE budget_mw=$BUD alloc_mw=$ALLOC fan=$FAN poll_ms=$POLL sched_throttled=$THROT"
echo "DOMAINS $(sysctl -n hw.vb.power.domains)"
if [ "$ALLOC" -gt "$BUD" ]; then
    echo "FAIL: allocated_mw ($ALLOC) exceeded budget_mw ($BUD)"
    exit 1
fi
if [ "$FAN" -lt 50 ]; then
    echo "FAIL: fan did not ramp at 80C ($FAN)"
    exit 1
fi
if [ "$POLL" -ne 25 ]; then
    echo "FAIL: adaptive poll did not tighten to 25ms ($POLL)"
    exit 1
fi
if [ "$THROT" -lt 1 ]; then
    echo "FAIL: scheduler thermal ceiling did not reflect CPU throttle ($THROT)"
    exit 1
fi

# 5. Critical emergency trip verification (97C -> emergency_trip=1, CRITICAL, fan=100%)
sysctl -n debug.vb.power.synth_temp_mc=97000 >/dev/null
EMERG=$(sysctl -n hw.vb.power.emergency_trip)
ESTATE=$(sysctl -n hw.vb.power.thermal_state)
EFAN=$(sysctl -n hw.vb.power.fan_pct)
echo "THERMAL_EMERGENCY trip=$EMERG state=$ESTATE fan=$EFAN"
if [ "$EMERG" -ne 1 ] || [ "$ESTATE" != "CRITICAL" ] || [ "$EFAN" -ne 100 ]; then
    echo "FAIL: critical emergency trip failed (trip=$EMERG state=$ESTATE fan=$EFAN)"
    exit 1
fi

# Restore normal thermal conditions
sysctl -n debug.vb.power.budget_cap_mw=0 >/dev/null
sysctl -n debug.vb.power.synth_load=20 >/dev/null
sysctl -n debug.vb.power.reset_emergency=1 >/dev/null

# 6. ACPI, CPUfreq, C-states, and stock FreeBSD powerd(8) verification!
test -c /dev/acpi
AC=$(sysctl -n hw.acpi.acline)
LVLS=$(sysctl -n dev.cpu.0.freq_levels)
CXSUP=$(sysctl -n dev.cpu.0.cx_supported)
CXUSE=$(sysctl -n dev.cpu.0.cx_usage)
TEMP=$(sysctl -n dev.cpu.0.temperature)
echo "ACPI_CPU acline=$AC freq=$(sysctl -n dev.cpu.0.freq) levels='$LVLS' cx='$CXSUP' usage='$CXUSE' temp='$TEMP'"

# Exercise direct frequency scaling + C-state policy
sysctl -n dev.cpu.0.freq=1200 >/dev/null
FSET=$(sysctl -n dev.cpu.0.freq)
sysctl -n hw.acpi.cpu.cx_lowest=C2 >/dev/null
CXLOW=$(sysctl -n hw.acpi.cpu.cx_lowest)
sysctl -n hw.acpi.cpu.cx_lowest=Cmax >/dev/null
echo "CPU_SCALING set_1200=$FSET cx_c2=$CXLOW cx_restored=$(sysctl -n hw.acpi.cpu.cx_lowest)"
if [ "$FSET" -ne 1200 ]; then
    echo "FAIL: dev.cpu.0.freq write did not take effect ($FSET)"
    exit 1
fi

# Run stock FreeBSD powerd(8) briefly in foreground to verify live integration!
if [ -x /usr/sbin/powerd ]; then
    /usr/sbin/powerd -v -p 100 >/tmp/powerd.log 2>&1 &
    PPID_D=$!
    sleep 1
    kill "$PPID_D" 2>/dev/null || true
    wait "$PPID_D" 2>/dev/null || true
    echo "POWERD_LIVE freq_after=$(sysctl -n dev.cpu.0.freq) lines=$(wc -l < /tmp/powerd.log)"
    head -n 6 /tmp/powerd.log || true
else
    echo "POWERD_LIVE skipped (no /usr/sbin/powerd)"
fi

echo "=== M7_POWER_OK ==="
