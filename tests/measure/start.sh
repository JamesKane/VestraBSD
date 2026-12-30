# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
# Run by init before /etc/rc. Starts DTrace contract recording and lets boot proceed.
PATH=/sbin:/bin:/usr/sbin:/usr/bin; export PATH
mount -t tmpfs tmpfs /mnt
daemon -f -o /mnt/dtrace.log dtrace -s /mb/contract.d -o /mnt/trace
n=0; until [ -s /mnt/trace ] || [ $n -ge 600 ]; do sleep 1; n=$((n + 1)); done
exit 0
