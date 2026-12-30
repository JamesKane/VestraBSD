# 12 Networking

**Purpose.** Provide FreeBSD's socket semantics, IPv4/IPv6/TCP/UDP stack, packet filtering (`pf`), virtual interfaces, and network configuration interfaces with affine `unique struct Packet` ownership, zero-unsafe header parsing, and instance-based virtual stacks.

## What it replaces

FreeBSD's network stack is fast and mature; "read FreeBSD before replacing it" applies most strongly here. We port the protocol state machines and wire behaviour closely (keeping authors' notices) while modernizing four structural areas:

| FreeBSD | VestraBSD (Vestra) |
|---|---|
| `struct mbuf` chains with comment-only ownership conventions | `unique struct Packet` affine handles (`sink` move on transmit/forward/drop; use-after-transmit is a compile error) |
| Pointer-cast header overlays after manual `m_pullup` checks | `packages/lib/netparse` (`forbid unsafe`) using `Span.loadAs[T]` and `std.endian`, handling split/unaligned headers once |
| PCB flags + multi-lock reference counts | Explicit algebraic `enum TcpState` / connection state + gate-and-drain teardown ([07](07-lifetimes.md)) |
| `VNET` global-swapping macros | Every network stack is an explicit `NetStack` instance from day one — zero global network state |

## Packets (`unique struct Packet`)

```vestra
module services.net
forbid RawMemory, Mmio, Asm, Extern

public unique struct Packet {
    // Move-only (`unique` + `deinit`): never silently copied, never double-freed.
    // Ownership transfers via `sink` when handed to TX queues, sockets, or filters.
    private var handle: PacketBufId
    public var meta: PacketMeta

    deinit {
        releasePacketBuf(self.handle)
    }
}
```

Keeps everything that makes `mbuf` fast: external counted storage for zero-copy `sendfile`, unmapped page arrays for kernel TLS and NIC offloads, packet metadata (RX interface, RSS hash, checksum/TSO/LRO offload flags, VLAN, tags), and per-CPU slab magazines (`netstat -m` projected from these counters).

## Stack layers

```text
 sockets        stream, datagram, raw, UNIX-domain, routing, netlink; sockbufs; accept filters
 transport      TCP (pluggable stack & congestion control protocols), UDP, SCTP, raw IP
 network        IPv4, IPv6, ICMP, ND, ARP, multicast, reassembly, IPsec, tunnels
 routing        FIBs, nexthops (using EpochCtx), routing sockets & netlink projections
 filter         pf first; ipfw/dummynet by measured use
 link           Ethernet, VLAN, bridge, lagg, epair, tun/tap, loopback, WireGuard, BPF
 interfaces     L4 NetIfOps protocol [08]; multi-queue; RSS; offloads
```

- **Sockets:** exact FreeBSD contract for options, watermarks, `kqueue`/`poll`, `SCM_RIGHTS` descriptor passing (with cycle collection), `SO_REUSEPORT_LB`, `sendfile`, and error codes. UNIX-domain sockets come first (M4).
- **TCP:** pure zero-unsafe `packages/lib/tcp` state machine tested on the host with scripted packet traces and differentially against stock FreeBSD over virtual links with loss and reordering. Pluggable `protocol TcpCongestion` supports NewReno and CUBIC first.
- **Configuration:** L6 decodes `SIOC*` ioctls, routing sockets, and netlink into typed requests; routing-socket and netlink notifications are two L6 renderings of one internal event type.
- **`pf`:** `/dev/pf` `nvlist` ioctls match `pfctl`; filter hooks return an algebraic `enum PfilVerdict { case pass(Packet); case drop; case consumed }` so ownership of `Packet` moves cleanly with the verdict (impossible to use a dropped or consumed packet!).
- **Virtual stacks (`VIMAGE`):** because every stack is a `NetStack` struct (never a `static` global), a jail's VNET is simply another instance connected via `epair`/bridge and torn down via a lease ending.
- **Cryptography:** one shared crypto framework (IPsec, kTLS, WireGuard, GELI, `/dev/random`) built from permissively licensed primitives, verified against test vectors on the host, with constant-time requirements documented and per-ISA assembly in L1 where needed.

## Performance

Per-CPU RX/TX queues, batching across the L4↔L5 boundary, zero shared cache lines per packet on the receive path, RSS flow affinity, checksum/TSO/LRO offloads, and epoch-protected lock-free route/interface lookups (`using EpochCtx`). Hot-path disassembly is inspected directly and benchmarked against both stock FreeBSD and ModernBSD from M6.
