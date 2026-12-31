# LLD: Packet Filter (`pf`) and Virtual L2/L3 Interfaces (`epair`, `bridge`, `vlan`, `tun`/`tap`, `lagg`)

- **Track / Milestone:** Track C3 (Contract breadth — `pf` + virtual network interfaces)
- **Triggers:** C (Concurrency — atomic ruleset swap, concurrent packet evaluation + state table GC + VNET teardown), P (Structural port of FreeBSD `pf(4)` semantics into zero-unsafe Vestra), I (Shared L2/L3 virtual interface framework in `svc_net`)
- **Layers:** L2 (`packages/lib/pf`), L5 (`packages/services/net/src/{pf.vst,virtif.vst,netstack.vst,socket.vst}`), L6 (`packages/contract/syscall/src/{c_ops.vst,m5_net_ops.vst,io_ops.vst}`)
- **Zero-unsafe guarantee:** `forbid RawMemory, Mmio, Asm, Extern` and `[build] nofp = true` across every module (0 new entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-31)

## 1. Purpose

Deliver a 100% zero-unsafe, per-VNET FreeBSD 16-compatible `pf(4)` stateful packet filter (filtering, stateful TCP/UDP/ICMP inspection, NAT/RDR/BINAT address & port translation with incremental RFC 1624 checksum adjustment, CIDR tables, atomic ticketed ruleset transactions, and packet scrubbing) alongside the five core FreeBSD virtual L2/L3 interface types (`epair(4)`, `bridge(4)`, `vlan(4)`, `tun(4)`/`tap(4)`, and `lagg(4)`). Unmodified stock FreeBSD 16 `pfctl(8)` (via FreeBSD 16 `NETLINK_GENERIC` `"pfctl"` family and `/dev/pf` ioctls) and `ifconfig(8)` drive all features directly.

## 2. Pure Zero-Unsafe `pf` Engine (`packages/lib/pf`)

```vestra
module pflib
forbid RawMemory, Mmio, Asm, Extern

public const MAX_PF_RULES: Int = 128
public const MAX_PF_STATES: Int = 256
public const MAX_PF_TABLES: Int = 16
public const MAX_PF_TABLE_ADDRS: Int = 64

public const PF_INOUT: UInt8 = 0
public const PF_IN: UInt8 = 1
public const PF_OUT: UInt8 = 2

public const PF_PASS: UInt8 = 0
public const PF_DROP: UInt8 = 1
public const PF_SCRUB: UInt8 = 2
public const PF_NAT: UInt8 = 4
public const PF_BINAT: UInt8 = 6
public const PF_RDR: UInt8 = 8
public const PF_MATCH: UInt8 = 12

public const PF_OP_NONE: UInt8 = 0
public const PF_OP_IRG: UInt8 = 1   // inside range
public const PF_OP_EQ: UInt8 = 2
public const PF_OP_NE: UInt8 = 3
public const PF_OP_LT: UInt8 = 4
public const PF_OP_LE: UInt8 = 5
public const PF_OP_GT: UInt8 = 6
public const PF_OP_GE: UInt8 = 7
public const PF_OP_XRG: UInt8 = 8   // outside range
public const PF_OP_RRG: UInt8 = 9   // inclusive range (lo:hi)

public const PF_ADDR_ADDRMASK: UInt8 = 0
public const PF_ADDR_DYNIFTL: UInt8 = 2
public const PF_ADDR_TABLE: UInt8 = 3
public const PF_ADDR_RANGE: UInt8 = 5
public const PF_ADDR_NONE: UInt8 = 6
```

### Key Data Structures
- **`PfAddrSpec`**: `addrType` (`ADDRMASK`, `TABLE`, `DYNIFTL`, `RANGE`, `NONE`), `af`, 16-byte `addr` & `mask`, `neg`, `tableName`, `ifName`, `portOp`, `portLo`, `portHi`.
- **`PfRule`**: `action`, `direction`, `quick`, `keepState`, `af`, `proto`, `ifName`, `ifNot`, `src: PfAddrSpec`, `dst: PfAddrSpec`, `natAddr: [16]UInt8`, `natMask: [16]UInt8`, `natPortLo/Hi`, `tcpFlags`/`tcpFlagMask`, `icmpType`/`icmpCode`, `minTtl`, `maxMss`, `scrubFlags`, `tag`, `matchTag`, `ruleNr`, and live counters (`evaluations`, `packetsIn`, `packetsOut`, `bytesIn`, `bytesOut`, `statesCur`, `statesTotal`).
- **`PfTable`**: named CIDR table (`<name>`) with longest-prefix match and negated-entry (`!cidr`) precedence matching FreeBSD `pf_table.c`, plus per-table match/nomatch counters.
- **`PfState`**: dual-key stateful entry (`wireKey` + `stackKey` for seamless bidirectional NAT/RDR reverse translation!), `stateId: UInt64`, `creatorId: UInt32`, `ruleNr`, `direction`, `proto`, `af`, `tcpState` (SYN_SENT / SYN_RCVD / ESTABLISHED / FIN_WAIT / CLOSED), `seqLo`/`seqHi`, `natType` (`NONE`/`NAT`/`RDR`/`BINAT`), `createdMs`, `expireMs`, `packets[2]`, `bytes[2]`.
- **`PfEngine` (one per VNET)**:
  - Active ruleset (`activeFilter`, `activeNat`, `activeRdr`, `activeScrub`) + inactive staging ruleset (`staged*`) guarded by a monotonic `ticket: UInt32`.
  - **Atomic transaction (`begin` -> `addRule` -> `commit` / `rollback`)**: rules are added exclusively to the inactive staging buffer; `commit` swaps active ↔ inactive atomically in O(1) without ever exposing a half-loaded ruleset to concurrent packets; `rollback` discards staged rules cleanly.
  - **Evaluation (`pfEval`)**:
    1. If `!enabled`, immediately return `.pass` (zero overhead).
    2. Parse L3/L4 header into `PfPktMeta` (IPv4 or IPv6, TCP/UDP/ICMP/ICMPv6, ports, TCP flags, TTL, payload len).
    3. **State lookup**: check `PfState` table by 5-tuple (`af, proto, src, sport, dst, dport`) matching either `wireKey` (inbound) or `stackKey` (outbound). On hit: update TCP state machine + counters + expiry, apply reverse/forward NAT/RDR rewrite if state carries translation, and return `.passRewrite` or `.pass`.
    4. **Scrub pass** (if scrub rules exist): enforce `min-ttl`, `max-mss` clamping, normalize DF/fragment checks.
    5. **Translation pass (NAT on `PF_OUT`, RDR on `PF_IN`)**: first-match translation rule computes rewritten IP/port (ephemeral port allocation for NAT when needed), records pending translation.
    6. **Filter pass**: last-match (stopping immediately on `quick`) across `activeFilter` rules matching interface, direction, AF, protocol, src/dst address/CIDR/table/port, TCP flags (`flags S/SA`), ICMP type/code.
    7. If final action is `PF_PASS` and (`keepState != 0` or translation occurred): insert dual-key `PfState` (`wireKey` & `stackKey`) so return traffic automatically matches and reverse-translates!
    8. Return `PfVerdict` (`pass`, `drop`, `passRewrite(newSrcIp, newSrcPort, newDstIp, newDstPort)`).

### Incremental Checksum Rewriting
- `netparse` / `pflib` applies RFC 1624 incremental 16-bit one's-complement checksum adjustment to IPv4 header checksum and TCP/UDP checksums whenever NAT or RDR rewrites an IP address or port, keeping zero-copy packet mutation fast and verified on all 3 ISAs.

## 3. Virtual L2/L3 Interfaces (`svc_net.virtif` & `svc_net.netstack`)

All five virtual interface types live inside `NetStack` with zero unsafe code and clean `SIOCIFCREATE`/`SIOCIFCREATE2`/`SIOCIFDESTROY`/`SIOCIFGCLONERS` lifecycle:

| Interface | Kind | Semantics & Data Path | Control Plane |
|---|---|---|---|
| **`epair(4)`** | `IF_KIND_EPAIR` | Creating `epairN` allocates paired `epairNa` + `epairNb` with unique LAA MACs. TX on one end enqueues directly into the peer end's RX path (across VNET boundaries if the peer was moved with `SIOCSIFVNET`!). Destroying either end destroys both. | `SIOCIFCREATE2`, `SIOCIFDESTROY`, `SIOCSIFVNET` |
| **`bridge(4)`** | `IF_KIND_BRIDGE` | L2 learning switch (`MAX_BRIDGE_MEMBERS = 8`, `MAX_BRIDGE_FDB = 64`, ageing timeout 240 s). On member RX: learn `(srcMac -> ingressIfIndex)`, pass frame to bridge's own L3 stack if unicast-to-bridge or broadcast/multicast, and forward to learned egress port (or flood all other `IFF_UP` members, never back to ingress). | `SIOCSDRVSPEC` / `SIOCGDRVSPEC`: `BRDGADD`, `BRDGDEL`, `BRDGGIFFLGS`, `BRDGSIFFLGS`, `BRDGGIFS`, `BRDGRTS`, `BRDGFLUSH`, `BRDGGPARAM`, `BRDGGFLAGS`, `BRDGSFLAGS`, `BRDGSTO`/`BRDGGTO`, `BRDGSCACHE`/`BRDGGCACHE` |
| **`vlan(4)`** | `IF_KIND_VLAN` | IEEE 802.1Q tagging (`EtherType = 0x8100`, `vid: 1..4094`, `pcp: 0..7`) bound to a parent interface. TX inserts 4-byte 802.1Q tag and transmits on parent; parent RX strips 4-byte 802.1Q tag and demuxes to matching `(parentIfIndex, vid)` subinterface. | `SIOCSETVLAN`, `SIOCGETVLAN` (`struct vlanreq`) |
| **`tun(4)` / `tap(4)`** | `IF_KIND_TUN` / `IF_KIND_TAP` | Clonable `/dev/tun` & `/dev/tap` (`FILE_TUN`, `MAX_TUN_DEVS = 8`). Opening `/dev/tun` creates `tunN` (L3 IP packets, optional 4-byte `AF_*` header via `TUNSIFHEAD`); `/dev/tap` creates `tapN` (L2 Ethernet frames). Kernel TX queues packet into the device RX ring and wakes `read`/`poll`/`kqueue`; userspace `write()` injects the packet directly into `NetStack` RX. | `/dev/tun*`, `/dev/tap*`, `TUNSIFHEAD`/`TUNGIFHEAD`, `TUNSIFMODE`, `TUNSIFINFO`/`TUNGIFINFO`, `TUNSIFPID`, `TAPGIFNAME`, `FIONREAD`, `FIONBIO` |
| **`lagg(4)`** | `IF_KIND_LAGG` | Link aggregation (`MAX_LAGG_PORTS = 4`) supporting `LAGG_PROTO_FAILOVER`, `LAGG_PROTO_ROUNDROBIN`, `LAGG_PROTO_LOADBALANCE` (L2/L3/L4 tuple hash), and `LAGG_PROTO_LACP` (port active/collecting/distributing state + LACPDU processing). Automatically fails over TX to next active `IFF_UP` member port when primary member goes down; member RX delivers frames up through the `lagg` interface. | `SIOCSLAGG`, `SIOCGLAGG`, `SIOCSLAGGPORT`, `SIOCGLAGGPORT`, `SIOCSLAGGDELPORT`, `SIOCGLAGGFLAGS`, `SIOCSLAGGHASH`, `SIOCGLAGGOPTS`, `SIOCSLAGGOPTS` |

## 4. `pf` Control Plane (`NETLINK_GENERIC` `"pfctl"` + `/dev/pf`)

Unmodified FreeBSD 16 `pfctl(8)` communicates via `libpfctl`:
1. Opens `AF_NETLINK` with `NETLINK_GENERIC (16)` and sends `CTRL_CMD_GETFAMILY` (`GENL_ID_CTRL = 16`) with `CTRL_ATTR_FAMILY_NAME = "pfctl"`.
2. Kernel replies with `CTRL_CMD_NEWFAMILY` assigning dynamic family ID `PF_GENL_FAMILY_ID = 32` and version `1`.
3. `pfctl` issues `PFNL_CMD_*` messages (`START`, `STOP`, `GET_STATUS`, `CLEAR_STATUS`, `BEGIN`, `COMMIT`, `ROLLBACK`, `ADDRULE`, `GETRULES`, `GETRULE`, `GETSTATES`, `CLRSTATES`, `KILLSTATES`, `ADD_TABLE`, `DEL_TABLE`, `CLEAR_TABLES`, `TABLE_ADD_ADDR`, `TABLE_DEL_ADDR`, `TABLE_SET_ADDR`, `TABLE_GET_ADDR`, `TABLE_TEST_ADDRS`, `GET_TSTATS`, `NATLOOK`, `SET_TIMEOUT`, `GET_TIMEOUT`, `SET_LIMIT`, `GET_LIMIT`, `BEGIN_ADDRS`, `ADD_ADDR`, `GET_ADDRS`, `GET_ADDR`, `GET_RULESETS`, `GET_RULESET`, `GETCREATORS`, `SET_DEBUG`, `SET_STATUSIF`, `OSFP_FLUSH`), scoped strictly to the calling socket's `vnetId`!
4. `/dev/pf` (`FILE_PF`) is also exposed in `devfs` (required because `pfctl` opens `/dev/pf` to verify permissions and supports legacy `DIOCSTART`/`DIOCSTOP`/`DIOCGETSTATUS`/`DIOCXBEGIN`/`DIOCXCOMMIT`/`DIOCXROLLBACK` ioctls).

## 5. Lock Ordering

```text
RANK_NET_PCB (17) < RANK_SOCKET (18) < RANK_KQUEUE (19) < RANK_NET_STACK (31) < RANK_PF (32) < RANK_NET_BPF (34) < RANK_NET_NIC (35) < RANK_NET_PKT (36)
```

Key invariant: `gPf` (`RANK_PF`) is always a leaf relative to `gNetStack` (`RANK_NET_STACK`) and never calls back into `gNetStack` or `gNet` (sockets). Cross-VNET `epair` and `bridge` forwarding release `gNetStack` or operate via stack-local packet handoff batches so no lock recursion or AB/BA deadlock can occur across VNETs.

## 6. Verification Plan

- **Host & Fuzz (`tests/host_c`)**: 50,000+ randomized `pflib` rule evaluations, NAT/RDR state matches, CIDR table longest-prefix + negation tests, atomic transaction commit/rollback tests, TCP window/state transitions, and RFC 1624 checksum invariance proofs.
- **`check/` Model 36 (`pf-ruleset-swap`)**: concurrent packet filtering + `pfctl` transactional ruleset commit/rollback + state expiry; verifies every packet sees either the complete old ruleset or complete new ruleset (never partial) and 0 leaked state slots — catching a planted non-atomic ruleset clear bug.
- **`check/` Model 37 (`bridge-epair-loop`)**: concurrent `epair` cross-VNET TX/RX + `bridge` learning/flooding + member removal; verifies 0 forwarding loops and 0 leaked packets — catching a planted bug that floods back to ingress port.
- **3-ISA QEMU `./vb ctest`**:
  - Unmodified stock FreeBSD 16 `ifconfig`: `epair`, `bridge` (L2 switching + FDB learning across jails), `vlan` (802.1Q tag/untag end-to-end across `epair`), `tun`/`tap` (userspace packet inject/capture), `lagg` (failover & roundrobin).
  - Unmodified stock FreeBSD 16 `pfctl(8)`: `pfctl -e`, `pfctl -f`, `pfctl -sr`, `pfctl -ss`, `pfctl -si`, `pfctl -t <tbl> -T add/show/test/delete`, `pfctl -F all`, `pfctl -d`.
  - End-to-end stateful filtering (block vs pass keep state) and NAT/RDR across VNET jails & dual-VM QEMU traffic!

## 7. Non-Goals

- ALTQ traffic shaping, `pfsync(4)` HA state replication, `pflog(4)` binary logger interface, and `netpfil` dummynet pipes (can be added incrementally without changing `PfEngine`).
- Spanning Tree Protocol (RSTP) on `bridge(4)` (stubbed parameters accepted cleanly by `ifconfig`).
