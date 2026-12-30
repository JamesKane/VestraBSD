# Measured FreeBSD Contract

What FreeBSD's base-system programs ask of the kernel from boot through multi-user login and `pkg install`, recorded from stock FreeBSD `GENERIC` at `.freebsd-revision` (`4ae5cb639ea4`). See [13 The FreeBSD contract](../design/13-contract.md).

## Provenance

- The full three-ISA baselines (`amd64/`, `arm64/`, `riscv64/`) were recorded from stock FreeBSD `GENERIC` at `4ae5cb639ea4` using DTrace (`contract.d`), imported from sibling project `../ModernBSD` / `../KaneBSD` (BSD-2-Clause, same owner, same pinned FreeBSD commit).
- `./vb measure [--local] [isa...]` implements the live DTrace measurement harness (`tests/measure/`) for re-running or refreshing measurements whenever `.freebsd-revision` moves.

## Lists (per ISA)

Each line is `<name>\t<comma-separated programs>`.

| File | Contents |
|---|---|
| `syscall.txt` | System calls invoked |
| `error.txt` | System calls returning positive `errno` |
| `operation.txt` | Multiplexed call selectors (`fcntl`, `_umtx_op`, `sysarch`, `procctl`, `socket`, `mmap` flags, `setsockopt`) |
| `sysctl.txt`, `sysctl-write.txt` | `sysctl` OIDs read and written |
| `sysctl-missing.txt` | `sysctl` names probed that stock also returns `ENOENT` for |
| `ioctl.txt`, `ioctl-failed.txt` | `ioctl` command numbers (hex) that succeeded / failed |
| `device.txt` | `/dev` nodes opened |
| `mount.txt`, `module.txt` | Filesystem types mounted and modules requested by name |
