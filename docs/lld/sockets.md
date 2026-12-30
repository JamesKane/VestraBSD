# LLD: Socket Layer, `AF_UNIX` with `SCM_RIGHTS` GC, and `lo0` Loopback (`sockets`)

- **Milestone:** M4 (Multi-user)
- **Triggers:** I (Shared interface), C (Concurrency)
- **Layers:** L5 (`services/net`), L6 (`contract/syscall`)
- **Zero-unsafe guarantee:** `forbid RawMemory, Mmio, Asm, Extern` across all L5/L6 modules (0 entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Provide the zero-unsafe L5 socket service (`packages/services/net`) backing:
1. **Complete `AF_UNIX` (`PF_LOCAL`)**: `SOCK_STREAM`, `SOCK_DGRAM`, `SOCK_SEQPACKET`, `socketpair`, `bind`, `listen`, `accept`/`accept4`, `connect`, `sendto`/`recvfrom`, `sendmsg`/`recvmsg`, `shutdown`, `getsockname`/`getpeername`, `setsockopt`/`getsockopt`, `SCM_CREDS`/`LOCAL_PEERCRED`, and `SCM_RIGHTS` fd passing with mark-and-sweep cycle GC.
2. **Minimal `lo0` loopback + boot `AF_ROUTE` / `AF_NETLINK` (`NETLINK_ROUTE`)**: so unmodified FreeBSD 16 `/etc/rc`, `ifconfig lo0`, `route`, `syslogd`, `devd`, and `sockstat` bring up `lo0` (`127.0.0.1` / `::1`) cleanly ahead of M5's full TCP/IP stack.

## 2. Vestra Types & Tagged States

```vestra
// packages/services/net (forbid RawMemory, Mmio, Asm, Extern)
public const DOM_UNIX: UInt8 = 1
public const DOM_INET: UInt8 = 2
public const DOM_ROUTE: UInt8 = 17
public const DOM_INET6: UInt8 = 28
public const DOM_NETLINK: UInt8 = 38

public const SOCK_STREAM: UInt8 = 1
public const SOCK_DGRAM: UInt8 = 2
public const SOCK_RAW: UInt8 = 3
public const SOCK_SEQPACKET: UInt8 = 5

public enum SockState: UInt8 {
    case unbound = 0
    case bound = 1
    case listening = 2
    case connected = 3
    case closed = 4
}

public struct SockMsg {
    public var inUse: Bool
    public var data: [1024]UInt8
    public var len: Int
    public var off: Int             // consumed offset for SOCK_STREAM partial reads
    public var senderPath: [104]UInt8
    public var senderPathLen: Int
    public var senderAddr4: UInt32
    public var senderPort: UInt16
    public var hasCreds: Bool
    public var credPid: UInt32
    public var credUid: UInt32
    public var credGid: UInt32
    public var nrights: Int
    public var rights: [8]UInt32    // retained vfs.fd FileDesc IDs in flight
}
```

## 3. `SCM_RIGHTS` Cycle Detection & Garbage Collection

Sending Unix socket `A` inside a `SCM_RIGHTS` message queued on `B` while `B` is queued on `A`, then closing both userland fds, creates an unreachable reference cycle (`A` held only by `B.recvQ`, `B` held only by `A.recvQ`).

**Mark-and-sweep GC (`sockUnixGc`)** runs whenever a socket fd closes while any `SCM_RIGHTS` descriptors are in flight (`gInflightRights > 0`):
1. Under `gNetLock` (`RANK_SOCKET` = 18), for every active `AF_UNIX` socket `s`, compute `inflightRefs[s]` = count of open `FileDesc` references to `s` currently sitting inside any `AF_UNIX` socket's `recvQ` or `acceptQ` `rights[]` arrays.
2. Query `extRefs = fileRefCount(s.fileId)` (for open `FileDesc`s pointing to `s`). Every socket `s` with `extRefs > inflightRefs[s]` (or still bound in the filesystem / listening) is an external root: mark `gcMark[s] = true` and push onto a BFS queue.
3. BFS propagates `gcMark = true` from each marked socket to every socket referenced inside its queued `rights[]`.
4. Any unmarked socket with `inflightRefs[s] > 0` belongs to an unreachable cycle: detach all `rights[]` file IDs from its queued messages into a local discard list, drop `gNetLock`, and invoke `fd.fileRelease(fid)` on every discarded ID — breaking the cycle with zero leaks and zero lock-rank violations.

## 4. `lo0` Loopback & Boot Netlink (`NETLINK_ROUTE`) / `AF_ROUTE`

- Maintains `Lo0State`: `name = "lo0"`, `ifIndex = 1`, `mtu = 16384`, `flags = IFF_UP | IFF_LOOPBACK | IFF_RUNNING | IFF_MULTICAST`, IPv4 `127.0.0.1/8`, IPv6 `::1/128` + `fe80::1/64`.
- Supports `SIOCGIFFLAGS`/`SIOCSIFFLAGS`, `SIOCGIFMETRIC`, `SIOCGIFMTU`, `SIOCGIFADDR`, `SIOCAIFADDR`/`SIOCDIFADDR`, `SIOCAIFADDR_IN6`, `SIOCGIFCONF`, `SIOCGIFSTATUS`, `SIOCGIFCAP`, `SIOCGIFDESCR`, `SIOCGIFGROUP`, `SIOCGIFMEDIA`, `SIOCGIFXMEDIA`.
- **`AF_NETLINK` (`NETLINK_ROUTE`)**: answers `RTM_GETLINK` (18), `RTM_GETADDR` (22), `RTM_GETROUTE` (26), and `RTM_NEWLINK`/`RTM_NEWADDR`/`RTM_NEWROUTE` with 4-byte-aligned `nlmsghdr` + `ifinfomsg`/`ifaddrmsg`/`rtmsg` + `NLA` attributes + `NLMSG_DONE`, so FreeBSD 16 `ifconfig lo0` and `route` (which default to netlink) work natively.
- **`AF_INET` / `AF_INET6` `SOCK_DGRAM` on `lo0`**: delivers datagrams locally between sockets bound to `127.0.0.1` / `INADDR_ANY` / `::1`, supporting `syslogd` and local datagram tests.

## 5. Lock-Rank Order

`RANK_VFS` (14) < `RANK_PROC` (15) < `RANK_FD` (16) < `RANK_SOCKET` (18) < `RANK_KQUEUE` (19) < `RANK_WCHAN` (65).
Socket lock `gNetLock` is always released before calling `fd.fileRelease` or `vnode` lookups, preventing any AB-BA deadlock.

## 6. Verification

- **`check/` Model 15 (`unix-scm-rights-gc`)**: exercises concurrent `SCM_RIGHTS` enqueue, peer close, and cycle GC — verifying zero leaks and zero UAF, and catching a planted bug that skips external-root detection.
- `tests/host_m4`: unit tests for `AF_UNIX` `STREAM`/`DGRAM`/`SEQPACKET`, `SCM_RIGHTS` cycle GC, and `NETLINK_ROUTE` message encoding.
- Cross-compiled `tests/m4/m4_suite.c` (`test_unix_sockets`, `test_loopback`) plus stock `ifconfig lo0`, `route`, `syslogd`, `devd`, and `sockstat` on all 3 ISAs.

## 7. Non-Goals

- External Ethernet NIC (`virtio-net`), full TCP/IPv4/IPv6 stack, DHCP, and `BPF` (Milestone M5).
