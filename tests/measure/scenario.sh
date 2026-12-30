# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
# Full contract measurement scenario (requires network for pkg install).
PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin; export PATH
HOME=/root; export HOME
sleep 15
limit=120
step() {
	echo "== $*"
	timeout -f -k 5 "$limit" "$@" </dev/null
	echo "-- $?"
}

step date
step uname -a
step ps auxww
step top -b -d1
step vmstat
step df -h
step mount
step swapinfo
step dmesg
step kldstat
step sockstat
step netstat -rn
step netstat -an
step ifconfig
step gpart show
step geom disk list
step devinfo
step pciconf -l
step service -e
step pw useradd person -m -s /bin/sh
step su -l person -c 'id; ls -la; crontab -l'
step jail -c name=j path=/ host.hostname=j command=/bin/hostname
step sh -c 'cd /tmp && tar -czf etc.tgz /etc && tar -tzf etc.tgz | wc -l'
step ping -c 2 10.0.2.2
step host pkg.freebsd.org
step fetch -o /dev/null https://pkg.freebsd.org/FreeBSD:16:amd64/latest/meta.conf
ASSUME_ALWAYS_YES=yes IGNORE_OSVERSION=yes; export ASSUME_ALWAYS_YES IGNORE_OSVERSION
limit=600
step pkg install -r FreeBSD-ports tree
limit=120
step pkg info
step pkg delete tree

pkill -TERM -x dtrace
while pgrep -x dtrace >/dev/null; do sleep 1; done
tar -cf /dev/vtbd1 -C /mnt trace dtrace.log scenario.log
rc=$?
sysctl -q kern.consmute=1
{ echo; echo "===MB_BEGIN==="; echo "measure complete"; echo "===MB_END $rc==="; } > /dev/console
