# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Offline M5 Network Verification Harness (`./vb nettest`).

Implements:
  1. StandaloneMirrorSwitch: 100% offline L2 Ethernet switch over QEMU
     `-netdev stream` Unix socket providing:
       - ARP (10.0.2.2)
       - DHCPv4 (10.0.2.15/24, gw 10.0.2.2, dns 10.0.2.2)
       - NDP (RS -> RA SLAAC fd00:5642::/64 + NS -> NA for fe80::2 & fd00:5642::2)
       - ICMPv4 & ICMPv6 Echo Reply
       - UDPv4 & UDPv6 Echo (port 7777)
       - HTTP/1.0 TCPv4 package mirror (port 80: /test.txt, /Latest/pkg.pkg,
         /All/vbhello-1.0.pkg) + TCP unbind sink (port 9000)
  2. ImpairedDualVmBridge: Bridges VestraBSD QEMU <-> stock FreeBSD 16 GENERIC
     QEMU with deterministic 5% packet loss + 5% packet reordering (45 ms delay)
     for bidirectional TCP verification (CUBIC and NewReno).
  3. End-to-end M5 exit-test orchestration across amd64, arm64, and riscv64:
       - Stock dhclient, SLAAC, ping, ping6, netstat -rn, arp, ndp, fetch,
         pkg bootstrap & pkg install, tcpdump, M5 C suite, unmodified FreeBSD
         /usr/tests (socket_afinet, udp6), diffed 1:1 against stock FreeBSD!
       - Forced vtnet0 unbind under active TCP connection (`ledger_rem=0`)!
       - Dual-VM VestraBSD <-> stock FreeBSD TCP under 5% loss + 5% reorder!
"""

from __future__ import annotations

import difflib
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from env import WorkspaceEnv
from qemu_harness import (
    FREEBSD_CLANG_TARGET,
    _build_stock_multiuser_disk,
    build_kernel_isa,
    prepare_edk2_flash,
    resolve_freebsd_paths,
)

GW_MAC = bytes([0x52, 0x54, 0x00, 0xAA, 0xBB, 0x02])
GW_IP4 = bytes([10, 0, 2, 2])
CLIENT_IP4 = bytes([10, 0, 2, 15])
GW_LL6 = bytes([0xFE, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2])
GW_GLB6 = bytes([0xFD, 0x00, 0x56, 0x42, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2])
SLAAC_PREFIX6 = bytes([0xFD, 0x00, 0x56, 0x42, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])


# ---------------- Packet / Checksum Helpers ----------------


def _inet_cksum(data: bytes) -> int:
    s = 0
    n = len(data)
    for i in range(0, n - 1, 2):
        s += (data[i] << 8) | data[i + 1]
    if n & 1:
        s += data[-1] << 8
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def _pseudo4_cksum(src: bytes, dst: bytes, proto: int, l4: bytes) -> int:
    pseudo = src + dst + struct.pack("!BBH", 0, proto, len(l4))
    return _inet_cksum(pseudo + l4)


def _pseudo6_cksum(src: bytes, dst: bytes, nh: int, l4: bytes) -> int:
    pseudo = src + dst + struct.pack("!IHBB", len(l4), 0, 0, nh)
    return _inet_cksum(pseudo + l4)


def _build_eth(dst: bytes, src: bytes, etype: int, payload: bytes) -> bytes:
    frame = dst + src + struct.pack("!H", etype) + payload
    if len(frame) < 60:
        frame += b"\x00" * (60 - len(frame))
    return frame


def _build_ipv4(src: bytes, dst: bytes, proto: int, payload: bytes, ip_id: int = 1) -> bytes:
    hdr = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        20 + len(payload),
        ip_id & 0xFFFF,
        0x4000,
        64,
        proto,
        0,
        src,
        dst,
    )
    cs = _inet_cksum(hdr)
    hdr = hdr[:10] + struct.pack("!H", cs) + hdr[12:]
    return hdr + payload


def _build_ipv6(src: bytes, dst: bytes, nh: int, payload: bytes, hlim: int = 64) -> bytes:
    hdr = struct.pack("!IHBB", 0x60000000, len(payload), nh, hlim) + src + dst
    return hdr + payload


def _build_udp4(src_ip: bytes, dst_ip: bytes, sp: int, dp: int, payload: bytes) -> bytes:
    u = struct.pack("!HHHH", sp, dp, 8 + len(payload), 0) + payload
    cs = _pseudo4_cksum(src_ip, dst_ip, 17, u)
    if cs == 0:
        cs = 0xFFFF
    return u[:6] + struct.pack("!H", cs) + u[8:]


def _build_udp6(src6: bytes, dst6: bytes, sp: int, dp: int, payload: bytes) -> bytes:
    u = struct.pack("!HHHH", sp, dp, 8 + len(payload), 0) + payload
    cs = _pseudo6_cksum(src6, dst6, 17, u)
    if cs == 0:
        cs = 0xFFFF
    return u[:6] + struct.pack("!H", cs) + u[8:]


def _build_tcp4(
    src_ip: bytes, dst_ip: bytes, sp: int, dp: int, seq: int, ack: int, flags: int, win: int, payload: bytes = b"", mss: int = 0
) -> bytes:
    opts = struct.pack("!BBH", 2, 4, mss) if mss else b""
    doff = (20 + len(opts)) // 4
    t = struct.pack("!HHIIBBHHH", sp, dp, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF, (doff << 4), flags, win, 0, 0) + opts + payload
    cs = _pseudo4_cksum(src_ip, dst_ip, 6, t)
    return t[:16] + struct.pack("!H", cs) + t[18:]


def _send_stream_frame(conn: socket.socket, frame: bytes) -> None:
    try:
        conn.sendall(struct.pack("!I", len(frame)) + frame)
    except OSError:
        pass


# ---------------- Mode 1: Standalone Offline Mirror Switch ----------------


class _MirrorTcpConn:
    def __init__(self, cli_mac: bytes, cli_ip: bytes, cli_port: int, srv_port: int, cli_isn: int):
        self.cli_mac = cli_mac
        self.cli_ip = cli_ip
        self.cli_port = cli_port
        self.srv_port = srv_port
        self.rcv_nxt = (cli_isn + 1) & 0xFFFFFFFF
        self.snd_una = 0x40000000
        self.snd_nxt = 0x40000001
        self.req_buf = bytearray()
        self.resp: Optional[bytes] = None
        self.resp_base_seq = 0
        self.fin_seq: Optional[int] = None
        self.established = False
        self.closed = False
        self.last_tx = time.monotonic()


class StandaloneMirrorSwitch:
    """Offline L2 switch serving DHCPv4, ARP, NDP/SLAAC, ICMP, UDP echo, and HTTP/TCP mirror."""

    def __init__(self, sock_path: Path, mirror_files: Dict[str, bytes]):
        self.sock_path = sock_path
        self.mirror_files = mirror_files
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._srv: Optional[socket.socket] = None
        self._ip_id = 1
        self._tcp: Dict[Tuple[bytes, int, int], _MirrorTcpConn] = {}

    def start(self) -> None:
        if self.sock_path.exists():
            self.sock_path.unlink()
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.sock_path))
        self._srv.listen(4)
        self._srv.setblocking(False)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass

    def _next_id(self) -> int:
        self._ip_id = (self._ip_id + 1) & 0xFFFF
        return self._ip_id

    def _send_ip4(self, conn: socket.socket, dst_mac: bytes, dst_ip: bytes, proto: int, payload: bytes) -> None:
        ip = _build_ipv4(GW_IP4, dst_ip, proto, payload, self._next_id())
        _send_stream_frame(conn, _build_eth(dst_mac, GW_MAC, 0x0800, ip))

    def _send_ip6(self, conn: socket.socket, dst_mac: bytes, src6: bytes, dst6: bytes, nh: int, payload: bytes, hlim: int = 64) -> None:
        ip6 = _build_ipv6(src6, dst6, nh, payload, hlim=hlim)
        _send_stream_frame(conn, _build_eth(dst_mac, GW_MAC, 0x86DD, ip6))

    def _send_ra(self, conn: socket.socket, dst_mac: bytes, dst6: bytes) -> None:
        # Router Advertisement: type=134, code=0, cur_hop=64, flags=0, lifetime=1800, reachable=0, retrans=0
        body = struct.pack("!BBHII", 64, 0, 1800, 0, 0)
        # Option 1: Source LLADDR
        opt_ll = struct.pack("!BB", 1, 1) + GW_MAC
        # Option 3: Prefix Information (fd00:5642::/64, L=1 A=1 = 0xc0)
        opt_pfx = struct.pack("!BBBBIII", 3, 4, 64, 0xC0, 3600, 3600, 0) + SLAAC_PREFIX6
        icmp = struct.pack("!BBH", 134, 0, 0) + body + opt_ll + opt_pfx
        cs = _pseudo6_cksum(GW_LL6, dst6, 58, icmp)
        icmp = icmp[:2] + struct.pack("!H", cs) + icmp[4:]
        self._send_ip6(conn, dst_mac, GW_LL6, dst6, 58, icmp, hlim=255)

    def _handle_dhcp(self, conn: socket.socket, src_mac: bytes, udp_pay: bytes) -> None:
        if len(udp_pay) < 240 or udp_pay[0] != 1:
            return
        xid = udp_pay[4:8]
        chaddr = udp_pay[28:44]
        if udp_pay[236:240] != b"\x63\x82\x53\x63":
            return
        msg_type = 0
        pos = 240
        while pos < len(udp_pay):
            opt = udp_pay[pos]
            if opt == 255:
                break
            if opt == 0:
                pos += 1
                continue
            if pos + 2 > len(udp_pay):
                break
            olen = udp_pay[pos + 1]
            if opt == 53 and olen >= 1 and pos + 2 < len(udp_pay):
                msg_type = udp_pay[pos + 2]
            pos += 2 + olen
        if msg_type == 1:
            reply_type = 2  # DHCPOFFER
        elif msg_type == 3:
            reply_type = 5  # DHCPACK
        else:
            return

        pkt = bytearray(240)
        pkt[0] = 2  # BOOTREPLY
        pkt[1] = 1  # Ethernet
        pkt[2] = 6  # hlen
        pkt[4:8] = xid
        pkt[16:20] = CLIENT_IP4  # yiaddr
        pkt[20:24] = GW_IP4      # siaddr
        pkt[28:44] = chaddr
        pkt[236:240] = b"\x63\x82\x53\x63"
        opts = bytearray()
        opts += bytes([53, 1, reply_type])
        opts += bytes([54, 4]) + GW_IP4
        opts += bytes([51, 4]) + struct.pack("!I", 3600)
        opts += bytes([1, 4, 255, 255, 255, 0])
        opts += bytes([3, 4]) + GW_IP4
        opts += bytes([6, 4]) + GW_IP4
        opts += bytes([28, 4, 10, 0, 2, 255])
        opts += bytes([255])
        while len(pkt) + len(opts) < 300:
            opts += b"\x00"
        dhcp_bytes = bytes(pkt + opts)
        # Send broadcast DHCP reply (works for both stock FreeBSD dhclient and VestraBSD)
        udp = _build_udp4(GW_IP4, bytes([255, 255, 255, 255]), 67, 68, dhcp_bytes)
        self._send_ip4(conn, bytes([0xFF] * 6), bytes([255, 255, 255, 255]), 17, udp)

    def _pump_tcp_tx(self, conn: socket.socket, tc: _MirrorTcpConn) -> None:
        if tc.resp is None or tc.closed:
            return
        mss = 1440
        max_inflight = 16 * mss
        sent_end = (tc.snd_nxt - tc.resp_base_seq) & 0xFFFFFFFF
        acked_off = (tc.snd_una - tc.resp_base_seq) & 0xFFFFFFFF
        while sent_end < len(tc.resp) and (sent_end - acked_off) < max_inflight:
            chunk = tc.resp[sent_end : sent_end + mss]
            is_last = (sent_end + len(chunk)) >= len(tc.resp)
            flags = 0x18 if is_last else 0x10  # PSH|ACK or ACK
            if is_last:
                flags |= 0x01  # FIN
                tc.fin_seq = (tc.snd_nxt + len(chunk)) & 0xFFFFFFFF
            seg = _build_tcp4(GW_IP4, tc.cli_ip, tc.srv_port, tc.cli_port, tc.snd_nxt, tc.rcv_nxt, flags, 65535, chunk)
            self._send_ip4(conn, tc.cli_mac, tc.cli_ip, 6, seg)
            tc.snd_nxt = (tc.snd_nxt + len(chunk) + (1 if is_last else 0)) & 0xFFFFFFFF
            sent_end += len(chunk)
            tc.last_tx = time.monotonic()

    def _retransmit_tcp(self, conn: socket.socket, now: float) -> None:
        for tc in list(self._tcp.values()):
            if tc.closed or tc.resp is None:
                continue
            if tc.snd_una != tc.snd_nxt and (now - tc.last_tx) > 0.25:
                off = (tc.snd_una - tc.resp_base_seq) & 0xFFFFFFFF
                if off < len(tc.resp):
                    chunk = tc.resp[off : off + 1440]
                    is_last = (off + len(chunk)) >= len(tc.resp)
                    flags = 0x18 | (0x01 if is_last else 0)
                    seg = _build_tcp4(GW_IP4, tc.cli_ip, tc.srv_port, tc.cli_port, tc.snd_una, tc.rcv_nxt, flags, 65535, chunk)
                    self._send_ip4(conn, tc.cli_mac, tc.cli_ip, 6, seg)
                    tc.last_tx = now
                elif tc.fin_seq is not None and tc.snd_una == tc.fin_seq:
                    seg = _build_tcp4(GW_IP4, tc.cli_ip, tc.srv_port, tc.cli_port, tc.fin_seq, tc.rcv_nxt, 0x11, 65535)
                    self._send_ip4(conn, tc.cli_mac, tc.cli_ip, 6, seg)
                    tc.last_tx = now

    def _handle_tcp4(self, conn: socket.socket, src_mac: bytes, src_ip: bytes, tcp_raw: bytes) -> None:
        if len(tcp_raw) < 20:
            return
        sp, dp, seq, ack, doff_b, flags, _win, _cs, _urp = struct.unpack("!HHIIBBHHH", tcp_raw[:20])
        hlen = (doff_b >> 4) * 4
        if hlen < 20 or hlen > len(tcp_raw):
            return
        pay = tcp_raw[hlen:]
        key = (src_ip, sp, dp)

        if dp not in (80, 9000):
            if not (flags & 0x04):
                rst = _build_tcp4(GW_IP4, src_ip, dp, sp, ack if (flags & 0x10) else 0, (seq + len(pay) + (1 if (flags & 0x02) else 0)) & 0xFFFFFFFF, 0x14, 0)
                self._send_ip4(conn, src_mac, src_ip, 6, rst)
            return

        if flags & 0x04:  # RST
            self._tcp.pop(key, None)
            return

        if (flags & 0x02) and not (flags & 0x10):  # SYN
            tc = _MirrorTcpConn(src_mac, src_ip, sp, dp, seq)
            self._tcp[key] = tc
            synack = _build_tcp4(GW_IP4, src_ip, dp, sp, tc.snd_una, tc.rcv_nxt, 0x12, 65535, mss=1460)
            self._send_ip4(conn, src_mac, src_ip, 6, synack)
            return

        tc = self._tcp.get(key)
        if tc is None:
            return

        if flags & 0x10:
            diff = (ack - tc.snd_una) & 0xFFFFFFFF
            if 0 < diff < 0x80000000:
                tc.snd_una = ack
                if not tc.established:
                    tc.established = True
                    tc.resp_base_seq = tc.snd_nxt

        if pay and seq == tc.rcv_nxt:
            tc.rcv_nxt = (tc.rcv_nxt + len(pay)) & 0xFFFFFFFF
            tc.req_buf.extend(pay)
            if dp == 80 and tc.resp is None and b"\r\n\r\n" in tc.req_buf:
                first_line = tc.req_buf.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                parts = first_line.split()
                path = parts[1] if len(parts) >= 2 else "/"
                body = self.mirror_files.get(path)
                if body is not None:
                    hdr = (
                        f"HTTP/1.0 200 OK\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        f"Content-Type: application/octet-stream\r\n"
                        f"Connection: close\r\n\r\n"
                    ).encode("ascii")
                    tc.resp = hdr + body
                else:
                    tc.resp = b"HTTP/1.0 404 Not Found\r\nContent-Length: 9\r\nConnection: close\r\n\r\nNot Found"
                tc.resp_base_seq = tc.snd_nxt
                self._pump_tcp_tx(conn, tc)
                return
            # Pure ACK for received bytes
            seg = _build_tcp4(GW_IP4, src_ip, dp, sp, tc.snd_nxt, tc.rcv_nxt, 0x10, 65535)
            self._send_ip4(conn, src_mac, src_ip, 6, seg)

        if tc.resp is not None:
            self._pump_tcp_tx(conn, tc)

        if flags & 0x01:  # FIN from client
            if ((seq + len(pay)) & 0xFFFFFFFF) == tc.rcv_nxt:
                tc.rcv_nxt = (tc.rcv_nxt + 1) & 0xFFFFFFFF
            seg = _build_tcp4(GW_IP4, src_ip, dp, sp, tc.snd_nxt, tc.rcv_nxt, 0x10, 65535)
            self._send_ip4(conn, src_mac, src_ip, 6, seg)
            if tc.fin_seq is not None and tc.snd_una == ((tc.fin_seq + 1) & 0xFFFFFFFF):
                tc.closed = True
                self._tcp.pop(key, None)

    def _handle_frame(self, conn: socket.socket, frame: bytes) -> None:
        if len(frame) < 14:
            return
        src_mac = frame[6:12]
        etype = struct.unpack("!H", frame[12:14])[0]
        pay = frame[14:]

        if etype == 0x0806 and len(pay) >= 28:
            # ARP Request for 10.0.2.2
            oper = struct.unpack("!H", pay[6:8])[0]
            sha, spa, tpa = pay[8:14], pay[14:18], pay[24:28]
            if oper == 1 and tpa == GW_IP4:
                rep = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 2) + GW_MAC + GW_IP4 + sha + spa
                _send_stream_frame(conn, _build_eth(sha, GW_MAC, 0x0806, rep))
            return

        if etype == 0x0800 and len(pay) >= 20:
            ihl = (pay[0] & 0x0F) * 4
            tot = struct.unpack("!H", pay[2:4])[0]
            if ihl < 20 or tot < ihl or tot > len(pay):
                return
            proto = pay[9]
            src_ip = pay[12:16]
            dst_ip = pay[16:20]
            l4 = pay[ihl:tot]
            if proto == 17 and len(l4) >= 8:
                sp, dp, ulen, _ = struct.unpack("!HHHH", l4[:8])
                upay = l4[8:ulen]
                if dp == 67:
                    self._handle_dhcp(conn, src_mac, upay)
                elif dp == 7777 and dst_ip == GW_IP4:
                    u = _build_udp4(GW_IP4, src_ip, 7777, sp, upay)
                    self._send_ip4(conn, src_mac, src_ip, 17, u)
            elif proto == 1 and dst_ip == GW_IP4 and len(l4) >= 8:
                if l4[0] == 8:  # ICMPv4 Echo Request
                    rep = struct.pack("!BBH", 0, 0, 0) + l4[4:]
                    cs = _inet_cksum(rep)
                    rep = rep[:2] + struct.pack("!H", cs) + rep[4:]
                    self._send_ip4(conn, src_mac, src_ip, 1, rep)
            elif proto == 6 and dst_ip == GW_IP4:
                self._handle_tcp4(conn, src_mac, src_ip, l4)
            return

        if etype == 0x86DD and len(pay) >= 40:
            plen, nh, _hlim = struct.unpack("!HBB", pay[4:8])
            src6 = pay[8:24]
            dst6 = pay[24:40]
            l4 = pay[40 : 40 + plen]
            if nh == 58 and len(l4) >= 8:
                itype = l4[0]
                if itype == 133:  # Router Solicitation -> send RA!
                    self._send_ra(conn, src_mac, src6 if src6 != b"\x00" * 16 else bytes([0xFF, 0x02] + [0] * 13 + [1]))
                elif itype == 135 and len(l4) >= 24:  # Neighbor Solicitation
                    target = l4[8:24]
                    if target in (GW_LL6, GW_GLB6):
                        opt = struct.pack("!BB", 2, 1) + GW_MAC
                        na = struct.pack("!BBHI", 136, 0, 0, 0xE0000000) + target + opt
                        cs = _pseudo6_cksum(target, src6, 58, na)
                        na = na[:2] + struct.pack("!H", cs) + na[4:]
                        self._send_ip6(conn, src_mac, target, src6, 58, na, hlim=255)
                elif itype == 128 and dst6 in (GW_LL6, GW_GLB6):  # ICMPv6 Echo Request
                    rep = struct.pack("!BBH", 129, 0, 0) + l4[4:]
                    cs = _pseudo6_cksum(dst6, src6, 58, rep)
                    rep = rep[:2] + struct.pack("!H", cs) + rep[4:]
                    self._send_ip6(conn, src_mac, dst6, src6, 58, rep)
            elif nh == 17 and dst6 in (GW_LL6, GW_GLB6) and len(l4) >= 8:
                sp, dp, ulen, _ = struct.unpack("!HHHH", l4[:8])
                if dp == 7777:
                    u = _build_udp6(dst6, src6, 7777, sp, l4[8:ulen])
                    self._send_ip6(conn, src_mac, dst6, src6, 17, u)

    def _run(self) -> None:
        assert self._srv is not None
        conn: Optional[socket.socket] = None
        rxbuf = bytearray()
        last_ra = 0.0
        while not self._stop.is_set():
            rlist = [self._srv] + ([conn] if conn is not None else [])
            r, _, _ = select.select(rlist, [], [], 0.05)
            if self._srv in r:
                try:
                    c, _ = self._srv.accept()
                    c.setblocking(False)
                    if conn is not None:
                        try:
                            conn.close()
                        except OSError:
                            pass
                    conn = c
                    rxbuf.clear()
                    self._tcp.clear()
                except OSError:
                    pass
            if conn is not None and conn in r:
                try:
                    data = conn.recv(16384)
                    if not data:
                        conn.close()
                        conn = None
                        continue
                    rxbuf.extend(data)
                    while len(rxbuf) >= 4:
                        flen = struct.unpack("!I", rxbuf[:4])[0]
                        if flen == 0 or flen > 4096:
                            rxbuf.clear()
                            break
                        if len(rxbuf) < 4 + flen:
                            break
                        frame = bytes(rxbuf[4 : 4 + flen])
                        del rxbuf[: 4 + flen]
                        self._handle_frame(conn, frame)
                except OSError:
                    pass
            now = time.monotonic()
            if conn is not None:
                self._retransmit_tcp(conn, now)
                if now - last_ra > 2.0:
                    last_ra = now
                    # Periodic unsolicited RA to all-nodes multicast (ff02::1)
                    self._send_ra(conn, bytes([0x33, 0x33, 0x00, 0x00, 0x00, 0x01]), bytes([0xFF, 0x02] + [0] * 13 + [1]))
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


# ---------------- Mode 2: Impaired Dual-VM L2 Bridge (5% loss + 5% reorder) ----------------


class ImpairedDualVmBridge:
    """Bridges two QEMU VMs over Unix sockets with deterministic 5% loss + 5% reordering."""

    def __init__(self, sock_a: Path, sock_b: Path):
        self.sock_a = sock_a
        self.sock_b = sock_b
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._srvs: List[socket.socket] = []
        self.dropped = 0
        self.reordered = 0
        self.forwarded = 0

    def start(self) -> None:
        for p in (self.sock_a, self.sock_b):
            if p.exists():
                p.unlink()
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(str(p))
            s.listen(2)
            s.setblocking(False)
            self._srvs.append(s)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        for s in self._srvs:
            try:
                s.close()
            except OSError:
                pass
        for p in (self.sock_a, self.sock_b):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass

    def _run(self) -> None:
        conns: List[Optional[socket.socket]] = [None, None]
        bufs: List[bytearray] = [bytearray(), bytearray()]
        delayed: List[Tuple[float, int, bytes]] = []
        rng = 0x5642_4D35_1234_5678

        def next_pct() -> int:
            nonlocal rng
            rng ^= (rng << 13) & 0xFFFFFFFFFFFFFFFF
            rng ^= (rng >> 7)
            rng ^= (rng << 17) & 0xFFFFFFFFFFFFFFFF
            return rng % 100

        while not self._stop.is_set():
            rlist = list(self._srvs) + [c for c in conns if c is not None]
            r, _, _ = select.select(rlist, [], [], 0.01)
            for idx in (0, 1):
                if self._srvs[idx] in r:
                    try:
                        c, _ = self._srvs[idx].accept()
                        c.setblocking(False)
                        if conns[idx] is not None:
                            conns[idx].close()
                        conns[idx] = c
                        bufs[idx].clear()
                    except OSError:
                        pass
                c = conns[idx]
                if c is not None and c in r:
                    try:
                        data = c.recv(16384)
                        if not data:
                            c.close()
                            conns[idx] = None
                            continue
                        bufs[idx].extend(data)
                        peer_idx = 1 - idx
                        while len(bufs[idx]) >= 4:
                            flen = struct.unpack("!I", bufs[idx][:4])[0]
                            if flen == 0 or flen > 4096:
                                bufs[idx].clear()
                                break
                            if len(bufs[idx]) < 4 + flen:
                                break
                            frame = bytes(bufs[idx][4 : 4 + flen])
                            del bufs[idx][: 4 + flen]
                            # Impair IPv4 TCP data packets (> 66 bytes) with 5% drop + 5% reorder!
                            is_tcp = len(frame) > 66 and frame[12:14] == b"\x08\x00" and frame[23] == 6
                            if is_tcp:
                                roll = next_pct()
                                if roll < 5:
                                    self.dropped += 1
                                    continue
                                if roll < 10:
                                    self.reordered += 1
                                    delayed.append((time.monotonic() + 0.045, peer_idx, frame))
                                    continue
                            peer = conns[peer_idx]
                            if peer is not None:
                                _send_stream_frame(peer, frame)
                                self.forwarded += 1
                    except OSError:
                        pass

            now = time.monotonic()
            if delayed:
                rem = []
                for ts, pidx, frame in delayed:
                    if now >= ts:
                        peer = conns[pidx]
                        if peer is not None:
                            _send_stream_frame(peer, frame)
                            self.forwarded += 1
                    else:
                        rem.append((ts, pidx, frame))
                delayed = rem

        for c in conns:
            if c is not None:
                try:
                    c.close()
                except OSError:
                    pass


# ---------------- QEMU Session Driver ----------------


def _make_tar_bytes(entries: List[Tuple[str, Path]]) -> bytes:
    tmp = entries[0][1].parent / (entries[0][1].name + ".tar")
    with tarfile.open(tmp, "w", format=tarfile.USTAR_FORMAT) as tf:
        for arcname, file_path in entries:
            tf.add(str(file_path), arcname=arcname)
    data = tmp.read_bytes()
    tmp.unlink(missing_ok=True)
    return data


def _qemu_net_argv(
    ws: WorkspaceEnv, isa: str, code_fd: Path, vars_fd: Path, disk_img: Path, net_sock: Path, mac: str
) -> List[str]:
    qtool = ws.qemu[isa]
    if isa == "amd64":
        mach_args = ["-machine", "q35", "-cpu", "max"]
        if not ws.host.is_macos and Path("/dev/kvm").exists():
            mach_args = ["-machine", "q35", "-accel", "kvm", "-accel", "tcg", "-cpu", "max"]
        elif ws.host.is_macos:
            mach_args = ["-machine", "q35", "-accel", "tcg", "-cpu", "max"]
    elif isa == "arm64":
        mach_args = ["-machine", "virt,gic-version=3", "-cpu", "neoverse-n1"]
    else:
        mach_args = ["-machine", "virt,acpi=off", "-cpu", "max", "-boot", "menu=on,splash-time=0"]

    return [
        str(qtool.path),
        *mach_args,
        "-smp", "4",
        "-m", "2G",
        "-display", "none",
        "-monitor", "none",
        "-no-reboot",
        "-drive", f"if=pflash,format=raw,readonly=on,file={code_fd}",
        "-drive", f"if=pflash,format=raw,file={vars_fd}",
        "-drive", f"if=none,id=disk,format=raw,file={disk_img}",
        "-device", "virtio-blk-pci,drive=disk,bootindex=0",
        "-device", "virtio-rng-pci",
        "-netdev", f"stream,id=net0,server=off,addr.type=unix,addr.path={net_sock}",
        "-device", f"virtio-net-pci,netdev=net0,mac={mac}",
        "-serial", "stdio",
    ]


class _QemuVm:
    def __init__(self, argv: List[str], qlog: Path):
        self._qerr = qlog.open("wb")
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._qerr, bufsize=0)
        self.buf = bytearray()

    def wait_for(self, needle: str, start_pos: int, timeout_s: float) -> bool:
        assert self.proc.stdout is not None
        deadline = time.monotonic() + timeout_s
        nbytes = needle.encode()
        fail_bytes = (b"PANIC:", b"panic:", b"VB_BOOT_FAIL")
        while time.monotonic() < deadline:
            win = self.buf[start_pos:]
            if nbytes in win:
                return True
            if any(f in win for f in fail_bytes):
                return False
            if self.proc.poll() is not None:
                break
            r, _, _ = select.select([self.proc.stdout], [], [], 0.05)
            if r:
                chunk = os.read(self.proc.stdout.fileno(), 4096)
                if not chunk:
                    break
                self.buf.extend(chunk)
        return nbytes in self.buf[start_pos:]

    def send(self, text: str) -> int:
        assert self.proc.stdin is not None
        mark = len(self.buf)
        raw = text.encode()
        # Pace serial TX in <= 4-byte chunks to avoid overrunning the 16-byte 16550 UART RX FIFO.
        for i in range(0, len(raw), 4):
            self.proc.stdin.write(raw[i : i + 4])
            self.proc.stdin.flush()
            time.sleep(0.015)
        return mark

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()
        try:
            self._qerr.close()
        except OSError:
            pass

    def text(self) -> str:
        return self.buf.decode("utf-8", errors="replace")


def _extract_m5_block(log_text: str) -> Optional[str]:
    b_marker = "===VB_M5_BEGIN==="
    e_marker = "===VB_M5_END==="
    b = log_text.find(b_marker)
    if b < 0:
        return None
    b += len(b_marker)
    while b < len(log_text) and log_text[b] in ("\r", "\n"):
        b += 1
    e = log_text.find(e_marker, b)
    if e < 0:
        return None
    cleaned: List[str] = []
    for line in log_text[b:e].splitlines(keepends=True):
        cl = line.replace("\r", "")
        if (
            cl.lstrip().startswith("ENOSYS:")
            or cl.lstrip().startswith("syscall: ENOSYS")
            or cl.lstrip().startswith("vtnet0:")
        ):
            continue
        cleaned.append(cl)
    return "".join(cleaned)


def _boot_to_shell(vm: _QemuVm, isa: str) -> bool:
    boot_to = 120.0 if isa == "amd64" else 300.0
    if not vm.wait_for("login:", 0, boot_to):
        return False
    time.sleep(0.2)
    mark = vm.send("root\n")
    return vm.wait_for("# ", mark, 60.0)


def nettest_one_isa(ws: WorkspaceEnv, isa: str) -> int:
    kernel_path = build_kernel_isa(ws, isa)
    if kernel_path is None:
        return 1
    fb = resolve_freebsd_paths(ws, isa)
    if fb is None:
        return 1
    if not ws.clang.found or not ws.freebsd_src:
        print("error: clang and freebsd-src are required for `./vb nettest`", file=sys.stderr)
        return 1
    if not ws.qemu[isa].found:
        print(f"error: {ws.qemu[isa].name} not found", file=sys.stderr)
        return 1

    work = (ws.root / "build" / isa / "qemu" / "nettest").resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    # 1. Cross-compile M5 guest suite, pkg-static, vbhello, and unmodified FreeBSD /usr/tests net binaries
    sysroot = fb.oracle_dir / "root"
    tgt = FREEBSD_CLANG_TARGET[isa]
    bin_suite = work / "m5_net_suite"
    bin_pkg = work / "pkg-static"
    bin_hello = work / "vbhello"
    bin_afinet = work / "socket_afinet"
    bin_udp6 = work / "udp6"
    atf_dir = ws.root / "tests" / "m5" / "atf_shim"

    print(f"==> nettest ({isa}): cross-compiling M5 suite, pkg mirror, & unmodified FreeBSD /usr/tests")
    cc_jobs = [
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2", "-Wall", "-Wextra", "-Werror",
         str(ws.root / "tests" / "m5" / "m5_net_suite.c"), "-lpthread", "-o", str(bin_suite)],
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2", "-Wall", "-Wextra", "-Werror",
         str(ws.root / "tests" / "m5" / "pkg_static.c"), "-o", str(bin_pkg)],
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2", "-Wall", "-Wextra", "-Werror",
         str(ws.root / "tests" / "m5" / "vbhello.c"), "-o", str(bin_hello)],
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2", f"-I{atf_dir}",
         str(ws.freebsd_src / "tests" / "sys" / "netinet" / "socket_afinet.c"), "-o", str(bin_afinet)],
        [str(ws.clang.path), f"--target={tgt}", f"--sysroot={sysroot}", "-fuse-ld=lld", "-O2", f"-I{atf_dir}",
         str(ws.freebsd_src / "tests" / "sys" / "netinet6" / "udp6.c"), "-o", str(bin_udp6)],
    ]
    for cmd in cc_jobs:
        if subprocess.run(cmd).returncode != 0:
            print(f"error: cross-compilation failed for {isa}: {' '.join(cmd)}", file=sys.stderr)
            return 1

    # 2. Build offline HTTP mirror payloads in memory
    mirror_files: Dict[str, bytes] = {
        "/test.txt": b"VESTRABSD_MIRROR_OK\n",
        "/Latest/pkg.pkg": _make_tar_bytes([
            ("usr/local/sbin/pkg-static", bin_pkg),
            ("usr/local/sbin/pkg", bin_pkg),
        ]),
        "/All/vbhello-1.0.pkg": _make_tar_bytes([
            ("usr/local/bin/vbhello", bin_hello),
        ]),
    }

    # 3. Build VestraBSD & Stock FreeBSD multi-user GPT disk images
    fstab_path = work / "fstab"
    rcconf_path = work / "rc.conf"
    fstab_path.write_text("/dev/gpt/root / ufs rw 1 1\n")
    rcconf_path.write_text(
        'hostname="vestrabsd"\n'
        'ifconfig_lo0="inet 127.0.0.1 netmask 255.0.0.0"\n'
        'syslogd_enable="NO"\n'
        'devd_enable="NO"\n'
        'cron_enable="NO"\n'
        'sendmail_enable="NONE"\n'
        'background_fsck="NO"\n'
        'fsck_y_enable="NO"\n'
        'entropy_boot_file="NO"\n'
        'entropy_file="NO"\n'
        'growfs_enable="NO"\n'
        'virecover_enable="NO"\n'
        'hostid_enable="NO"\n'
        'cleanvar_enable="NO"\n'
        'newsyslog_enable="NO"\n'
        'savecore_enable="NO"\n'
        'dumpdev="NO"\n'
        'mixer_enable="NO"\n'
        'update_motd="NO"\n'
    )

    common_mf = (
        f"./etc/fstab type=file uname=root gname=wheel mode=0644 contents={fstab_path}\n"
        f"./etc/rc.conf type=file uname=root gname=wheel mode=0644 contents={rcconf_path}\n"
        "./vb type=dir uname=root gname=wheel mode=0755\n"
        f"./vb/net_inspect.sh type=file uname=root gname=wheel mode=0755 contents={(ws.root / 'tests' / 'm5' / 'net_inspect.sh').resolve()}\n"
        f"./vb/m5_net_suite type=file uname=root gname=wheel mode=0755 contents={bin_suite}\n"
        f"./vb/socket_afinet type=file uname=root gname=wheel mode=0755 contents={bin_afinet}\n"
        f"./vb/udp6 type=file uname=root gname=wheel mode=0755 contents={bin_udp6}\n"
    )

    vb_dir = work / "vb_disk"
    vb_dir.mkdir(parents=True, exist_ok=True)
    vb_mf = f"./boot/kernel/kernel type=file uname=root gname=wheel mode=0555 contents={kernel_path.resolve()}\n" + common_mf
    vb_disk = _build_stock_multiuser_disk(ws, isa, fb, vb_dir, vb_mf, loader_extra='vestrabsd.mode="multiuser"\n')
    if vb_disk is None:
        return 1

    ora_dir = work / "ora_disk"
    ora_dir.mkdir(parents=True, exist_ok=True)
    ora_disk = _build_stock_multiuser_disk(ws, isa, fb, ora_dir, common_mf)
    if ora_disk is None:
        return 1

    # Stage 1: Standalone Mirror Conformance (VestraBSD + Forced vtnet0 Unbind vs Stock FreeBSD Oracle!)
    sw_sock = work / "mirror.sock"
    sw = StandaloneMirrorSwitch(sw_sock, mirror_files)
    sw.start()
    cmd_to = 120.0 if isa == "amd64" else 300.0
    vb_out: Optional[str] = None
    ora_out: Optional[str] = None
    try:
        # 1a. VestraBSD conformance + forced vtnet0 unbind
        print(f"==> [M5 Stage 1a/{isa}] VestraBSD dhclient/SLAAC/ping/fetch/pkg/tcpdump/tests + forced vtnet0 unbind")
        vb_disk_s1 = work / "vb_s1.img"
        shutil.copy2(vb_disk, vb_disk_s1)
        flash = prepare_edk2_flash(ws, isa, vb_dir)
        if flash is None:
            return 1
        argv = _qemu_net_argv(ws, isa, flash[0], flash[1], vb_disk_s1, sw_sock, "52:54:00:56:42:10")
        vm = _QemuVm(argv, work / "vb_s1_qemu.log")
        try:
            if not _boot_to_shell(vm, isa):
                print(f"FAIL [M5 Stage 1a/{isa}]: VestraBSD did not reach shell:\n{vm.text()[-6000:]}", file=sys.stderr)
                return 1
            mark = vm.send("/vb/net_inspect.sh\n")
            if not vm.wait_for("===VB_M5_END===", mark, cmd_to):
                print(f"FAIL [M5 Stage 1a/{isa}]: net_inspect.sh did not finish:\n{vm.text()[-6000:]}", file=sys.stderr)
                return 1
            vb_out = _extract_m5_block(vm.text())
            if vb_out is None:
                print(f"FAIL [M5 Stage 1a/{isa}]: missing M5 transcript", file=sys.stderr)
                return 1
            vm.wait_for("# ", mark, 15.0)
            time.sleep(0.15)
            umark = vm.send("/vb/m5_net_suite --unbind-check 10.0.2.2 9000\n")
            if not vm.wait_for("NET_UNBIND_OK ledger_rem=0", umark, 30.0):
                print(f"FAIL [M5 Stage 1a/{isa}]: forced vtnet0 unbind failed:\n{vm.text()[umark:]}", file=sys.stderr)
                return 1
            print(f"  [OK] Stage 1a ({isa}): VestraBSD mirror suite + forced vtnet0 unbind (ledger_rem=0) PASSED")
        finally:
            (work / "vb_s1_session.log").write_text(vm.text())
            vm.close()
            vb_disk_s1.unlink(missing_ok=True)

        # 1b. Stock FreeBSD 16.0-CURRENT oracle against the exact same offline mirror!
        print(f"==> [M5 Stage 1b/{isa}] Stock FreeBSD 16 oracle baseline against identical mirror")
        ora_disk_s1 = work / "ora_s1.img"
        shutil.copy2(ora_disk, ora_disk_s1)
        oflash = prepare_edk2_flash(ws, isa, ora_dir)
        if oflash is None:
            return 1
        oargv = _qemu_net_argv(ws, isa, oflash[0], oflash[1], ora_disk_s1, sw_sock, "52:54:00:56:42:20")
        ovm = _QemuVm(oargv, work / "ora_s1_qemu.log")
        try:
            if not _boot_to_shell(ovm, isa):
                print(f"FAIL [M5 Stage 1b/{isa}]: Stock FreeBSD oracle did not reach shell:\n{ovm.text()[-6000:]}", file=sys.stderr)
                return 1
            mark = ovm.send("/vb/net_inspect.sh\n")
            if not ovm.wait_for("===VB_M5_END===", mark, cmd_to):
                print(f"FAIL [M5 Stage 1b/{isa}]: oracle net_inspect.sh did not finish:\n{ovm.text()[-6000:]}", file=sys.stderr)
                return 1
            ora_out = _extract_m5_block(ovm.text())
        finally:
            (work / "ora_s1_session.log").write_text(ovm.text())
            ovm.close()
            ora_disk_s1.unlink(missing_ok=True)
    finally:
        sw.stop()

    if vb_out is None or ora_out is None:
        print(f"FAIL [M5 Stage 1/{isa}]: missing output block", file=sys.stderr)
        return 1
    if vb_out != ora_out:
        print(f"FAIL [M5 Stage 1/{isa}]: VestraBSD output differs from stock FreeBSD oracle!", file=sys.stderr)
        sys.stderr.writelines(
            difflib.unified_diff(
                ora_out.splitlines(keepends=True),
                vb_out.splitlines(keepends=True),
                fromfile=f"oracle-{isa}",
                tofile=f"vestrabsd-{isa}",
            )
        )
        return 1
    print(f"  [OK] Stage 1 ({isa}): VestraBSD 100% matches stock FreeBSD 16 oracle across all M5 tools & /usr/tests!")

    # Stage 2: Dual-VM Impaired Bridge (VestraBSD <-> Stock FreeBSD 16 under 5% loss + 5% reorder!)
    print(f"==> [M5 Stage 2/{isa}] Dual-VM VestraBSD <-> Stock FreeBSD TCP under 5% loss + 5% reorder (CUBIC + NewReno)")
    sock_a = work / "dual_vb.sock"
    sock_b = work / "dual_ora.sock"
    bridge = ImpairedDualVmBridge(sock_a, sock_b)
    bridge.start()

    vb_s2_dir = work / "dual_vb"
    ora_s2_dir = work / "dual_ora"
    vb_s2_dir.mkdir(parents=True, exist_ok=True)
    ora_s2_dir.mkdir(parents=True, exist_ok=True)
    vb_flash2 = prepare_edk2_flash(ws, isa, vb_s2_dir)
    ora_flash2 = prepare_edk2_flash(ws, isa, ora_s2_dir)
    if vb_flash2 is None or ora_flash2 is None:
        bridge.stop()
        return 1

    vm_vb = _QemuVm(_qemu_net_argv(ws, isa, vb_flash2[0], vb_flash2[1], vb_disk, sock_a, "52:54:00:56:42:31"), work / "dual_vb_qemu.log")
    vm_ora = _QemuVm(_qemu_net_argv(ws, isa, ora_flash2[0], ora_flash2[1], ora_disk, sock_b, "52:54:00:56:42:32"), work / "dual_ora_qemu.log")
    try:
        if not _boot_to_shell(vm_vb, isa) or not _boot_to_shell(vm_ora, isa):
            print(f"FAIL [M5 Stage 2/{isa}]: dual-VM boot failed", file=sys.stderr)
            return 1

        # Configure static L2 peering subnet 10.0.3.0/24 on both VMs
        m1 = vm_vb.send("ifconfig vtnet0 inet 10.0.3.10/24 up && echo DUAL_IF_OK\n")
        m2 = vm_ora.send("ifconfig vtnet0 inet 10.0.3.20/24 up && kldload cc_newreno 2>/dev/null || true; echo DUAL_IF_OK\n")
        if not vm_vb.wait_for("\nDUAL_IF_OK", m1, 30.0) or not vm_ora.wait_for("\nDUAL_IF_OK", m2, 30.0):
            print(f"FAIL [M5 Stage 2/{isa}]: dual-VM interface config failed", file=sys.stderr)
            return 1
        d1 = vm_vb.buf.find(b"\nDUAL_IF_OK", m1)
        d2 = vm_ora.buf.find(b"\nDUAL_IF_OK", m2)
        vm_vb.wait_for("# ", d1 if d1 >= 0 else m1, 15.0)
        vm_ora.wait_for("# ", d2 if d2 >= 0 else m2, 15.0)
        time.sleep(0.1)

        # Direction 1: Stock FreeBSD serves 128 KiB, VestraBSD sends using CUBIC over 5% loss + 5% reorder!
        ms = vm_ora.send("/vb/m5_net_suite --tcp-serve 9100 131072\n")
        if not vm_ora.wait_for("TCP_SERVE_READY", ms, 30.0):
            print(f"FAIL [M5 Stage 2/{isa}]: oracle tcp-serve not ready", file=sys.stderr)
            return 1
        mc = vm_vb.send("/vb/m5_net_suite --tcp-send 10.0.3.20 9100 131072 cubic\n")
        if not vm_vb.wait_for("TCP_SEND_OK", mc, cmd_to) or not vm_ora.wait_for("TCP_SERVE_OK", ms, 30.0):
            print(f"FAIL [M5 Stage 2/{isa}]: Dir1 (VestraBSD CUBIC -> Stock) failed\nVB:\n{vm_vb.text()[mc:]}\nORA:\n{vm_ora.text()[ms:]}", file=sys.stderr)
            return 1
        vb_p = vm_vb.buf.find(b"TCP_SEND_OK", mc)
        ora_p = vm_ora.buf.find(b"TCP_SERVE_OK", ms)
        vm_vb.wait_for("# ", vb_p if vb_p >= 0 else mc, 15.0)
        vm_ora.wait_for("# ", ora_p if ora_p >= 0 else ms, 15.0)
        time.sleep(0.1)
        print(f"  [OK] Stage 2 Dir1 ({isa}): VestraBSD CUBIC <-> Stock FreeBSD 128 KiB verified")

        # Direction 2: VestraBSD serves 128 KiB, Stock FreeBSD sends using NewReno over 5% loss + 5% reorder!
        ms2 = vm_vb.send("/vb/m5_net_suite --tcp-serve 9101 131072\n")
        if not vm_vb.wait_for("TCP_SERVE_READY", ms2, 30.0):
            print(f"FAIL [M5 Stage 2/{isa}]: VestraBSD tcp-serve not ready", file=sys.stderr)
            return 1
        mc2 = vm_ora.send("/vb/m5_net_suite --tcp-send 10.0.3.10 9101 131072 newreno\n")
        if not vm_ora.wait_for("TCP_SEND_OK", mc2, cmd_to) or not vm_vb.wait_for("TCP_SERVE_OK", ms2, 30.0):
            print(f"FAIL [M5 Stage 2/{isa}]: Dir2 (Stock NewReno -> VestraBSD) failed\nVB:\n{vm_vb.text()[ms2:]}\nORA:\n{vm_ora.text()[mc2:]}", file=sys.stderr)
            return 1

        if bridge.dropped == 0 or bridge.reordered == 0:
            print(f"FAIL [M5 Stage 2/{isa}]: bridge impairment counters too low (drop={bridge.dropped}, reorder={bridge.reordered})", file=sys.stderr)
            return 1
        print(
            f"  [OK] Stage 2 Dir2 ({isa}): Stock NewReno <-> VestraBSD 128 KiB verified "
            f"(bridge fwd={bridge.forwarded}, dropped={bridge.dropped}, reordered={bridge.reordered})"
        )
    finally:
        (work / "dual_vb_session.log").write_text(vm_vb.text())
        (work / "dual_ora_session.log").write_text(vm_ora.text())
        vm_vb.close()
        vm_ora.close()
        bridge.stop()

    print(f"==> nettest ({isa}) PASSED ALL STAGES")
    return 0
