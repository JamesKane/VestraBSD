# LLD: `interfaces-and-routes` — Instance `NetStack`, L4 `NetIfOps`, Neighbours, BPF, and Control Plane

- **Milestone:** M5 (Network)
- **Triggers:** I (Shared interface), C (Concurrency)
- **Layers:** L4 (`packages/drivers/bus`: `drivers.net`, `drivers.virtio_net`), L5 (`packages/services/net`: `netstack`, `bpf`, `socket`), L6 (`packages/contract/syscall`)
- **Zero-unsafe guarantee:** `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` across all L4, L5, and L6 modules (0 entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Provides an explicit, VNET-ready network stack instance (`struct NetStack`) with zero global protocol assumptions, bridging zero-unsafe L4 NIC drivers (`virtio-net`) to L5 IPv4/IPv6 routing, ARP/NDP neighbour caches, clonable `/dev/bpf`, and L6 `SIOC*` / `PF_ROUTE` / `NETLINK_ROUTE` / `sysctl` projections.

## 2. L4 ↔ L5 Interface Boundary (`drivers.net`)

Follows the same zero-unsafe upward-callback pattern as `drivers.block`:
- L4 (`drivers.net`) defines `NetIfOps` (`txFn`, `setFlagsFn`, `leaseIdFn`) and registers attached NICs (`vtnet0`, etc.) with their MAC address, MTU (1500), hardware lease ID, and RX callback hook (`netRegisterRxSink`).
- **`drivers.virtio_net`**: zero-unsafe Virtio 1.0 modern PCI NIC (`0x1af4:0x1000` transitional / `0x1041` modern):
  - Uses L3 `lease.leaseCreate` + `leaseGrantRegs` + `leaseGrantIrq` + `leaseGrantDma` + `lease.withGate` (`linear struct GateToken`) + ten-step ending (`pubRevoke`, `stop`, `busIsolate`, `failInflight`, `destroy`).
  - Pre-posts 32 RX descriptors in `rxq` (queue 0) and uses 32 TX descriptors in `txq` (queue 1), each backed by a coherent DMA buffer pool (`DmaCoherentHandle`) with a 12-byte `virtio_net_hdr_v1` prefix.
  - MSI-X with shared PCI INTx fallback; RX IRQ wakes a dedicated kernel RX worker thread (`virtio-net-rx`) so packet processing never runs complex transport locks in hard IRQ context.
  - **Forced unbind (`virtioNetForceUnbind`)**: runs the L3 ten-step `leaseEnd(leaseId, .adminDetach)`, waits for active `GateToken` holders to drain, detaches `vtnet0` from `NetStack` (marking `IFF_RUNNING` clear and flushing pending neighbour frames), releases all DMA/IRQ/register grants, and leaves `activeGrants == 0`.

## 3. `struct NetStack` Data Model (`svc_net.netstack`)

```vestra
public const MAX_NETIFS: Int = 8
public const MAX_IF_ADDR4: Int = 8
public const MAX_IF_ADDR6: Int = 8
public const MAX_ROUTES4: Int = 64
public const MAX_ROUTES6: Int = 64
public const MAX_NEIGH4: Int = 64
public const MAX_NEIGH6: Int = 64
public const MAX_NEIGH_PENDING: Int = 4

public struct NetIf {
    public var inUse: Bool
    public var ifIndex: UInt32     // 1 = lo0, 2 = vtnet0, ...
    public var name: [16]UInt8
    public var nameLen: Int
    public var isLoopback: Bool
    public var flags: UInt32       // IFF_UP, IFF_BROADCAST, IFF_LOOPBACK, IFF_RUNNING, IFF_PROMISC, IFF_MULTICAST
    public var mtu: UInt32
    public var mac: [6]UInt8
    public var nicUnit: UInt32     // L4 drivers.net device ID (0 for lo0)
    public var addr4: [8]IfAddr4
    public var addr6: [8]IfAddr6
    public var stats: IfStats
}
```

### Routing & Forwarding
- **IPv4 FIB (`Route4`)**: destination, netmask, prefix length, gateway, `ifIndex`, flags (`RTF_UP`, `RTF_GATEWAY`, `RTF_HOST`, `RTF_STATIC`, `RTF_LOCAL`). Longest-prefix match selects the best route. Adding an interface address automatically installs the connected subnet route and local host route.
- **IPv6 FIB (`Route6`)**: 16-byte destination, prefix length (`0..128`), next-hop gateway, `ifIndex`, flags. Bringing a non-loopback interface `IFF_UP` automatically derives its EUI-64 link-local address (`fe80::...`) and sends an ICMPv6 Router Solicitation (RS). Receiving an ICMPv6 Router Advertisement (RA) with a Prefix Information Option (`A` autonomous flag, `/64`) installs the SLAAC global address and default IPv6 route (`::/0` via the RA source link-local address).

### Neighbour Resolution (ARP & NDP)
- Each ARP (`Neigh4`) and NDP (`Neigh6`) entry has explicit state (`empty`, `incomplete`, `reachable`, `stale`) with expiry timestamp and up to 4 pending `Packet` slot IDs.
- On TX cache miss: the packet's slot ID is queued in the neighbour's pending ring (evicting oldest cleanly via `pktPoolFree` if full), and an ARP Request or NDP Neighbor Solicitation (solicited-node multicast `ff02::1:ffXX:XXXX` -> Ethernet `33:33:ff:XX:XX:XX`) is transmitted.
- On ARP Reply / gratuitous ARP / NDP Neighbor Advertisement (or solicited NS/RS/RA source link-layer address option): the neighbour transitions to `reachable`, all queued packets are drained into a stack-local batch, `gNetStack` lock is released, and the batch is transmitted with the resolved Ethernet destination MAC — preventing lock inversion and leaking zero packets on expiry or interface detach!

## 4. Clonable `/dev/bpf` (`svc_net.bpf`)

- Opening `/dev/bpf` (or `/dev/bpf0`) allocates a distinct `BpfDesc` slot (`MAX_BPF_DEVS = 16`, `FILE_BPF`), matching FreeBSD's clonable BPF device semantics required by stock `dhclient(8)` and `tcpdump(1)`.
- Supports `BIOCGBLEN`, `BIOCSBLEN`, `BIOCSETIF`, `BIOCGETIF`, `BIOCGDLT` (`DLT_EN10MB = 1`, `DLT_NULL = 0`), `BIOCSDLT`, `BIOCGDLTLIST`, `BIOCPROMISC`, `BIOCIMMEDIATE`, `BIOCGHDRCMPLT`, `BIOCSHDRCMPLT`, `BIOCGFEEDBACK`, `BIOCSFEEDBACK`, `BIOCSETF`, `BIOCSETFNR`, `BIOCGRTIMEOUT`, `BIOCSRTIMEOUT`, `BIOCGSTATS`, `BIOCVERSION` (`1.1`), `BIOCFLUSH`, `BIOCLOCK`, `BIOCGDIRECTION`, `BIOCSDIRECTION`, `FIONREAD`, `FIONBIO`.
- **Tap points**: every RX frame and every TX frame on an interface is tapped to attached BPF descriptors (honouring `BPF_D_IN`/`BPF_D_OUT`/`BPF_D_INOUT`, filter program via `netparse.bpfEval`, and `struct bpf_hdr` 4-byte `BPF_WORDALIGN` framing).
- **`write()`**: injects raw L2 Ethernet frames directly onto the bound interface (for `dhclient` DHCPDISCOVER/DHCPREQUEST!), optionally filling source MAC unless `hdrCmplt` is set.
- **`read()` / `poll()` / `kqueue`**: wakes readers immediately in `BIOCIMMEDIATE` mode or when buffer fills / read timeout expires.

## 5. Control Plane & L6 Projections

- **Unified internal tables** back all four FreeBSD control-plane views:
  1. `SIOC*` ioctls (`SIOCGIFFLAGS`, `SIOCSIFFLAGS`, `SIOCGIFADDR`, `SIOCSIFADDR`, `SIOCAIFADDR`, `SIOCDIFADDR`, `SIOCGIFNETMASK`, `SIOCGIFBRDADDR`, `SIOCGIFMTU`, `SIOCSIFMTU`, `SIOCGIFINDEX`, `SIOCGIFCONF`, `SIOCGIFMEDIA`/`XMEDIA`, `SIOCAIFADDR_IN6`, `SIOCDIFADDR_IN6`, `SIOCGIFADDR_IN6`, `SIOCGIFNETMASK_IN6`, `SIOCGIFAFLAG_IN6`, `SIOCGIFALIFETIME_IN6`, `SIOCGIFINFO_IN6`, `SIOCSIFINFO_IN6`, `SIOCSIFINFO_FLAGS`, `SIOCGDEFIFACE_IN6`, `SIOCGNBRINFO_IN6`).
  2. `AF_NETLINK` (`NETLINK_ROUTE`): `RTM_GETLINK`, `RTM_NEWLINK`, `RTM_GETADDR`, `RTM_NEWADDR`, `RTM_DELADDR`, `RTM_GETROUTE`, `RTM_NEWROUTE`, `RTM_DELROUTE`, `RTM_GETNEIGH`, `RTM_NEWNEIGH`, `RTM_DELNEIGH`.
  3. `AF_ROUTE` (`PF_ROUTE`): `RTM_ADD`, `RTM_DELETE`, `RTM_CHANGE`, `RTM_GET`, plus `RTM_IFINFO`/`RTM_NEWADDR` async messages.
  4. `sysctl` (`CTL_NET`): `NET_RT_DUMP`, `NET_RT_FLAGS` (ARP/NDP `RTF_LLINFO` entries for `arp -an` & `ndp -an`), `NET_RT_IFLIST`, `NET_RT_IFLISTL`, `NET_RT_NHOP`, `net.link.generic.system.ifcount`, `net.link.generic.ifdata.*`.

## 6. Lock Ordering

```text
RANK_NET_PCB (17) < RANK_SOCKET (18) < RANK_KQUEUE (19) < RANK_NET_STACK (31) < RANK_NET_BPF (34) < RANK_NET_NIC (35) < RANK_NET_PKT (36) < RANK_ZONE (40) < RANK_WCHAN (65)
```

Key invariant: `gNetStack` is ALWAYS dropped before calling into `transport` (higher-layer RX delivery) or waking `wchan` / `kqueue` or transmitting via L4 `drivers.net` when recursion is possible (e.g., loopback TX enqueues to a local batch and delivers after releasing `gNetStack`).

## 7. Verification Plan

- **`check/` Model 16 (`net-if-unbind`)**: concurrent RX/TX + `vtnet0` forced unbind through `Lease` + `GateToken`; verifies 0 leaked grants and 0 UAF, catching a planted bug that transmits without holding `GateToken`.
- **`check/` Model 17 (`net-arp-ndp-queue`)**: concurrent neighbour resolution + packet queuing + expiry/detach flush; verifies 0 leaked `Packet` slots, catching a planted bug that drops pending queue without freeing slots.
- Live 3-ISA QEMU `./vb nettest`: `dhclient vtnet0`, IPv6 SLAAC, `ping`, `ping6`, `ifconfig`, `netstat -rn`, `arp -an`, `ndp -an`, `tcpdump -i vtnet0`, and forced `vtnet0` unbind verifying `active_grants=0`.

## 8. Non-Goals (M5)

- Multi-queue RSS, VLAN subinterfaces (`vlan(4)`), `bridge(4)`, `epair(4)`, `pf(4)` packet filter, and per-jail VNET creation (deferred to Track C1/C3).
