# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
# M0/M2 oracle baseline script exercising FreeBSD's static /rescue/sh.
uname -s
uname -m
for i in 1 2 3; do echo "line $i"; done | sed -n '2p'
echo $((6 * 7))
(exit 3); echo "status $?"
ls /rescue/sh /no-such-file
cat < /etc/shells | grep -c '^/'
id -u
sleep 0 & wait $!; echo "waited $?"
kill -0 1 && echo "init is here"
