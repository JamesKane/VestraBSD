# LLD: `packets` — Affine `unique struct Packet` and Zero-Unsafe `lib.netparse`

- **Milestone:** M5 (Network)
- **Triggers:** I (Shared interface), P (Structural port)
- **Layers:** L2 pure library (`packages/lib/netparse`), L5 service (`packages/services/net`)
- **Zero-unsafe guarantee:** `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` across both packages (0 entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Replaces FreeBSD's comment-disciplined `struct mbuf` chains and manual `m_pullup` pointer casts with two strictly zero-unsafe Vestra building blocks:
1. **`unique struct Packet` (`svc_net.packet`)**: an affine move-only packet handle (`unique` + `deinit`) backed by a bounded slab pool with inline, external counted, and unmapped physical-page storage descriptors, headroom/pull/prepend operations, hardware offload metadata (RX interface, RSS hash, checksum/VLAN/broadcast/multicast/loopback flags), and atomic allocation counters projected to `kern.ipc.mbstat` (`netstat -m`).
2. **`netparse` (`packages/lib/netparse`)**: pure zero-unsafe bounds-checked `Span[UInt8]` parsers and serializers for Ethernet II, 802.1Q VLAN, ARP, IPv4, ICMPv4, IPv6, ICMPv6/NDP (RS/RA/NS/NA + SLAAC options), UDP, TCP (with MSS, WScale, SACK-Permitted, SACK blocks, and Timestamps options), Internet checksums (IPv4/IPv6 pseudo-headers), and a verified classic BPF instruction validator and VM (`bpfValidate`, `bpfEval`).

## 2. Vestra Types & Ownership Model

```vestra
// packages/services/net/src/packet.vst
module svc_net.packet
forbid RawMemory, Mmio, Asm, Extern

public const PKT_BUF_CAP: Int = 2048
public const PKT_DEFAULT_HEADROOM: Int = 128

public enum PktStorage: UInt8 {
    case inlineBuf = 0    // 2048-byte slab slot (standard Ethernet MTU + headroom)
    case external  = 1    // refcounted external descriptor (zero-copy / clone)
    case unmapped  = 2    // physical page array + offset/len (DMA / future kTLS)
}

public const PKT_F_RX_CSUM_IP: UInt32  = 1 << 0
public const PKT_F_RX_CSUM_L4: UInt32  = 1 << 1
public const PKT_F_TX_CSUM_IP: UInt32  = 1 << 2
public const PKT_F_TX_CSUM_TCP: UInt32 = 1 << 3
public const PKT_F_TX_CSUM_UDP: UInt32 = 1 << 4
public const PKT_F_VLAN: UInt32        = 1 << 5
public const PKT_F_BCAST: UInt32       = 1 << 6
public const PKT_F_MCAST: UInt32       = 1 << 7
public const PKT_F_LOOPBACK: UInt32    = 1 << 8

public struct PktMeta {
    public var storage: PktStorage
    public var flags: UInt32
    public var rxIfIndex: UInt32
    public var rssHash: UInt32
    public var vlanTci: UInt16
    public var headOff: UInt16
    public var len: UInt32
    public var unmappedPages: [8]UInt64
    public var unmappedCount: UInt8
}

// Affine move-only packet handle: impossible to copy, impossible to double-free,
// impossible to use after `sink` handoff to a TX queue, socket, or ARP pending slot.
public unique struct Packet {
    public var slotId: UInt32    // 1..MAX_PKT_SLOTS, or 0 when moved/empty

    public func isValid() -> Bool { self.slotId != 0 }

    public sink func release() {
        if self.slotId != 0 {
            pktPoolFree(self.slotId)
            self.slotId = 0
        }
    }

    deinit {
        if self.slotId != 0 {
            pktPoolFree(self.slotId)
        }
    }
}
```

### Ownership & Queue Transfer

- `pktAlloc() throws(errno.Errno) -> Packet` and `pktClone(_ pkt: Packet) throws(errno.Errno) -> Packet` return a `unique struct Packet`.
- Any function taking ownership accepts `pkt: sink Packet`. Because `Packet` is `unique`, the Vestra compiler statically rejects any use of `pkt` after passing it to `sink` (transmit, enqueue, forward, or drop).
- When stored inside fixed-size ring queues (e.g., ARP/NDP pending queue), the queue extracts the slot ID via an internal `sink func intoSlot() -> UInt32` helper that zeroes `self.slotId` before `deinit` runs, and reconstitutes a `Packet` via `pktFromSlot(id)` on dequeue — guaranteeing exact single ownership with zero leaks even on teardown.
- `pktPrepend` reserves headroom (`headOff >= n`, default 128 B for virtio-net + Ethernet + VLAN + IPv6 + TCP headers); `pktPull` advances `headOff` and reduces `len` with explicit bounds checks.

## 3. `packages/lib/netparse` (Zero-Unsafe Pure Library)

Compiled for both kernel targets (`vestrabsd-{amd64,arm64,riscv64}`, `[build] nofp = true`) and host tests (`tests/host_m5`):
- **Byte-order primitives**: `be16Read`/`be16Write`, `be32Read`/`be32Write`, `be64Read`/`be64Write` operating strictly on `Span[UInt8]` / `MutSpan[UInt8]`.
- **Checksums**: `inetCksum(data, len)`, `inetCksumPseudo4(src, dst, proto, l4Data, l4Len)`, `inetCksumPseudo6(src, dst, nextHdr, l4Data, l4Len)` — odd-length safe, zero unsafe.
- **Typed headers & parsers** (each returning `(ParsedHdr, payloadOff, payloadLen)` via `throws(errno.Errno)`):
  - `EthHdr` (`parseEth`, `writeEth`), 802.1Q VLAN tag peeling
  - `ArpHdr` (`parseArp`, `writeArp`)
  - `Ipv4Hdr` (`parseIpv4`, `writeIpv4`)
  - `Icmp4Hdr` (`parseIcmp4`, `writeIcmp4`)
  - `Ipv6Hdr` (`parseIpv6`, `writeIpv6`)
  - `Icmp6Hdr` & NDP options (`parseIcmp6`, `writeIcmp6`, `parseNdpOpts`, `makeEui64LinkLocal`, `makeSlaacAddr`, `makeSolicitedNodeMcast`, `makeMcastMac6`)
  - `UdpHdr` (`parseUdp`, `writeUdp`)
  - `TcpHdr` + `TcpOpts` (`parseTcp`, `writeTcp`, MSS/WScale/SACK-Permitted/up to 4 SACK blocks/Timestamps)
- **Classic BPF VM**:
  - `BpfInsn` (`code: UInt16`, `jt: UInt8`, `jf: UInt8`, `k: UInt32`)
  - `bpfValidate(prog: Span[BpfInsn], count: Int) throws(errno.Errno)` — enforces forward-only jumps, bounded `pc < count`, valid opcodes, non-zero literal division, and scratch index bounds `0..15`.
  - `bpfEval(prog: Span[BpfInsn], count: Int, pkt: Span[UInt8], pktLen: Int, wireLen: Int) -> UInt32` — O(n) execution with zero heap allocation and zero panics (`@nopanic`-compatible arithmetic).

## 4. `netstat -m` Statistics Projection

`PktStats` tracks `allocs`, `frees`, `inUse`, `failures`, `peakInUse`, and `bytesInUse` via atomic/lock-protected counters inside `svc_net.packet`, projected by L6 (`contract_syscall.sysctl`) into `kern.ipc.mbstat`.

## 5. Lock Ordering

- `RANK_NET_PKT = 36` (below `RANK_ZONE = 40`, above `RANK_NET_NIC = 35`).
- `packages/lib/netparse` uses zero locks and zero dynamic allocations.

## 6. Verification Plan

- `tests/host_m5`: round-trip parse/serialize tests for all protocols, odd-length checksum vectors, classic BPF validator rejection of backward jumps / div-by-zero / invalid opcodes, BPF VM execution matching `dhclient` and `tcpdump` filter programs, plus 100,000-iteration randomized malformed-frame fuzzing with zero panics.
- Live QEMU `nettest`: `netstat -m`, `tcpdump`, `dhclient`, `ping`, `ping6`, `fetch`, `pkg install`.

## 7. Non-Goals (M5)

- Multi-segment scatter-gather `mbuf` chains for TSO/LRO > 2 KiB and kTLS encrypted page chains (deferred to Track C4 / M6).
