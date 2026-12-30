# Milestone M4 Retrospective: Multi-user

- **Date:** 2026-12-30
- **Vestra commit:** **`941ec0b`** (`vestrac 0.5.0-phase5`, release build)
- **Host environment(s):** Fedora Linux 45 `x86_64` (Swift 6.3.1 via swiftly, LLVM/Clang 23.1.8, LLD 23.1.8, QEMU 11.1.3)
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (4-CPU SMP booting **unmodified stock FreeBSD 16.0-CURRENT disk images** — swapping ONLY `/boot/kernel/kernel` — via stock `loader.efi` to real `login:`, PAM `root` login, base inspection utilities, `/vb/m4_suite`, unmodified FreeBSD `/usr/tests` pipe binaries, and clean `halt -p` passing stock `fsck_ffs -f -n` with 100% oracle parity on all 3 ISAs)
- **VestraBSD packages built:** 28 kernel packages (+3 new zero-unsafe packages in M4: `packages/lib/auth`, `packages/services/event`, `packages/services/net`), zero-unsafe stateless model checker (`check/`, 15 clean models / 22 planted bugs caught), and 5 native host unit + fuzz test suites (`host_foundation`, `host_m1`, `host_m2`, `host_m3`, `host_m4`) — **47,820 lines of pure Vestra in kernel+check (+10,216 LOC in M4; 50,137 LOC total `.vst` including host tests & probes), 0 `.S` assembly files**
- **`vestrac audit` summary:** `unsafe-audit.tsv` locked across all 3 ISAs — **0** unsafe/asm/linkage discharges in all **31,770 LOC (66.4% of the entire kernel + model checker!)** across all 24 forbidden packages (`platform`, `abi`, all 12 `lib/*` packages including `lib/auth`, `machine`, `drivers/bus`, all 7 `services/*` packages including `services/event` and `services/net`, `contract/syscall`, and `check/`); **1,393** cumulative compiler invocations logged via `VESTRAC_LOG` (+419 runs in M4), **0 compiler crashes / ICEs**, **0 miscompilations**.

---

## 1. What Went Well

M4 took VestraBSD from a single-user static `/rescue/sh` kernel to booting an **unmodified stock FreeBSD 16.0-CURRENT multi-user installation** (`/sbin/init` -> `/etc/rc` -> `devd` / `syslogd` / `getty` on `ttyv0..7` + `ttyu0` -> real `login:` -> PAM `root` login -> `/bin/sh`) across `amd64`, `arm64`, and `riscv64` in 4-CPU SMP QEMU. Every major new multi-user subsystem landed at **0 unsafe**:

- **Layer 2 `packages/lib/auth`** (`Cred`, `AuthAction`, `AuthToken`, `authorize()`, `credCanSee()` — 100% zero-unsafe, host-tested and shared with kernel)
- **Layer 5 `packages/services/event`** (`kqueue`/`kqueuex`/`kevent` with all 7 filters `EVFILT_{READ,WRITE,VNODE,PROC,SIGNAL,TIMER,USER}`, FreeBSD 16 `inotify`, `/dev/devctl`, unified `poll`/`select`/`ppoll`/`pselect` readiness)
- **Layer 5 `packages/services/net`** (full `AF_UNIX` `STREAM`/`DGRAM`/`SEQPACKET`, `LOCAL_PEERCRED`, `SCM_RIGHTS` + `SCM_CREDS`, mark-and-sweep cycle GC for unreachable `SCM_RIGHTS` cycles, `lo0` loopback + `AF_INET` `DGRAM` + `SIOC*` ioctls, boot `AF_NETLINK` `NETLINK_ROUTE` / `AF_ROUTE`, and POSIX/SysV IPC)
- **Layer 5 `packages/services/proc/src/umtx.vst`** (two-step arm-before-load `_umtx_op` engine supporting `libthr` mutexes/condvars/rwlocks/semaphores/robust-lists with zero page faults under spinlock, backed by 3-ISA fault-recovering `vb_arch_cas_user32` and full FPU/SIMD context switch)
- **Layer 5 `packages/services/vfs/src/{pty,tty,pipe}.vst`** (clonable `/dev/pts/N` PTYs, job control / `SIGTSTP`/`SIGTTIN`/`SIGTTOU`/`SIGHUP`, `revoke(2)`, and FreeBSD bidirectional pipes with unique per-end `st_ino`)
- **Layer 6 `packages/contract/syscall/src/{sysctl,m4_ops}.vst`** (complete FreeBSD 16 `kinfo_proc`, `kinfo_file`, `kinfo_vmentry`, `xfile`, `xunpcb`/`xunpgen`, `xinpgen`, `u_device`, `xvfsconf`, `vmtotal`, `loadavg`, `clockinfo`, `kern.geom.confxml`, `kern.msgbuf`, Capsicum + `pdfork`/`pdgetpid`/`pdkill` supporting stock `libcasper`/`sockstat`)

Specific Vestra wins in M4:

1. **Zero-unsafe share rose to 66.4% (31,770 / 47,820 LOC) with 0 `.S` files across 50k+ LOC:**
   Every single M4 service (`event`, `net`, `auth`, `pty`, `umtx`, `m4_ops`, `sysctl`) compiled under `forbid RawMemory, Mmio, Asm, Extern`. Only minimal L1/L3 primitives (`vb_arch_cas_user32`, `vb_arch_fpu_{save,restore}`, and per-thread FPU save buffers) required audited `Asm`/`Extern`/`RawMemory`.
2. **Vestra caught real ABI, exhaustiveness, encapsulation, and cross-ISA bugs directly:**
   - `[comptime-assert] xucred size mismatch`: caught an initial struct-padding mistake in `@repr(C) struct Xucred` (88 bytes) at compile time before booting.
   - `[non-exhaustive]` on `enum PartType`: caught missing `.freebsdZfs` and `.msdos` cases when rendering GPT partition types into `kern.geom.confxml` for `gpart show`.
   - `[closed-module]`: refused `tests/host_m4` reaching into `packages/services/proc/src/auth.vst`, driving clean extraction of `packages/lib/auth` as a standalone Layer 2 zero-unsafe library.
   - **Checked integer cast `.to[Int]()` caught a real RISC-V LP64 sign-extension bug on first boot:** On `riscv64`, FreeBSD's `close_range(lo, ~0u, 0)` sign-extends `~0u` (`UINT_MAX`) to `0xffff_ffff_ffff_ffff` in `a1`, which panicked `a1.to[Int]()` at `dispatch.vst:581` instead of silently misinterpreting bounds! That prompted an audit converting all 97 untrusted syscall register `a0..a7` `Int` conversions in `dispatch.vst` to `.toWrapping[Int]()` + explicit range checks.
3. **Sharp contrast between zero-unsafe arrays and `with RawMemory` pointer indexing:**
   The single memory-corruption bug encountered in M4 happened in Layer 3 `core.page_cache` (inside a `with RawMemory` pointer offset): `gPagers` remained `[512]PagerOps` after `MAX_VM_OBJS` was bumped to `4096`, causing an OOB read of `pagerPageOut` on `halt -p`. Meanwhile, across all **31,770 LOC** of zero-unsafe L2/L4/L5/L6 arrays (`forbid RawMemory`), we had **zero** out-of-bounds memory corruptions. Replacing raw pointer indexing in `core/` static tables with bounded `SpinLock[Table]` / `MutSpan` indexing is a clear safety win.
4. **Zero-unsafe `check/` model checker scaled to 15 clean models / 22 planted bugs (100% caught):**
   M4's three new models (`KqueueRegistrationCloseModel`, `UmtxWaitWakeRequeueModel`, `UnixScmRightsGcModel`) verified lock-order-safe knote detach on close, arm-before-load umtx wakeup invariants, and mark-and-sweep cycle GC for `SCM_RIGHTS` in pure zero-unsafe Vestra before running on QEMU.
5. **100% compiler stability at 50k+ LOC:**
   Across **1,393** cumulative `vestrac` invocations (+419 in M4) targeting 3 freestanding ISAs + Linux host, `vestrac` (`941ec0b`) hit **0 ICEs** and **0 miscompilations**.

---

## 2. Compiler Bugs & Codegen Issues Hit (Fedora / Freestanding)

**Highlight:** M4 hit **zero new compiler bugs**, **zero ICEs**, and **zero miscompilations** across 50,137 LOC and 28 packages. Two carried-over items from M2/M3 remain open upstream:

| ID | Host / Target | Phase | Summary | Minimal Repro | Workaround | Upstream Status |
|---|---|---|---|---|---|---|
| `BUG-M2-01` | All / All 3 ISAs | Codegen (`VestraLLVM` IR lowering) | Carried over from M2/M3: **No `llvm.lifetime.start`/`end` for lexical-scope locals + no placement-init for `out = T.empty()`**, requiring manual `@inline(.never)` + `reset*(&slot)` helpers to stay under 16 KiB kernel stacks (`llvm-objdump` max M4 frames: `runEarlyBoot` 8192 B, `procForEachVisible` 5888 B, `sysPosixOpenpt` 5624 B, `ptyRelease` 5504 B, `sockForEachUnix` 4632 B) | See M2/M3 retrospectives | In-place `reset*(&slot)` helpers + `@inline(.never)` on heavy handlers (`VB-WORKAROUND-06`) | Open |
| `BUG-M3-01` | All / All 3 ISAs | Sema (rank-2 type checker) | Carried over from M3: **Cannot forward a rank-2 `[Brand]` closure parameter directly to another function expecting an identical rank-2 `[Brand]` closure** | See M3 retrospective | Direct `body(...)` invocation in `core.lease.withBrandedLease` (`VB-WORKAROUND-07`) | Open |

---

## 3. Language Friction & Ergonomics

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| `ERG-M4-01` | §11, §10 | Workspace-wide (`28` packages) | Escalated from `ERG-M3-01`: `vestrac check --all-targets` across 28 packages × 3 ISAs now takes **~160–180 seconds (~3 minutes)** on release `vestrac` (16s in M1 → 50s in M2 → 110s in M3 → ~170s in M4) because dependency packages are re-checked from scratch for every downstream package and large constant `[T; N]` tables (`[4096]VmObject`, `[4096]PagerOps`, `[2048]Vnode`) are expanded element-by-element at comptime | **Critical for M5+** (single biggest developer-velocity bottleneck) | (1) Cache checked dependency package artifacts across workspace `vestrac check`; (2) represent uniform `[v; N]` repeat literals symbolically in comptime/MIR |
| `ERG-M4-02` | §2.3 | `packages/services/net/src/socket.vst`, `m4_ops.vst` | `protocol` is a reserved keyword (`[syntax] 'protocol' is a keyword, so it cannot be a name`), which collides with POSIX/BSD socket parameter names (`socket(domain, type, protocol)`) | Low (rename to `proto` once known) | Document BSD/POSIX keyword collisions (`protocol`, etc.) in `PRIMER.md`; optional backtick-escaped identifiers post-freeze |
| `ERG-M4-03` | §6.1, §11 | `packages/core/src/page_cache.vst` | Static table sizing in `StaticCell[[4096]PagerOps]` cannot reference `const MAX_VM_OBJS` from another module (`[mem_vmobj.MAX_VM_OBJS]PagerOps` is not accepted as an array length), which allowed `gPagers` (`512`) to drift from `mem_vmobj.MAX_VM_OBJS` (`4096`) and caused M4's only memory corruption bug! | Medium–High (real safety footgun when bumping kernel table limits!) | Allow imported `comptime` `Int` constants in fixed-size array types `[pkg.N]T` (and/or `comptime_assert(arr.count == pkg.N)`) |
| `ERG-M4-04` | §13.2 | `packages/services/*`, `tests/host_m4` | Carried over (`ERG-M3-02`): No module import aliasing (`import pkg.mod as alias`), and closed-module enforcement prevents host tests from peeking into private package sources (good discipline, though slightly verbose when splitting shared types into Layer 2 libraries) | Low | Optional `import pkg.mod as alias` post-freeze |

---

## 4. Diagnostics, Stdlib & Tooling Feedback

- **Refusal log (`VESTRAC_LOG` / `./vb retro log`):** **1,393** cumulative runs across M0–M4 (+419 runs in M4), 212 total with errors (including automated negative compiler probe runs). **0 crashes, 0 hangs, 0 ICEs.**
  - High-value compiler catches during M4:
    - `[comptime-assert]` caught `Xucred` struct layout mismatch before booting.
    - `[non-exhaustive]` caught missing `PartType` arms in GEOM XML rendering.
    - `[closed-module]` enforced clean Layer 2 extraction of `packages/lib/auth`.
    - `[forbidden-capability]` enforced zero unsafe across all 3 new M4 packages (`lib/auth`, `services/event`, `services/net`) and enforced `// Safety:` comments on all L1/L3 `with` discharges.
    - `[move-out-of-capture]` caught closure capture issues immediately when refactoring `sysctl.vst`.
- **Check & build performance:**
  - Single-ISA `vestrac build` (compiling all 28 packages into `vestra.o` + `ld.lld` + `CheckLinked`): **~7–8 seconds** on release `vestrac` `941ec0b` — still very fast!
  - Full `./vb check` (`vestrac check --all-targets` × 28 packages + `vestrac audit` × 3 ISAs): **~170 seconds** (nearly 3 minutes, dominated by quadratic dependency re-checking and comptime `[v; N]` expansion).

---

## 5. Active Workarounds Carried Forward

| Workaround ID | Location(s) | Reason | Removal Trigger |
|---|---|---|---|
| `VB-WORKAROUND-05` | `packages/lib/*/Vestra.toml`, `packages/contract/syscall/Vestra.toml` | `ERG-M1-05` / `ERG-M2-05`: single-segment package names | Optional dotted package namespaces in `Vestra.toml` |
| `VB-WORKAROUND-06` | `packages/services/{vfs,geom,fs_ufs,fs_msdos,proc,event,net}`, `packages/contract/syscall` | `BUG-M2-01`: missing `llvm.lifetime.start`/`end` & no placement-init for `out = T.empty()` | Emit `llvm.lifetime.start`/`end` for lexical-scope locals & placement-init in `VestraLLVM` |
| `VB-WORKAROUND-07` | `packages/core/src/lease.vst` (`withBrandedLease`) | `BUG-M3-01`: rank-2 `[Brand]` closure forwarding alpha-equivalence | Fix alpha-equivalence when forwarding rank-2 polymorphic function values |

---

## 6. Prioritized Recommendations for the Vestra Team

### P0 — Compiler bugs / target blockers
- **Zero P0 blockers!** Release `vestrac 941ec0b` compiled **50,137 LOC** across 28 kernel packages, host tests, and 3 freestanding ISAs with **zero ICEs** and **zero miscompilations**, booting unmodified stock FreeBSD 16.0-CURRENT multi-user installations to `login:` and matching the stock oracle 100% on `amd64`, `arm64`, and `riscv64`.

### P1 — High-impact developer velocity, safety & codegen
1. **Workspace-level checked-package caching & symbolic `[v; N]` repeat literals (`ERG-M4-01`):** `./vb check` has grown `16s (M1) → 50s (M2) → 110s (M3) → ~170s (M4)`. With M5 adding `lib/netparse`, `lib/tcp`, `drivers/net`, and TCP/IPv6/BPF services, workspace check caching will save tens of minutes per milestone.
2. **Allow `comptime` constants (including imported `const`) in fixed-size array types `[pkg.N]T` (`ERG-M4-03`):** Would have statically prevented M4's only memory-corruption bug (`gPagers` `[512]` drifting from `mem_vmobj.MAX_VM_OBJS = 4096`).
3. **Emit `llvm.lifetime.start`/`end` for lexical-scope locals + placement-init (`BUG-M2-01`)** and consider a compile-time `[build] max-frame-size` warning for freestanding 16 KiB kernel stacks.
4. **Fix rank-2 `[Brand]` closure forwarding alpha-equivalence (`BUG-M3-01`).**

### P2 — Language / Spec RFD candidates (post-freeze)
1. **Module import aliasing (`import pkg.mod as alias`, `ERG-M3-02`).**
2. **Raw string literals (`r"""..."""`) for `asm` blocks (`ERG-M1-02`).**
3. **Dotted package namespaces (`ERG-M1-05`).**
