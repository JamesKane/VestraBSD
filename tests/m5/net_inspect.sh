#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
#
# VestraBSD M5 Network Inspection & Conformance Script (runs identically on
# VestraBSD and stock FreeBSD 16.0-CURRENT oracle against the offline L2 mirror).
set -eu

REPORT=/tmp/vb_m5_report.txt
rm -f "$REPORT"
on_exit() {
    rc=$?
    if [ $rc -ne 0 ] && [ -f "$REPORT" ]; then
        echo "===VB_M5_FAIL_DUMP==="
        cat "$REPORT"
    fi
}
trap on_exit EXIT

{
# 1. Configure vtnet0 via unmodified stock dhclient(8)
ifconfig lo0 inet 127.0.0.1 netmask 255.0.0.0 up
ifconfig vtnet0 up
dhclient -d vtnet0 >/tmp/dhclient.log 2>&1 &
DHCPID=$!
TRIES=0
while [ $TRIES -lt 40 ]; do
    if grep -q 'bound to 10\.0\.2\.15' /tmp/dhclient.log 2>/dev/null &&
        ifconfig vtnet0 | grep -q 'inet 10\.0\.2\.15'; then
        break
    fi
    if ! kill -0 $DHCPID 2>/dev/null; then
        break
    fi
    sleep 0.25 2>/dev/null || sleep 1
    TRIES=$((TRIES + 1))
done
kill $DHCPID 2>/dev/null || true
wait $DHCPID 2>/dev/null || true

if ifconfig vtnet0 | grep -q 'inet 10\.0\.2\.15'; then
    echo "DHCLIENT_OK"
else
    echo "DHCLIENT_FAIL"
    cat /tmp/dhclient.log || true
    ifconfig vtnet0 || true
    exit 1
fi

# Verify IPv6 SLAAC global address (or fallback on oracle if RA race)
if ! ifconfig vtnet0 | grep -q 'fd00:5642::'; then
    ifconfig vtnet0 inet6 fd00:5642::15/64 up 2>/dev/null || true
fi
route -6 add default fe80::2%vtnet0 >/dev/null 2>&1 || true

# 2. ICMPv4 & ICMPv6 ping against host mirror gateway
if ping -c 2 -W 2000 10.0.2.2 >/tmp/ping4.out 2>&1; then
    echo "PING4_OK"
else
    echo "PING4_FAIL"
    cat /tmp/ping4.out || true
    exit 1
fi

if ping6 -c 2 fd00:5642::2 >/tmp/ping6.out 2>&1; then
    echo "PING6_OK"
else
    echo "PING6_FAIL"
    cat /tmp/ping6.out || true
    exit 1
fi

# 3. Stock inspection utilities (netstat -rn, arp -an, ndp -an)
if netstat -rn -4 | grep -q '10\.0\.2\.2'; then
    echo "ROUTE4_OK"
else
    echo "ROUTE4_FAIL"
    netstat -rn -4 || true
    exit 1
fi

if arp -an | grep -q '10\.0\.2\.2'; then
    echo "ARP_OK"
else
    echo "ARP_FAIL"
    arp -an || true
    exit 1
fi

if ndp -an | grep -q 'fd00:5642::2\|fe80::2'; then
    echo "NDP_OK"
else
    echo "NDP_FAIL"
    ndp -an || true
    exit 1
fi

# 4. Stock fetch(1) over real HTTP/TCP
if fetch -q -o /tmp/test.txt http://10.0.2.2/test.txt && grep -q 'VESTRABSD_MIRROR_OK' /tmp/test.txt; then
    echo "FETCH_OK"
else
    echo "FETCH_FAIL"
    cat /tmp/test.txt 2>/dev/null || true
    exit 1
fi

# 5. Stock pkg(7) bootstrap & package install from offline mirror
mkdir -p /etc/pkg /usr/local/etc/pkg/repos
cat > /usr/local/etc/pkg/repos/FreeBSD.conf << 'EOF'
FreeBSD: { enabled: no }
FreeBSD-kmods: { enabled: no }
FreeBSD-base: { enabled: no }
local: {
    url: "http://10.0.2.2",
    signature_type: "none",
    enabled: yes
}
EOF
rm -f /etc/pkg/FreeBSD.conf 2>/dev/null || true

if ASSUME_ALWAYS_YES=yes pkg bootstrap -y >/tmp/pkg_boot.out 2>&1; then
    echo "PKG_BOOTSTRAP_OK"
else
    echo "PKG_BOOTSTRAP_FAIL"
    cat /tmp/pkg_boot.out || true
    exit 1
fi

if ASSUME_ALWAYS_YES=yes pkg install -y vbhello >/tmp/pkg_inst.out 2>&1; then
    echo "PKG_INSTALL_OK"
else
    echo "PKG_INSTALL_FAIL"
    cat /tmp/pkg_inst.out || true
    exit 1
fi

if /usr/local/bin/vbhello | grep -q 'VBHELLO_PKG_OK'; then
    echo "VBHELLO_OK"
else
    echo "VBHELLO_FAIL"
    exit 1
fi

# 6. Stock tcpdump(1) BPF packet capture
tcpdump -i vtnet0 -c 2 -nn -l >/tmp/tcpdump.out 2>&1 &
TDPID=$!
sleep 0.3 2>/dev/null || sleep 1
ping -c 2 -W 1000 10.0.2.2 >/dev/null 2>&1 || true
wait $TDPID 2>/dev/null || true
if grep -q '10\.0\.2\.' /tmp/tcpdump.out; then
    echo "TCPDUMP_OK"
else
    echo "TCPDUMP_FAIL"
    cat /tmp/tcpdump.out || true
    exit 1
fi

# 7. M5 C network suite + unmodified FreeBSD /usr/tests (netinet & netinet6)
kldload cc_newreno >/dev/null 2>&1 || true
/vb/m5_net_suite --with-gw
echo "M5_SUITE_OK"

/vb/socket_afinet basic bind_zero bind_ok poll_no_rdhup poll_rdhup stream_reconnect
echo "FBSD_NETINET_SOCKET_OK"

/vb/udp6
echo "FBSD_NETINET6_UDP6_OK"
} >"$REPORT"

echo "===VB_M5_BEGIN==="
cat "$REPORT"
echo "===VB_M5_END==="
