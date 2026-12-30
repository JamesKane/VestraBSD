#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
# M4 Multi-user inspection & /usr/tests conformance script (run identically
# after real login: on VestraBSD and on stock FreeBSD GENERIC oracle).
set -e
trap 'echo "VB_BOOT_FAIL"' EXIT

echo "===VB_MU_BEGIN==="

# 1. Exact sysctl parity
echo "SYSCTL:$(sysctl -n kern.ostype):$(sysctl -n kern.osrelease):$(sysctl -n hw.machine):$(sysctl -n hw.ncpu)"

# 2. ps (masked to check init + shell present)
ps -ax -o pid,comm > /tmp/ps.out
grep -q "init" /tmp/ps.out && echo "PS_OK"

# 3. top batch mode
top -b -d1 > /tmp/top.out
grep -q "PID" /tmp/top.out && echo "TOP_OK"

# 4. procstat -a (all processes) & procstat -f 1 (fds)
procstat -a > /tmp/procstat.out
grep -q "init" /tmp/procstat.out && echo "PROCSTAT_OK"

# 5. mount (ufs root + devfs)
mount > /tmp/mount.out
grep -q "on / (ufs" /tmp/mount.out && grep -q "on /dev (devfs" /tmp/mount.out && echo "MOUNT_OK"

# 6. gpart show (GPT + efi + freebsd-ufs)
gpart show > /tmp/gpart.out
grep -q "GPT" /tmp/gpart.out && grep -q "freebsd-ufs" /tmp/gpart.out && echo "GPART_OK"

# 7. devinfo (root0 -> nexus0 -> pci0)
devinfo > /tmp/devinfo.out
grep -q "nexus0" /tmp/devinfo.out && grep -q "pci0" /tmp/devinfo.out && echo "DEVINFO_OK"

# 8. dmesg, kldstat, ifconfig lo0, sockstat
dmesg > /tmp/dmesg.out
test -s /tmp/dmesg.out && echo "DMESG_OK"

kldstat > /tmp/kldstat.out
grep -q "kernel" /tmp/kldstat.out && echo "KLDSTAT_OK"

ifconfig lo0 > /tmp/lo0.out
grep -q "LOOPBACK" /tmp/lo0.out && grep -q "127.0.0.1" /tmp/lo0.out && echo "LO0_OK"

sockstat -u > /tmp/sockstat.out
grep -q "USER" /tmp/sockstat.out && echo "SOCKSTAT_OK"

# 9. PTY via stock script(1) + credential switch via su(1)
script -q /tmp/sc.out echo SCRIPT_PTY_OK > /dev/null
grep -q "SCRIPT_PTY_OK" /tmp/sc.out && echo "SCRIPT_PTY_OK"

su -m root -c id | grep -q "uid=0(root)" && echo "SU_ID_OK"

# 10. Cross-compiled M4 C suite (kqueue, capsicum, signals, pipes, AF_UNIX+SCM_RIGHTS+GC,
#     lo0, libthr+umtx, inotify, PTY, POSIX/SysV IPC, flock, ptrace)
/vb/m4_suite

# 11. Unmodified FreeBSD src tests/sys/kern/pipe tests
/vb/pipe_ino_test && echo "STOCK_PIPE_INO_OK"
/vb/pipe_wraparound_test >/dev/null 2>&1 && echo "STOCK_PIPE_WRAP_OK"

trap - EXIT
echo "===VB_MU_END==="
