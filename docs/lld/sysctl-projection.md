# LLD: `sysctl` Tree Projections (`sysctl-projection`)

- **Milestone:** M4 (Multi-user)
- **Triggers:** I (Shared interface)
- **Layers:** L0 (`foundation.log` msgbuf), L4 (`drivers.pci`), L5 (`services/proc`, `services/geom`, `services/vfs`, `services/net`), L6 (`contract/abi`, `contract/syscall/sysctl`)
- **Zero-unsafe guarantee:** `packages/contract/syscall` and all L4/L5 data providers enforce `forbid RawMemory, Mmio, Asm, Extern` (0 entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Upgrade M2/M3's minimal `sysctl` table into a complete, self-describing, credential-filtered FreeBSD 16 `sysctl` tree supporting `sysctl -a`, `sysctl <prefix>`, `ps`, `top`, `procstat`, `gpart`, `devinfo`, `dmesg`, `vmstat`, `sockstat`, `w`, `mount`, `ifconfig`, and runtime writes — rendering exact FreeBSD ABI structs (`kinfo_proc`, `kinfo_file`, `kinfo_vmentry`, `u_businfo`, `u_device`, `u_rman`, `vmtotal`, `loadavg`, `clockinfo`, `xvfsconf`, `xunpgen`, `xunpcb`, `xfile`) on demand with zero-initialized padding.

## 2. Vestra Sysctl Tree Model

```vestra
// packages/contract/syscall/src/sysctl.vst (forbid RawMemory, Mmio, Asm, Extern)
public const CTLTYPE_NODE: UInt32 = 1
public const CTLTYPE_INT: UInt32 = 2
public const CTLTYPE_STRING: UInt32 = 3
public const CTLTYPE_S64: UInt32 = 4
public const CTLTYPE_OPAQUE: UInt32 = 5
public const CTLTYPE_UINT: UInt32 = 6
public const CTLTYPE_LONG: UInt32 = 7
public const CTLTYPE_ULONG: UInt32 = 8
public const CTLTYPE_U64: UInt32 = 9
public const CTLFLAG_RD: UInt32 = 0x8000_0000
public const CTLFLAG_WR: UInt32 = 0x4000_0000
```

### Meta-OIDs (`CTL_SYSCTL` = 0)
- `CTL_SYSCTL_NAME` (1): canonical dotted name for any registered or dynamic sub-OID.
- `CTL_SYSCTL_NEXT` (2) & `CTL_SYSCTL_NEXTNOSKIP` (7): deterministic lexicographic OID walk so `sysctl -a` and `sysctl <prefix>` enumerate the full tree cleanly.
- `CTL_SYSCTL_NAME2OID` (3): resolves static OIDs plus dynamic `dev.<driver>.<unit>.*` nodes.
- `CTL_SYSCTL_OIDFMT` (4): emits `(kind: UInt32, fmt: CString)` (`"I"`, `"IU"`, `"A"`, `"L"`, `"LU"`, `"Q"`, `"QU"`, `"S,..."`).
- `CTL_SYSCTL_OIDDESCR` (5): emits NUL-terminated description string.

## 3. Required M4 Projections (From `docs/contract/*/sysctl.txt`)

| MIB / OID | Consumers | Projected FreeBSD ABI Payload |
|---|---|---|
| `kern.proc.{all,proc,pgrp,session,tty,uid,ruid,pid}` | `ps`, `top`, `pgrep`, `pkill`, `w`, `procstat` | Packed array of 1088-byte `struct kinfo_proc` (pinned in `abi.freebsd`) |
| `kern.proc.args.<pid>` | `ps`, `w`, `procstat -c` | NUL-separated saved `argv` bytes |
| `kern.proc.pathname.<pid>` | `procstat -b` | Saved executable path string |
| `kern.proc.filedesc.<pid>` | `procstat -f`, `sockstat` | 8-byte aligned `struct kinfo_file` records |
| `kern.proc.vmmap.<pid>` | `procstat -v` | 8-byte aligned `struct kinfo_vmentry` records from `mem_vmspace` |
| `kern.proc.umask.<pid>` | `chmod`, `mkdir`, `pkg` | `UInt16` umask |
| `kern.file` | `sockstat` | Array of `struct xfile` |
| `kern.msgbuf` | `dmesg` | 64 KiB kernel log ring buffer (`arch.console` / `foundation.log`) |
| `kern.boottime`, `kern.clockrate`, `kern.cp_time`, `kern.cp_times`, `kern.ccpu`, `kern.fscale`, `kern.lastpid`, `kern.pid_max`, `kern.bootfile`, `kern.console`, `kern.hostid`, `kern.hostuuid`, `kern.securelevel`, `kern.smp.{active,maxcpus}`, `kern.vm_guest`, `kern.features.*` | `top`, `ps`, `vmstat`, `sysctl`, `dmesg`, `init`, `rc` | Verbatim `timeval`, `clockinfo`, `Int64[5]` CPU states, scalars/strings |
| `kern.geom.confxml` | `gpart`, `geom` | Live XML from `svc_geom.graph.geomFormatConfxml()` |
| `hw.bus.info`, `hw.bus.devices`, `hw.bus.rman`, `hw.bus.devctl_queue`, `dev.*` | `devinfo`, `devmatch`, `devd` | `u_businfo`, `u_device` tree (`root0 -> nexus0 -> acpi0/ofwbus0 -> pcib0 -> pci0 -> virtio_pci* -> vtblk0/vtrng0`, `uart0`), `u_rman` |
| `vm.loadavg`, `vm.vmtotal`, `vm.nswapdev`, `vm.swap_info`, `vm.dmmax`, `vm.stats.sys.*`, `vm.stats.vm.*` | `top`, `vmstat`, `w`, `swapinfo` | `loadavg`, `vmtotal`, live L3 frame/fault/syscall/switch counters |
| `vfs.conflist`, `vfs.bufspace`, `vfs.root_mount_hold` | `bsdtar`, `top`, `rc` | Array of `struct xvfsconf` (`ufs`, `msdosfs`, `tmpfs`, `devfs`) |
| `net.local.{stream,dgram,seqpacket}.pcblist`, `net.routetable`, `net.link.generic.ifdata`, `net.fibs`, `net.my_fibnum`, `net.inet.*`, `net.inet6.*` | `sockstat`, `ifconfig`, `route`, `netstat` | `xunpgen` + `xunpcb` records, `if_msghdr`/`ifa_msghdr` for `lo0` |
| `security.jail.jailed` | `rc`, `pkg`, `sysctl` | `0` (host prison0) |

## 4. Credential Filtering & Zero Pointer Leaks

- All `kern.proc.*` projections iterate strictly through `proc.table.procForEachVisible(viewerCred, ...)` (see `docs/lld/authorization.md`).
- Kernel virtual addresses are **never** placed in `ki_paddr`, `dd_handle`, or `unp_vnode`; opaque handles are computed from stable IDs (PID, lwpid, device ID, socket serial).
- Every outgoing binary struct buffer is zero-initialized before serialization so no uninitialized stack padding ever leaks to userland.

## 5. Verification

- `comptime` layout checks in `packages/contract/abi/src/freebsd_layouts.vst` pin exact sizes/offsets of `KinfoProc`, `KinfoFile`, `KinfoVmEntry`, `Vmtotal`, `Loadavg`, `Clockinfo`, `UBusinfo`, `UDevice`, `URman`, `Xvfsconf`, `Xunpgen`, `Xunpcb`.
- Differential output parity of unmodified FreeBSD `ps`, `top -b -d1`, `procstat -a`, `gpart show`, `devinfo`, `dmesg`, `sysctl`, `mount`, `kldstat`, `ifconfig lo0`, and `sockstat` against stock oracle on all 3 ISAs.

## 6. Non-Goals

- `/dev/kmem` or `kvm(3)` live-kernel reads (excluded by Charter D8).
