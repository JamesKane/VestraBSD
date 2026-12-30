# 14 Verification

**Purpose.** Establish how we prove VestraBSD honours the FreeBSD contract, upholds Vestra's static memory/ownership/capability guarantees, survives hardware/power faults, meets performance budgets against both stock FreeBSD and ModernBSD, and feeds compiler findings back to the Vestra team.

## The oracle

The **oracle** is stock FreeBSD `GENERIC` built from `../freebsd-src` (pinned in `.freebsd-revision`) with its matching userland, booted in QEMU on `amd64`, `arm64`, and `riscv64` with the identical EDK2 firmware, disks, and devices that VestraBSD receives.

- Built cleanly out-of-tree into `build/oracle/` (`../freebsd-src` is never modified).
- Same userland root image runs on stock FreeBSD, ModernBSD (C23), and VestraBSD (Vestra); only `/boot/kernel` changes.
- `./vb oracle <script> [isa]` runs a script on stock; `./vb compare <script> [isa]` runs it on both kernels and diffs transcripts between sentinel markers, failing immediately on panic or divergence.
- Differences fall into three buckets: our bug (fix), deliberate omission (document), or stock FreeBSD bug (record in `../freebsd-bugs` and document whether userland depends on it).

## Testing pyramid

| Layer | What it tests | Where | When |
|---|---|---|---|
| **Vestra compiler probes** | Positive & negative probes proving `vestrac` rejects all 18 Sky1 hazards (E01–E18), all 11 bypasses (A1–A11), `BootPhase` escapes, `PowerHold`/`LiveRegs` misuse, sleeping in `IrqCtx`/`FenceSignalCtx`, leaked `DmaLoan`s, and `forbid` violations | Host (`./vb probe`) | Every `vestrac` update and CI |
| **Build, layer & audit checks** | `vestrac check --all-targets`, `Vestra.toml` DAG, `vestrac audit --unsafe --asm --linkage --stack` diffed against `unsafe-audit.tsv`, `.S` headers, no soft-float/libc/`.init_array`, `--orphan-handling=error`, `comptime` ABI layout assertions | Host (`./vb check`, `./vb build`) | Every build |
| **Host unit tests** | All `packages/lib/*` packages: parsers, formats, maps, signals, scheduler, vnode/lease state machines | Host (`./vb test`) | Every change touching them |
| **Stateless model checking** | Exhaustive thread/IRQ/weak-memory interleaving of concurrent kernel state machines | Host (`check/`) | Every change to concurrent cores |
| **Fuzzing (`libFuzzer` harness over Vestra `@extern("C")` entry)** | All edge parsers (`forbid unsafe`): ACPI/AML, FDT, ELF, tar, UFS, GPT, network headers, EDID, ioctls | Host (saved corpus in `tests/corpus/`) | Continuously |
| **In-kernel self-tests** | Traps, MMU/TLB shootdown, SMP context switch, lock ranks, timers, guard pages & stack probes | QEMU (3 ISAs, 4 CPUs) | Every change touching L1/L3 |
| **Differential call & projection tests** | Per-syscall argument/errno matrices; masked `sysctl`/`ps`/`devinfo`/`gpart`/`ifconfig` diffs; disk & TCP round trips | QEMU (both kernels) | Every L5/L6 change |
| **FreeBSD `/usr/tests` (`kyua`)** | Baseline-matched conformance against stock FreeBSD's own test suite | QEMU (both kernels) | Milestone exits |
| **Fault injection** | Deterministic allocation failure schedules, random kernel preemption, silent devices, random QEMU power cuts | QEMU | Step and milestone exits |
| **Hardware-in-the-loop & three-way benchmarks** | Real power islands, thermal budgets, real drivers, and charter D12 budgets (interleaved: VestraBSD vs ModernBSD vs stock FreeBSD) | Target boards | M6 onward (enforced M7) |
| **Milestone Retrospectives (Charter D17)** | Compiler bugs, workarounds, language ergonomics, diagnostics, and prioritized feedback for the Vestra language team | `docs/retrospectives/` | Every milestone exit |

## Model checking (`check/`)

Key concurrent algorithms (lease gate/ledger, vnode reclaim, power island transitions, epoch reclamation, wait queues/turnstiles, zone per-CPU magazines, socket teardown) are written as pure zero-unsafe `packages/lib/*` state machines parameterized by a small `World` protocol (with array-backed `Store[T]` on the host so state is `Clone` and `Hash`, `SPEC.md` §10).

A stateless model checker in `check/` drives every reachable schedule (including preemptions, interrupts, and weak-memory reorderings relevant to ARM64 and RV64). Every model ships with **planted-bug mutations** (a dropped barrier, swapped unlock/wake, missing state check) that the checker *must* catch to prove the model has teeth. Writing `check/` as ordinary Vestra library code also exercises Vestra Spike S6 (`../../lang/Vestra/docs/03-roadmap.md` §3.5).

## Debug kernel invariants

Debug builds (`--profile debug`) include FreeBSD `INVARIANTS` + `WITNESS` equivalents (while keeping Vestra's consistent overflow/bounds/shift trapping in **both** debug and release builds, `SPEC.md` §9.1):
- Strict runtime lock-rank verification on every lock acquisition.
- Allocation redzones, slab free-poisoning, and 16 KiB stack guard pages with inline stack probing.
- Built-in serial kernel debugger (`ddb`-style) and structured crash dumps with `./vb dump` (charter D8) starting in M1.

## Flake policy

A failure that reproduces only sometimes is a real bug. Logs are preserved in `build/logs/`, the root cause is fixed, and tests are never retried until green or weakened to hide races. If a failure traces to a `vestrac` codegen or optimizer bug, a minimal repro is archived in `tests/repros/` and logged in the active milestone retrospective.
