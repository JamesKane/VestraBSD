# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
# Offline local contract measurement verification scenario (no network required).
PATH=/sbin:/bin:/usr/sbin:/usr/bin; export PATH
HOME=/root; export HOME
sleep 5
step() {
	echo "== $*"
	timeout -f -k 5 30 "$@" </dev/null
	echo "-- $?"
}

step date
step uname -a
step ps auxww
step vmstat
step df -h
step mount
step kldstat
step sockstat
step netstat -rn
step ifconfig
step gpart show
step devinfo
step pciconf -l
step jail -c name=j path=/ host.hostname=j command=/bin/hostname
step sh -c 'cd /tmp && tar -czf etc.tgz /etc && tar -tzf etc.tgz | wc -l'

pkill -TERM -x dtrace
while pgrep -x dtrace >/dev/null; do sleep 1; done
lines=$(wc -l < /mnt/trace)
tar -cf /dev/vtbd1 -C /mnt trace dtrace.log scenario.log
rc=$?
sysctl -q kern.consmute=1
{ echo; echo "===MB_BEGIN==="; echo "trace_lines=$lines"; echo "===MB_END $rc==="; } > /dev/console
