# Milestone Retrospective: Track C1 & Track C3 (Hierarchical Jails, Per-Jail VNET, `pf(4)`, & Virtual L2/L3 Interfaces)

*Published: 2026-12-31 — Feedback to the Vestra Language Team (Charter D17).*

## Toolchain Snapshot

- **Vestra commit:** `a264ad0` (`main`)
- **Host OS / Arch:** Fedora Linux `x86_64` (`vestrac` built in `--release` mode)
- **Targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (plus host `x86_64-linux` for `tests/host_c`, `check/`, and 16/16 compiler probes)
- **Kernel footprint after C1 & C3:** 102,918 LOC across 44 kernel+`check/` packages + 6 loadable `.ko` modules, 0 `.S` files, **85,064 zero-unsafe LOC (82.7%)**, **0 new unsafe discharges in `unsafe-audit.tsv` across all 3 ISAs** (~7,900+ net new C1/C3 LOC at **100.0% zero-unsafe**)

---

## 1. What Went Well

1. **Unmodified FreeBSD 16 `jail(8)`, `jls(8)`, `jexec(8)`, `ifconfig(8)`, and `pfctl(8)` ran end-to-end against 100% zero-unsafe kernel implementations.**
   - Writing both `packages/lib/jail` (hierarchical prison DAG, monotonic permission narrowing, `children.max`, IPv4/IPv6 confinement) and `packages/lib/pf` (stateful dual-key `wireKey`/`stackKey` engine, NAT/RDR/BINAT + RFC 1624 incremental checksums, longest-prefix CIDR tables with `!negation`, atomic ticketed transactions) in `forbid RawMemory, Mmio, Asm, Extern` Layer 2 packages meant the exact same code powered all 3 kernel ISAs and the 50,000-iteration host fuzz campaign (`tests/host_c`).
   - Implementing the FreeBSD 16 `NETLINK_GENERIC` `"pfctl"` TLV protocol and packed `libnv` binary `DIOCGETSYNCOOKIES` encoder entirely over `Span[UInt8]` / `MutSpan[UInt8]` kept every parser/serializer bounds-checked with zero pointer arithmetic and zero unsafe discharges.
2. **Vestra's checked integer arithmetic caught a real pre-existing M4 `UInt64` overflow bug during `pf` packet-blocking tests.**
   - When stock `pfctl(8)` blocked ICMP echo packets from `10.99.0.3`, `ping -c 1 -t 2` actually timed out for the first time in our QEMU suite and passed a multi-second `timespec` to `parseTimespecTicks()` in `packages/contract/syscall/src/m4_ops.vst`. On a 3.8 GHz TSC, `totalNs * freq` exceeded `UInt64.max`; Vestra trapped immediately at `m4_ops.vst:79` instead of silently wrapping to a bogus deadline, leading directly to the overflow-safe seconds/nanoseconds split.
3. **Vestra's exclusivity checker (`§5.4`) caught a subtle `MutSpan` alias during our kernel stack-diet refactor.**
   - While collapsing duplicate `[1600]UInt8` / `[1586]UInt8` buffers in `drainNeighPendingV` (`packages/services/net/src/netstack.vst`), `vestrac` immediately rejected writing through `fsp` after directly mutating `frame[k]` while `fsp` was still live (`[exclusivity]`), forcing a clean re-borrow after the in-place shift.
4. **Zero compiler bugs or workarounds across ~7,900+ net new LOC and 3 new `check/` concurrency models.**
   - Every feature needed for C1 & C3 (`SpinLock[T]`, `derive(Clone)`, `sink` optional moves, `@inline(.never)` for cold-path stack outlining, `Span`/`MutSpan`, typed `throws(errno.Errno)`, and `forbid RawMemory, Mmio, Asm, Extern`) compiled cleanly across all 3 ISAs without a single compiler ICE or workaround.

---

## 2. Compiler Bugs Found

**None.** Zero compiler ICEs, zero miscompilations, and zero compiler bugs were encountered across Track C1 & C3 (3-ISA kernel builds, 6 `.ko` modules, 16/16 compiler probes, 50,000-iteration `tests/host_c` fuzzing, 37 `check/` models, and 3-ISA QEMU verification).

---

## 3. Language Ergonomics & Spec Feedback

### ERG-C-01 (P1): Kernel stack-frame diagnostics / static stack-budget awareness for fixed-size arrays
- **Context:** VestraBSD runs with a 16 KiB kernel thread stack (`amd64`/`arm64`) and `[build] nofp = true`. Two runtime double-faults (`#DF` guard-page hits) occurred during C1/C3 bring-up due to stack-allocated fixed arrays:
  1. `pfHandleGenl` initially copied `[12]PfTable` (~15.6 KiB) onto the stack before we refactored it to stream one table/state/entry per loop iteration.
  2. In `netstack.vst`, adding a second `[1586]UInt8` buffer in `netSendIp4PacketV` and a cold-path `[1600]UInt8` VLAN buffer in `transmitL2V` pushed the `vnetRxWorker -> processL2FrameV -> netSendIp4PacketV -> transmitL2V` chain past 16 KiB during `./vb nettest amd64`. Outlining cold buffers into `@inline(.never)` helpers and filtering in-place at `ipOff = ETH_HLEN` cut >7 KiB from the hot path.
- **Observation:** Because Vestra encourages value semantics and fixed-size arrays (`[N]T`) in no-alloc kernel code, it is easy to accumulate large frames across mutually exclusive `if`/`else` branches (which LLVM does not always color/overlap when buffers escape into calls) or cold branches that get inlined into hot callers.
- **Suggestion:** A compiler warning flag (e.g., `-Wframe-larger-than=<bytes>`, mirroring clang/gcc `-Wframe-larger-than=`) or a `vestrac audit --stack-limit=<bytes>` check would catch oversized kernel stack frames at compile time instead of via QEMU `#DF` traps.

### ERG-C-02 (P2): `MutSpan[T]` sub-slice helper for in-place packet header/payload framing
- **Context:** When refactoring `netSendIp4PacketV` and `netSendIp6V` to use a single `[1600]UInt8` frame buffer (writing IP at offset `14` and prepending Ethernet at `0..14`), we had to thread an explicit `ipOff: Int` parameter through `pfFilterIp4` / `pfFilterIp6` because `MutSpan[UInt8]` lacks a `.sliceMut(from:to:)` method (previously noted in `ERG-M8-01`).
- **What we did:** Added `ipOff: Int = 0` to `pfFilterIp4` and `pfFilterIp6` in `packages/services/net/src/pf.vst`, which worked cleanly and eliminated the extra 1,586-byte stack copy.

---

## 4. Tracked Workarounds

**None (`0` active workarounds).**

---

## 5. Summary Scorecard

| Metric | Value |
|---|---|
| Compiler ICEs / bugs | 0 / 0 |
| Active compiler workarounds | 0 |
| New unsafe discharges | **0** (`unsafe-audit.tsv` locked at 156 entries across 3 ISAs) |
| Track C1 & C3 new code zero-unsafe ratio | **~7,900+ / ~7,900+ LOC (100.0%)** |
| Whole-kernel zero-unsafe ratio | **85,064 / 102,918 LOC (82.7%)** across 44 packages + `check/` |
| Loadable `.ko` modules audited | **6 / 6** with 0 unsafe discharges in `impl` |
| Compiler probes | **16 / 16 passing** |
| Host fuzz iterations (`tests/host_c`) | 50,000 (0 panics across jail hierarchy, VNET, IP confinement, `pf` filter/state/NAT/RDR/CIDR tables) |
| `check/` concurrency models | **37 / 37 clean, 46 / 46 planted bugs caught** (+3 new models: 35–37) |
| QEMU 3-ISA `./vb ctest` | **PASS** on `amd64`, `arm64`, `riscv64` (stock `jail`/`jls`/`jexec`/`ifconfig`/`ping`/`pfctl` + `c_jail_pf_test`) |
| Cross-subsystem regressions | `./vb nettest amd64` (Stages 1 & 2) & `./vb multiuser amd64` **PASS** |
