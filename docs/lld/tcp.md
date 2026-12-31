# LLD: `tcp` — Zero-Unsafe RFC 9293 TCP State Machine (`packages/lib/tcp`)

- **Milestone:** M5 (Network)
- **Triggers:** C (Concurrency), P (Structural port)
- **Layers:** L2 pure library (`packages/lib/tcp`), L5 transport (`packages/services/net`: `svc_net.transport`)
- **Zero-unsafe guarantee:** `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` across both packages (0 entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Implements a clean, deterministic, RFC 9293-compliant TCP protocol engine in pure zero-unsafe Vestra (`packages/lib/tcp`) with pluggable integer-only congestion control (`NewReno` and `CUBIC`), full window scaling, timestamps/PAWS, SACK + out-of-order reassembly, Nagle/`TCP_NODELAY`, delayed ACK, Karn/Jacobson RTO, zero-window probing, and gate-and-drain socket teardown.

## 2. Vestra Types & Algebraic State Machine

```vestra
// packages/lib/tcp/src/tcp.vst
module tcplib
forbid RawMemory, Mmio, Asm, Extern

public enum TcpState: UInt8 {
    case closed      = 0
    case listen      = 1
    case synSent     = 2
    case synReceived = 3
    case established = 4
    case finWait1    = 5
    case finWait2    = 6
    case closeWait   = 7
    case closing     = 8
    case lastAck     = 9
    case timeWait    = 10
}

public enum TcpCcAlgo: UInt8 {
    case cubic   = 0   // default (matches FreeBSD 14+/16)
    case newreno = 1
}

public struct TcpCcState {
    public var algo: TcpCcAlgo
    public var cwnd: UInt32
    public var ssthresh: UInt32
    public var wMax: UInt32
    public var epochStartMs: UInt64
    public var originPoint: UInt32
    public var kMs: UInt32
    public var tcpEst: UInt32
    public var dupAcks: UInt32
    public var inRecovery: Bool
    public var recoverSeq: UInt32
}
```

### Pluggable Congestion Control (Integer-Only, `@nofp`)
- **`NewReno` (RFC 6582)**:
  - Slow start (`cwnd < ssthresh`): `cwnd += min(acked, mss)`.
  - Congestion avoidance: `cwnd += max(1, (mss * mss) / cwnd)`.
  - Fast recovery on 3 duplicate ACKs: `ssthresh = max(flight / 2, 2 * mss)`, `cwnd = ssthresh + 3 * mss`, retransmit `sndUna`.
  - RTO timeout: `ssthresh = max(flight / 2, 2 * mss)`, `cwnd = mss`.
- **`CUBIC` (RFC 9438 fixed-point integer — zero floating point)**:
  - `beta = 0.7` (`7 / 10`), `C = 0.4` (`4 / 10`), integer cube root `isqrt3` computing `K` in milliseconds from `wMax * (1 - beta) / C`, concave/convex cubic window growth `W_cubic(t)` plus TCP-friendly floor `W_est(t)`.
  - Selectable globally via `sysctl net.inet.tcp.cc.algorithm` (`cubic` | `newreno`) and per-socket via `setsockopt(IPPROTO_TCP, TCP_CONGESTION, ...)`.

## 3. Wire Features & Buffers

- **Options**:
  - MSS negotiation (default 1460 for IPv4, 1440 for IPv6, clamped to peer MSS).
  - RFC 7323 Window Scaling (default shift 4 -> up to 1 MiB advertised window, matching ring buffer capacity).
  - RFC 7323 Timestamps (`TSval`/`TSecr` for RTT sampling and PAWS check).
  - RFC 2018 SACK-Permitted + up to 4 SACK blocks advertised on out-of-order receipt, plus SACK-assisted fast retransmit on the sender.
- **Send buffer & Retransmit**:
  - 64 KiB circular send buffer (`sndUna`, `sndNxt`, `sndMax`, `sndWnd`), Nagle + `TCP_NODELAY`, delayed ACK (40 ms or every 2nd segment), 3-dup-ACK fast retransmit, Karn/Jacobson SRTT/RTTVAR RTO (`min 200 ms`, `max 60 s`, exponential backoff, max 12 retries), and zero-window persist timer.
- **Receive buffer & Out-of-Order Reassembly**:
  - 64 KiB circular receive buffer + 16-slot OOO reassembly ring (each storing sequence range + payload) sorted by sequence number, automatically coalescing contiguous runs into the receive ring and computing exact SACK blocks for gaps.
- **Teardown**:
  - Clean half-close (`SHUT_WR` queues `FIN` after draining pending send buffer), `RST` on invalid/aborted segments, `TIME_WAIT` (2*MSL shortened to 5 s in QEMU/reusable on newer timestamp), and gate-and-drain PCB removal so RX and timers never UAF a closing socket.

## 4. Pure Callback Architecture (`packages/lib/tcp`)

`packages/lib/tcp` has **zero** dependency on `core`, `drivers`, or `services` (only `foundation` and `netparse`). Every protocol entry point outputs segments into a caller-provided `TcpEmitBatch` (fixed stack/heap batch of emitted segment descriptors + payloads) with explicit `nowMs: UInt64`:
- `tcpInitClient`, `tcpInitServer`
- `tcpConnect(conn, nowMs, batch)`
- `tcpAcceptSyn(synHdr, nowMs, child, batch)`
- `tcpInput(conn, segHdr, payload, payloadLen, nowMs, batch)`
- `tcpSend(conn, data, len, nowMs, batch)`
- `tcpRecv(conn, dst, cap, peek)`
- `tcpShutdownWr(conn, nowMs, batch)`
- `tcpAbort(conn, batch)`
- `tcpTick(conn, nowMs, batch)` (10 ms periodic kernel timer driving RTO, delayed ACK, persist probe, and `TIME_WAIT`).

Using an explicit `TcpEmitBatch` instead of nested callbacks cleanly guarantees:
1. No re-entrant locking (caller holds PCB lock while calling `tcplib`, collects `TcpEmitBatch`, drops PCB lock, then calls `netstack.netSendIp4`/`netSendIp6`).
2. Zero closure-capture / rank-2 overhead on hot paths.
3. Identical execution in the VestraBSD kernel and in `tests/host_m5`.

## 5. Lock Ordering & Gate-and-Drain Teardown

- PCB table lock (`RANK_NET_PCB = 17`) < Socket lock (`RANK_SOCKET = 18`) < `NetStack` lock (`RANK_NET_STACK = 31`).
- Every TCP PCB has an explicit `closing: Bool` flag and `activeUsers: UInt32` gate count protected by `RANK_NET_PCB`:
  - RX delivery and the 10 ms TCP timer thread look up a PCB under `RANK_NET_PCB`, increment `activeUsers` only if `!closing`, drop `RANK_NET_PCB`, process under `RANK_SOCKET`, emit segments after dropping `RANK_SOCKET`, and decrement `activeUsers` (waking a draining closer when it hits 0).
  - `tcpSockClose` marks `closing = true` under `RANK_NET_PCB`, waits until `activeUsers == 0`, and only then frees the PCB slot.

## 6. Verification Plan

- **`tests/host_m5`**: RFC 9293 handshake/FIN/RST transitions, simultaneous close, half-close, zero-window probe, SACK recovery, and 1 MiB transfer over a simulated impaired link with **5% random packet loss + 5% packet reordering** on BOTH `NewReno` and `CUBIC` verifying exact byte-for-byte parity.
- **`check/` Model 18 (`net-tcp-teardown-gate`)**: concurrent `close()` vs RX segment arrival + timer tick with gate-and-drain; verifies 0 UAF and catches a planted bug that frees the PCB without draining `activeUsers`.
- **Dual-VM live differential test (`./vb nettest`)**: VestraBSD <-> stock FreeBSD 16 GENERIC over the offline impaired L2 bridge (5% packet loss + 5% reordering) in both directions across `amd64`, `arm64`, and `riscv64`.

## 7. Non-Goals (M5)

- TCP MD5 signature option (RFC 2385), MPTCP, BBR/RACK pluggable stacks, and kTLS offload (deferred to Track C).
