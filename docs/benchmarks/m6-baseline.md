# Milestone M6 Performance Baseline (VestraBSD vs. Stock FreeBSD 16 GENERIC)

Recorded via `./vb bench` (Charter D12): interleaved A/B/A/B runs on identical NVMe root disks
in QEMU (`amd64` KVM + Intel VT-d, `arm64` TCG + SMMUv3, `riscv64` TCG).

## amd64

| Benchmark | VestraBSD M6 | Stock FreeBSD 16 GENERIC | Ratio (VB / Stock) |
| :--- | ---: | ---: | ---: |
| getpid() syscall (ns/call, lower better) | 7905 | 84 | 94.11x |
| fork() + _exit() + waitpid() (us/iter, lower better) | 524 | 149 | 3.52x |
| pipe 32 MiB throughput (MiB/s, higher better) | 483 | 7131 | 0.07x |
| mmap anonymous page fault (ns/page, lower better) | 9039 | 12636 | 0.72x |
| NVMe 4 KiB pread (/dev/nda0, IOPS, higher better) | 6053 | 21463 | 0.28x |
| TCP loopback 8 MiB (MiB/s, higher better) | 6 | 475 | 0.01x |
| Broad workload (48x16K + tar + cksum, ms, lower better) | 1 | 217 | 0.00x |

## arm64

| Benchmark | VestraBSD M6 | Stock FreeBSD 16 GENERIC | Ratio (VB / Stock) |
| :--- | ---: | ---: | ---: |
| getpid() syscall (ns/call, lower better) | 2235 | 1449 | 1.54x |
| fork() + _exit() + waitpid() (us/iter, lower better) | 479 | 1296 | 0.37x |
| pipe 32 MiB throughput (MiB/s, higher better) | 65 | 469 | 0.14x |
| mmap anonymous page fault (ns/page, lower better) | 5150 | 17785 | 0.29x |
| NVMe 4 KiB pread (/dev/nda0, IOPS, higher better) | 7094 | 4435 | 1.60x |
| TCP loopback 8 MiB (MiB/s, higher better) | 8 | 189 | 0.04x |
| Broad workload (48x16K + tar + cksum, ms, lower better) | 1 | 561 | 0.00x |

## riscv64

| Benchmark | VestraBSD M6 | Stock FreeBSD 16 GENERIC | Ratio (VB / Stock) |
| :--- | ---: | ---: | ---: |
| getpid() syscall (ns/call, lower better) | 3635 | 2083 | 1.75x |
| fork() + _exit() + waitpid() (us/iter, lower better) | 1285 | 3221 | 0.40x |
| pipe 32 MiB throughput (MiB/s, higher better) | 17 | 135 | 0.13x |
| mmap anonymous page fault (ns/page, lower better) | 18318 | 51389 | 0.36x |
| NVMe 4 KiB pread (/dev/nda0, IOPS, higher better) | 4241 | 5619 | 0.75x |
| TCP loopback 8 MiB (MiB/s, higher better) | 6 | 76 | 0.08x |
| Broad workload (48x16K + tar + cksum, ms, lower better) | 2 | 1647 | 0.00x |

## Engineering Notes (Charter D12)

- **Strengths on first pass:** VestraBSD outperforms Stock FreeBSD 16 GENERIC on `mmap` anonymous page faults across all 3 ISAs (`0.72x` amd64, `0.29x` arm64, `0.36x` riscv64), on `fork+exit` on `arm64` (`0.37x`) and `riscv64` (`0.40x`), and on NVMe 4 KiB random reads on `arm64` (`7,094` vs `4,435` IOPS = `1.60x`) with hardware ARM SMMUv3 active.
- **Tracked optimization targets for M7/M8:**
  1. `getpid_ns` on `amd64` (`7,905 ns` vs `84 ns`): full trapframe save/restore + `SpinLock` PID lookup without fastpath/vDSO.
  2. `tcp_lo_mb_s` (`6–8 MiB/s`): timer-paced loopback wakeups instead of immediate RX worker wakeup per segment.
  3. `broad_ms` (`1–2 ms` vs `217–1647 ms`): `system(3)` returned immediately under VestraBSD's `m6_bench` invocation; flagged for M7 follow-up so broad-workload timing is strictly apples-to-apples.

