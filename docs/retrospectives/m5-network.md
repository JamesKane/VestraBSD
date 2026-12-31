# Milestone M5 Retrospective: Network

- **Date:** 2026-12-30
- **Vestra commit:** **`7629b93542b8`** (`vestrac 0.5.0-phase5`, release build — includes `frame-lifetimes`, `large-frames`, `in-place-constants`, `rank2-forward`)
- **Host environment(s):** Fedora Linux 45 `x86_64` (Swift 6.3.1 via swiftly, LLVM/Clang 23.1.8, LLD 23.1.8, QEMU 11.1.3)
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (4-CPU SMP booting unmodified stock FreeBSD 16.0-CURRENT disk images — swapping ONLY `/boot/kernel/kernel` — via stock `loader.efi`, passing `./vb nettest` Stage 1 oracle parity + forced `vtnet0` unbind `ledger_rem=0` + Stage 2 dual-VM VestraBSD <-> stock FreeBSD 16 impaired TCP under 5% loss & 5% reordering in both directions, plus full M0–M4 regression parity across all 3 ISAs)
- **VestraBSD packages built:** 30 kernel packages (+2 new zero-unsafe L2 libraries in M5: `packages/lib/netparse` and `packages/lib/tcp`), zero-unsafe stateless model checker (`check/`, 18 clean models / 25 planted bugs caught), and 6 native host unit + fuzz test suites (`host_foundation`, `host_m1`, `host_m2`, `host_m3`, `host_m4`, `host_m5`) — **58,267 lines of pure Vestra in kernel+check (+10,447 LOC in M5; 60,999 LOC total `.vst` including host tests & probes), 0 `.S` assembly files**
- **`vestrac audit` summary:** `unsafe-audit.tsv` locked across all 3 ISAs at **151 entries — ZERO (+0) new unsafe discharges across all of M5!** **43,256 LOC (74.2% of the entire kernel + model checker, up from 66.4% in M4)** compiles under strict `forbid RawMemory, Mmio, Asm, Extern` across all 26 forbidden packages; **1,790** cumulative compiler invocations logged via `VESTRAC_LOG` (+397 runs in M5), **1 MIR verifier ICE** (`BUG-M5-01`, cleanly worked around via `VB-WORKAROUND-08`), **0 miscompilations**.

---

## 1. What Went Well

M5 built a complete, dual-stack IPv4/IPv6 + RFC 9293 TCP (integer-only NewReno & CUBIC) + UDP + ICMPv4/v6 + ARP/NDP+SLAAC + verified classic BPF VM + clonable `/dev/bpf` + `virtio-net` networking stack and FreeBSD 16 control-plane projection (`SIOC*`, `BIOC*`, `NET_RT_*`, `AF_NETLINK`, `AF_ROUTE`, `sysctl`) — **entirely at zero unsafe** (0 new entries in `unsafe-audit.tsv`, 0 `.S` files):

- **Layer 2 `packages/lib/netparse`** (`netparse.vst`, `bpf.vst` — 1,426 LOC, `forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`): Ethernet II/802.1Q, ARP, IPv4, ICMPv4, IPv6, ICMPv6/NDP/SLAAC/EUI-64, UDP, TCP (MSS/WScale/SACK/Timestamps), odd-length RFC 1071 checksums, and a verified classic BPF validator + VM. Host-fuzzed with 100,000 malformed frames.
- **Layer 2 `packages/lib/tcp`** (`tcp.vst` — 1,400 LOC, `forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`): RFC 9293 11-state TCP state machine, integer-only NewReno & CUBIC (with integer cube root `icbrt`, zero floating point), 64 KiB send/receive rings, 16-slot OOO reassembly + SACK, Nagle/`TCP_NODELAY`, delayed ACK, Karn/Jacobson RTO, zero-window persist probes. Host-verified over simulated 5% loss + 5% reordering for 256 KiB on both CUBIC and NewReno.
- **Layer 4 `packages/drivers/bus/src/{net,virtio_net}.vst`** (823 LOC, `forbid RawMemory, Mmio, Asm, Extern`): modern Virtio 1.0 PCI NIC (`vtnet0`, 32 RX + 32 TX coherent DMA rings, MSI-X with INTx fallback on `arm64`/`riscv64`, dedicated `vtnet-rx` worker thread, L3 Lease 10-step ending + `linear struct GateToken`).
- **Layer 5 `packages/services/net/src/{packet,bpf,netstack,transport,socket}.vst`** (4,579 LOC new + Netlink/PF_ROUTE upgrade, `forbid RawMemory, Mmio, Asm, Extern`): affine `unique struct Packet` slab pool, clonable `/dev/bpf` with 8-byte-aligned FreeBSD `bpf_hdr`, instance-based `struct NetStack`, async `lo0-rx` worker queue, longest-prefix FIB, ARP/NDP caches with pending `Packet` queues, dual-stack TCP/UDP/RAW transport, and RFC 4443 ICMPv6 Port Unreachable `SO_ERROR` delivery.
- **Layer 6 `packages/contract/syscall/src/m5_net_ops.vst`** (985 LOC, `forbid RawMemory, Mmio, Asm, Extern`): full `BIOC*`, `SIOC*`, `CTL_NET PF_ROUTE` (`NET_RT_IFLIST`, 176-byte `NET_RT_IFLISTL`, `NET_RT_DUMP`, `NET_RT_FLAGS`), `kern.ipc.mbstat`, `net.inet.tcp.cc.algorithm`, and `net.vestrabsd.vtnet_unbind`.

Specific Vestra wins in M5:

1. **Zero new unsafe discharges (+0 entries in `unsafe-audit.tsv`) across ~9.6k LOC of networking code:**
   Zero-unsafe share rose from **66.4% (31,770 / 47,820 LOC)** in M4 to **74.2% (43,256 / 58,267 LOC)** in M5. Even the `virtio-net` PCI driver (`virtio_net.vst`) needed zero `RawMemory` or `Mmio` discharges by building directly on M3's `core.dma` + `foundation.mmio.LiveRegs` + `core.lease` abstractions.
2. **`unique struct Packet` eliminated mbuf double-free and leak classes by construction:**
   Modeling network buffers as affine `unique struct Packet` with automatic `deinit` and explicit `sink func intoSlot() -> UInt32` / `sink func release()` meant every error path, ARP/NDP pending-queue eviction, and `lo0-rx` handoff had compiler-checked single ownership.
3. **Static `Sleepable` + lock-rank discipline beat stock FreeBSD 16 on `riscv64`:**
   During Stage 1 oracle comparison on `riscv64`, stock FreeBSD 16's `if_vtnet.c` emitted 986 lines of WITNESS lock-order-reversal warnings (`uma_zalloc_debug: zone "malloc-16" with non-sleepable lock vtnet0 held`) during `dhclient`. VestraBSD's `virtio_net.vst` — statically constrained by `using exec_sched.Sleepable` and `RANK_NET_*` lock ranks — ran with **zero** lock-order violations on all 3 ISAs.
4. **Compiler fixes from M2–M4 paid off immediately in M5:**
   With `0bf3033` (`frame-lifetimes`), `8575da9` (`large-frames`), `ffbf3d7` (`in-place-constants`), and `32d9a3e` (`rank2-forward`) all landed, we wrote ~9.6k LOC of idiomatic networking code using `T.empty()` initializers and zero `@inline(.never)` annotations. Switching `./vb check` to check DAG roots kept full 3-ISA checks + audits under ~30 seconds even at 61k LOC.
5. **Dual-VM interoperability under impairment on all 3 ISAs:**
   Pure-Vestra `[build] nofp = true` TCP (CUBIC and NewReno) exchanged 128 KiB streams bidirectionally with stock FreeBSD 16 `GENERIC` across an impaired L2 bridge (5% drop + 5% 45 ms reorder) with exact hash verification on `amd64`, `arm64`, and `riscv64`.

---

## 2. Compiler Bugs & Codegen Issues Hit (Fedora / Freestanding)

M5 encountered **1 new compiler bug** (a MIR verifier ICE triggered when combining `unique struct` + `Optional` + `do { try ... } catch _ { nil }` inside a `while` loop) and **0 miscompilations**:

| ID | Host / Target | Phase | Summary | Minimal Repro | Workaround | Upstream Status |
|---|---|---|---|---|---|---|
| `BUG-M5-01` | Fedora `x86_64` / All 3 ISAs | MIR verifier (`MIR rule 10`) | Returning `Optional[unique struct]` from a `do { try ... } catch _ { nil }` expression inside a `while` loop and consuming it in `if let x = sink opt { ... }` triggers ICE: `internal error: MIR rule 10 in ...: _102 is read after its storage has ended` | See minimal repro below | `VB-WORKAROUND-08`: extracted `allocWirePktSlot` in [transport.vst](../../packages/services/net/src/transport.vst) returning `UInt32` (`do { let pkt = try ...; pkt.intoSlot() } catch _ { 0 }`) instead of `Optional[Packet]` | New — filed in M5 |

### Minimal Repro for `BUG-M5-01`

```vestra
module repro_mir_rule10

struct Err {}

unique struct Packet {
    var slot: UInt32
    deinit { let _ = self.slot }
    sink func intoSlot() -> UInt32 {
        let Packet(slot: s) = self
        s
    }
}

func makePkt(_ fail: Bool) throws(Err) -> Packet {
    if fail { throw Err() }
    Packet(slot: 7)
}

public func trigger(_ n: Int) -> UInt32 {
    var sum: UInt32 = 0
    var i: Int = 0
    while i < n {
        let pktOpt: Packet? = do {
            try makePkt(i == 2)
        } catch _ {
            nil
        }
        if let pkt = sink pktOpt {
            sum = sum &+ pkt.intoSlot()
        }
        i = i &+ 1
    }
    sum
}
```

**Observed error:**
```
internal error: MIR rule 10 in _Vsvc_net.transport.materializeTcpBatchLocked: _102 is read after its storage has ended
```
**Expected:** `pktOpt` storage stays live through the `if let pkt = sink pktOpt` consumption on every loop iteration without triggering MIR rule 10.

---

## 3. Language Friction & Ergonomics

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| `ERG-M5-01` | §7.4 | `packages/services/net/src/netstack.vst` | Brace blocks `{ ... }` in expression position always parse as closures (`() -> T`), not immediately-evaluated scope blocks, so bounding a `unique` handle's lifetime mid-function (`let n: Int = { let pkt = pktFromSlot(s); pktCopyOut(pkt, ...) }`) fails with `cannot assign value of type closure @nofp () -> Int to expected type Int` | Low–Medium (workaround: call `pkt.release()` explicitly or extract a helper) | Document clearly in `PRIMER.md` (`do { ... }` vs `{ ... }`), or consider `do { ... }` block expressions for non-throwing lexical scopes |
| `ERG-M5-02` | §5.4 | `packages/lib/netparse/src/netparse.vst` | Functions taking read-only `Span[UInt8]` (e.g. `inetCksumPseudo4`) cannot be called directly on a `MutSpan[UInt8]` without duplicating helper overloads (`inetCksumPseudo4Mut`) or adding `.asSpan()` conversion | Medium (duplicated 4 checksum helpers in `netparse.vst`) | Provide zero-cost `MutSpan[T].span() -> Span[T]` (reborrowing as immutable `Span`) in the standard prelude |
| `ERG-M5-03` | §6.1, §11 | Kernel-wide (`core`, `services`) | Carried over (`ERG-M4-03`): imported `comptime` `Int` constants (`[pkg.MAX_N]T`) still cannot be used as fixed-size array lengths, requiring manual literal synchronization across packages (e.g. `maps.MAX_MAP_ENTRIES` bumped to `256` in M5 for `arm64` `pkg` shared-library mappings) | Medium–High | Allow imported `comptime` `Int` constants in fixed-size array types `[pkg.N]T` |
| `ERG-M5-04` | §11 | Workspace-wide (`30` packages) | Carried over (`ERG-M4-01`): `vestrac check` + `vestrac audit` parses and checks the DAG twice (~29s total); symbolic `[v; N]` repeat literals and combined `--audit` output would halve edit-check latency | Low–Medium | Symbolic `[v; N]` comptime representation + optional `--audit` flag on `vestrac check` |

---

## 4. Active Workarounds Tracking Table

| Workaround ID | Linked Bug | Location | Description | Removal Condition |
|---|---|---|---|---|
| `VB-WORKAROUND-08` | `BUG-M5-01` | [transport.vst](../../packages/services/net/src/transport.vst) (`allocWirePktSlot`) | Converts `Packet` to `UInt32` slot inside `do { try ... } catch _ { 0 }` helper instead of returning `Packet?` inside a `while` loop | Remove once `BUG-M5-01` (MIR rule 10 on `Optional[unique struct]` in loops) is fixed |

*(All M0–M4 workarounds `VB-WORKAROUND-01` through `VB-WORKAROUND-07` were already removed before M5 started.)*

---

## 5. Verification Summary

| Gate / Suite | Result | Notes |
|---|---|---|
| `./vb check` (`30` packages, 3 ISAs) | **PASS** | `unsafe-audit.tsv` exact match (**151** entries, **+0** in M5; **74.2%** zero-unsafe, **0** `.S` files) |
| `./vb abi --check` (3 ISAs) | **PASS** | 377 headers, 98 errnos, 494 syscalls, 507 ioctls |
| `./vb probe` | **PASS** | 12/12 positive & negative capability/linearity/brand probes |
| `tests/host_{foundation,m1,m2,m3,m4,m5}` | **PASS** | Including `host_m5`: netparse + BPF VM + TCP NewReno/CUBIC 256 KiB over 5% loss+reorder + 100k fuzz |
| `check/` stateless model checker | **PASS** | **18/18** clean models passed, **25/25** planted bugs caught (+3 M5 models: `net-if-unbind`, `net-arp-ndp-queue`, `net-tcp-teardown-gate`) |
| `tests/test_dump.py` & `tests/test_build_checks.py` | **PASS** | Crash dump decoder OK; 9/9 negative build-check gates caught |
| `./vb nettest amd64 arm64 riscv64` Stage 1 | **PASS (3/3 ISAs)** | 100% oracle parity (`dhclient`, SLAAC, `ping`, `ping6`, `netstat -rn`, `arp -an`, `ndp -an`, `fetch`, `pkg bootstrap`/`install`, `vbhello`, `tcpdump`, `m5_net_suite`, unmodified FreeBSD `/usr/tests` `socket_afinet` & `udp6`) + forced `vtnet0` unbind (`ledger_rem=0`) |
| `./vb nettest amd64 arm64 riscv64` Stage 2 | **PASS (3/3 ISAs)** | Dual-VM VestraBSD <-> stock FreeBSD 16 128 KiB bidirectional TCP (CUBIC & NewReno) under 5% loss + 5% reordering |
| `./vb boot`, `./vb disktest`, `./vb multiuser` (3 ISAs) | **PASS (3/3 ISAs)** | Full M1–M4 regressions green |

---

## 6. Prioritized Recommendations for the Vestra Team

1. **P1 (`BUG-M5-01`):** Fix MIR rule 10 lifetime tracking for `Optional[unique struct]` produced by `do { try ... } catch _ { nil }` inside loops (allows deleting `VB-WORKAROUND-08`).
2. **P1 (`ERG-M5-03` / `ERG-M4-03`):** Allow imported `comptime` `Int` constants in fixed-size array types `[pkg.N]T` to eliminate table-size drift bugs across packages.
3. **P2 (`ERG-M5-02`):** Add `MutSpan[T].span() -> Span[T]` immutable reborrow in the standard prelude so zero-unsafe parsers/checksums don't need duplicate `MutSpan` overloads.
4. **P2 (`ERG-M5-04` / `ERG-M4-01`):** Represent uniform `[v; N]` repeat literals symbolically in comptime/MIR and allow `vestrac check --audit` in a single pass.
