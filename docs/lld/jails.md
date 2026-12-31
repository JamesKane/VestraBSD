# LLD: Hierarchical Jails and Per-Jail VNET (`jails`)

- **Track / Milestone:** Track C1 (Contract breadth — Jails + per-jail VNET)
- **Triggers:** C (Concurrency — hierarchical create/attach/remove races, VNET teardown & interface reclaim), I (Shared interface across `lib/auth`, `proc`, `vfs`, `svc_net`, `contract_syscall`)
- **Layers:** L2 (`packages/lib/jail` + `packages/lib/auth`), L5 (`packages/services/proc/src/jail.vst`, `packages/services/net/src/netstack.vst`, `packages/services/vfs/src/vnode.vst`), L6 (`packages/contract/syscall/src/c_ops.vst`, `sysctl.vst`, `dispatch.vst`)
- **Zero-unsafe guarantee:** `forbid RawMemory, Mmio, Asm, Extern` and `[build] nofp = true` across every module in `lib/jail`, `proc`, `vfs`, `svc_net`, and `contract_syscall` (0 new entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-31)

## 1. Purpose

Implement FreeBSD 16 hierarchical jails (`prison0` root + nested children), jail descriptors, credential/process/filesystem isolation, and per-jail virtual network stacks (`VNET`) backed by explicit `NetStack` instances. Unmodified stock FreeBSD 16 `jail(8)`, `jls(8)`, `jexec(8)`, `ifconfig(8) <if> vnet <jail>`, and `ifconfig(8) <if> -vnet <jail>` operate against the kernel using native FreeBSD syscalls, `security.jail.*` / `security.jail.param.*` sysctls, and `SIOCSIFVNET` / `SIOCSIFRVNET`.

## 2. Vestra Types

### Pure Library (`packages/lib/jail`, zero-unsafe)

```vestra
module jaillib
forbid RawMemory, Mmio, Asm, Extern

public const MAX_JAILS: Int = 32
public const MAX_VNETS: Int = 16
public const MAX_JAIL_IPS4: Int = 8
public const MAX_JAIL_IPS6: Int = 8

public const JAIL_CREATE: UInt32 = 0x01
public const JAIL_UPDATE: UInt32 = 0x02
public const JAIL_ATTACH: UInt32 = 0x04
public const JAIL_DYING: UInt32 = 0x08
public const JAIL_USE_DESC: UInt32 = 0x10
public const JAIL_AT_DESC: UInt32 = 0x20
public const JAIL_GET_DESC: UInt32 = 0x40
public const JAIL_OWN_DESC: UInt32 = 0x80

public const JAIL_SYS_DISABLE: Int32 = 0
public const JAIL_SYS_NEW: Int32 = 1
public const JAIL_SYS_INHERIT: Int32 = 2

// FreeBSD PR_ALLOW_* permission mask (sys/jail.h)
public const PR_ALLOW_SET_HOSTNAME: UInt64 = 0x0000_0001
public const PR_ALLOW_SYSVIPC: UInt64 = 0x0000_0002
public const PR_ALLOW_RAW_SOCKETS: UInt64 = 0x0000_0004
public const PR_ALLOW_CHFLAGS: UInt64 = 0x0000_0008
public const PR_ALLOW_MOUNT: UInt64 = 0x0000_0010
public const PR_ALLOW_QUOTAS: UInt64 = 0x0000_0020
public const PR_ALLOW_SOCKET_AF: UInt64 = 0x0000_0040
public const PR_ALLOW_MLOCK: UInt64 = 0x0000_0080
public const PR_ALLOW_RESERVED_PORTS: UInt64 = 0x0000_8000
public const PR_ALLOW_ROUTING: UInt64 = 0x0020_0000

public enum PrisonState: UInt8 {
    case free = 0
    case alive = 1
    case dying = 2
}

public struct PrisonRecord {
    public var state: PrisonState
    public var jid: UInt32
    public var parentJid: UInt32
    public var vnetId: UInt32          // 0 = host VNET0; >0 = owned VNET
    public var ownsVnet: Bool
    public var rootVnode: UInt32
    public var persist: Bool
    public var enforceStatfs: UInt8    // 0 = all, 1 = below root, 2 = root only
    public var securelevel: Int32
    public var childrenCur: UInt32
    public var childrenMax: UInt32
    public var refCount: UInt32        // active processes + child jails + open jail descs
    public var urefCount: UInt32       // user-visible references (procs + persist + own_desc)
    public var allowFlags: UInt64
    public var ip4Mode: Int32          // JAIL_SYS_{DISABLE,NEW,INHERIT}
    public var ip6Mode: Int32
    public var ip4Count: Int
    public var ip4Addrs: [8]UInt32
    public var ip6Count: Int
    public var ip6Addrs: [8][16]UInt8
    public var name: [64]UInt8
    public var nameLen: Int
    public var path: [128]UInt8
    public var pathLen: Int
    public var hostname: [64]UInt8
    public var hostnameLen: Int
    public var domainname: [64]UInt8
    public var domainnameLen: Int
    public var hostuuid: [64]UInt8
    public var hostuuidLen: Int
    public var hostid: UInt64
    public var osrelease: [64]UInt8
    public var osreleaseLen: Int
    public var osreldate: UInt32
    public var devfsRuleset: UInt32
}
```

### Structural Ownership & Linear Teardown Token

- **`PrisonTable` (`packages/lib/jail`)**: Pure zero-unsafe state machine governing the jail hierarchy (`prison0` always alive at index 0, `jid == 0`), monotonic parent→child permission narrowing (`child.allowFlags &= parent.allowFlags`), `children.max` depth/count enforcement, hierarchical name lookup (`parent.child`), `prisonIsDescendant(ancestor, target)`, IPv4/IPv6 address confinement checks, and reference-counted `alive -> dying -> free` transitions.
- **`linear struct VnetClaim` (`svc_net.netstack`)**: Owned linear handle returned by `netVnetCreate(parentVnetId)` and consumed exclusively by `netVnetDestroy(claim, returnToVnetId)`. It is a compile-time error for a VNET jail to drop a `VnetClaim` without reclaiming every physical interface back to the parent VNET and destroying every virtual interface (`epair`, `bridge`, `vlan`, `tun`, `tap`, `lagg`) owned by the dying VNET.

### Extended `auth.Cred` (`packages/lib/auth`)

- `Cred` already carries `jailId: UInt32`; Track C1 adds `vnetId: UInt32` and `jailAllow: UInt64` cached on `Cred` (atomically updated on `jail_attach` / `jail_set(JAIL_ATTACH)`), plus `PrivAction.jailAdmin`, `PrivAction.vnetAdmin`, and `PrivAction.pfAdmin`.
- `authorize()` enforces:
  - Host-only actions (`reboot`, `kldLoad`, `vfsMount` without `PR_ALLOW_MOUNT`) require `jailId == 0`.
  - `netAdmin` / `pfAdmin` inside a jail require either `vnetId != 0` (the jail owns its own VNET) or `PR_ALLOW_ROUTING`.
  - Hierarchical visibility (`credCanSee`) allows a viewer in jail `A` to see target in jail `B` iff `A == 0 || A == B || prisonIsDescendant(A, B)`.

## 3. Multi-VNET `NetStack` Architecture (`svc_net.netstack`)

- Replace the single global `NetStack` with a table of `MAX_VNETS = 16` independent `NetStack` instances (`vnetId = 0` is host VNET0, always active; `1..15` allocated to `vnet=new` jails).
- Every `NetStack` instance holds:
  - Its own `NetIf` table (with its own `lo0` at `ifIndex = 1`, `127.0.0.1/8` and `::1/128` automatically installed on VNET creation).
  - Its own IPv4/IPv6 FIB (`Route4`, `Route6`), ARP/NDP neighbour tables (`Neigh4`, `Neigh6`), IPv4/IPv6 forwarding toggle, and `PfInstance` slot index (`vnetId`).
- Every socket (`SockSlot`), PCB (`Pcb`), and BPF descriptor (`BpfDesc`) records its creating `vnetId: UInt32` and stays bound to that VNET for its lifetime (matching FreeBSD `so->so_vnet` semantics even if the owning process later exits or attaches elsewhere).
- **Interface Move (`SIOCSIFVNET` / `SIOCSIFRVNET`)**:
  - `netIfMoveVnet(srcVnet, ifName, dstVnet)`: moves an interface (refusing `lo0` with `EINVAL`) from `srcVnet` to `dstVnet`, flushing routes/neighbours referencing the old `ifIndex`, updating `homeVnet` (preserved for physical NICs so `jail_remove` returns them home), and updating `epair` peer cross-VNET pointers atomically under `gNetStack` lock.
  - On `netVnetDestroy(vnetId, parentVnetId)`:
    1. Every physical NIC (`homeVnet != vnetId`) is moved back to `parentVnetId` with `IFF_UP` cleared and routes flushed.
    2. Every virtual interface (`epair`, `bridge`, `vlan`, `tun`, `tap`, `lagg`) created inside the VNET is destroyed (and if an `epair` peer lives in another VNET, that peer is also cleanly torn down, leaving 0 dangling peer indices).
    3. The VNET's `PfInstance` rules, tables, and states are flushed and disabled.
    4. All pending neighbour `Packet` slots are freed back to `pktPoolFree` (0 leaked packets).

## 4. Syscall & Control-Plane Contract

### Syscalls (`packages/contract/syscall/src/c_ops.vst`)
- `jail(338)`: legacy `struct jail` (v2) wrapper creating & attaching a jail.
- `jail_attach(436)`: attaches calling process to `jid`, sets `rootVnode` + `cwdVnode`, updates `Cred` (`jailId`, `vnetId`, `jailAllow`), increments jail refs, decrements old jail refs.
- `jail_set(507)`: FreeBSD iovec key-value parser supporting `JAIL_CREATE`, `JAIL_UPDATE`, `JAIL_ATTACH`, `JAIL_DYING`, `JAIL_GET_DESC`, `JAIL_OWN_DESC`, `JAIL_USE_DESC`, `JAIL_AT_DESC`. Supports all standard parameters: `jid`, `name`, `path`, `persist`/`nopersist`, `host.hostname`, `host.domainname`, `host.hostuuid`, `host.hostid`, `vnet`, `ip4`, `ip4.addr`, `ip6`, `ip6.addr`, `children.max`, `enforce_statfs`, `securelevel`, `osrelease`, `osreldate`, `devfs_ruleset`, `allow.*`, `desc`, `errmsg`.
- `jail_get(506)`: FreeBSD iovec reader supporting lookup by `jid`, `name`, `lastjid` (for `jls(8)` iteration!), or `desc`, returning matching parameters and `dying`/`children.cur`/`parent`/`vnet`/`ip4.addr`/`ip6.addr`.
- `jail_remove(508)`: marks jail (and recursively all descendant jails) `dying`, delivers `SIGKILL` to every process inside those jails, clears `persist`, and triggers teardown once references hit 0.
- `jail_attach_jd(597)` / `jail_remove_jd(598)`: jail descriptor (`FILE_JAILDESC`) attach and remove.

### `sysctl` Projections (`packages/contract/syscall/src/sysctl.vst`)
- `security.jail.jailed` (0 on host, 1 inside any jail)
- `security.jail.vnet` (1)
- `security.jail.list` (`struct xprison` array filtered by caller's jail hierarchy)
- `security.jail.param.*` metadata tree (discovered by unmodified `libjail` / `jail(8)` / `jls(8)` via `CTL_SYSCTL_NAME2OID`, `CTL_SYSCTL_OIDFMT`, `CTL_SYSCTL_NEXT`, `CTL_SYSCTL_NAME`)
- Per-jail `kern.hostname`, `kern.domainname`, `kern.hostuuid`, `kern.hostid`, `kern.osrelease`, `kern.osreldate` read/write scoped to caller's prison (honouring `PR_ALLOW_SET_HOSTNAME`).

## 5. Lock Ordering

```text
RANK_PROC (15) < RANK_JAIL (16) < RANK_FD (16) ... < RANK_NET_PCB (17) < RANK_SOCKET (18) < RANK_NET_STACK (31) < RANK_PF (32) < RANK_NET_BPF (34) < RANK_NET_PKT (36)
```

Key invariant: `gJails` (`RANK_JAIL`) is NEVER held across `gProcs` (`RANK_PROC`) acquisition or VFS `lookupPath` (path lookup happens before taking `gJails`; `jail_remove` snapshots matching PIDs under `gJails`, releases `gJails`, then signals processes via `proc.table`, and finally calls `netVnetDestroy` outside `gJails`).

## 6. Verification Plan

- **Host & Fuzz (`tests/host_c`)**: 50,000+ randomized jail create/update/attach/remove/hierarchy/IP-confinement/permission-narrowing sequences verifying zero leaked refs, strict monotonic narrowing, and exact `prisonIsDescendant` transitivity.
- **`check/` Model 35 (`jail-vnet-teardown`)**: concurrent `jail_attach`, `epair` cross-VNET TX/RX, and `jail_remove` race; verifies 0 dangling VNET/peer references, 0 leaked `Packet` slots, and physical NIC return to parent VNET — plus planted bug catching premature VNET slot reuse while a socket still references it.
- **3-ISA QEMU `./vb ctest`**: unmodified stock FreeBSD 16 `jail(8)`, `jls(8)`, `jexec(8)`, nested child jail, VNET isolation (`ifconfig` sees only jail's own `lo0` + moved `epair0b`), cross-VNET `epair` + `bridge0` ping/TCP, `jail -r` returning interface & cleaning up `epair` cleanly with 0 leaks.

## 7. Non-Goals

- ZFS dataset delegation (`jail -m zfs.dataset=...`) — deferred to Track Z.
- `rctl`/`racct` per-jail resource limits and MAC policies — Track C2.
- `devfs` dynamic rule engine (`devfs_ruleset` numbers are stored/reported; basic jail devfs filtering hides raw disks/mem/kmem inside jails).
