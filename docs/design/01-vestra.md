# 01 Vestra discipline and static safety

**Purpose.** Define how VestraBSD is written in **Vestra** (`../../lang/Vestra/SPEC.md`): the toolchain and build configuration, how kernel state and invariants become compiler-enforced types and capabilities, how the four unsafe capabilities are isolated and audited, and which build checks enforce every rule.

## Toolchain

| | Choice |
|---|---|
| Implementation language | Vestra (`SPEC.md` + `PRIMER.md`), compiled by `vestrac` (Swift 6 + LLVM 23 backend) |
| Targets | Custom `[[target]]` definitions in `packages/platform/Vestra.toml`: `vestrabsd-amd64` (base `x86_64-freestanding`), `vestrabsd-arm64` (base `aarch64-freestanding`, `cpu = "armv8.2-a"`), `vestrabsd-riscv64` (base `riscv64-freestanding`) |
| Whole-kernel build settings | `[build] nofp = true` (`SPEC.md` §12.3): bans floating-point and vector registers across the entire kernel image, including `memcpy` and generic `==` |
| Assembly & C ABI oracle | Clang 23 + `ld.lld` used strictly for L1 `.S` assembly objects (`objects = [...]`), linking `loader.efi`-compatible ELF64 kernels (`linker-script`), FreeBSD C ABI layout oracle extraction, and host fuzzing harnesses |
| Package graph | Closed `Vestra.toml` packages — every `.vst` file explicitly listed, no globs, no build scripts, no dependency cycles (`SPEC.md` §13.2) |
| Front door | `./vb`, coordinating `vestrac check --all-targets`, `vestrac audit`, `vestrac build`, ABI generation, probes, and QEMU oracle runs |

## Tiers

| Tier | Where | Rules |
|---|---|---|
| **kernel** | All packages linked into `/boot/kernel/kernel` and native modules | Freestanding Vestra with `[build] nofp = true`, bounded stacks checked by `vestrac audit --stack`, no ambient heap allocator, explicit `@panic_handler` (`@nopanic`), no dynamic runtime |
| **lib** | Pure Vestra algorithms, parsers, formats, and concurrent state machines (`packages/lib/*`, `packages/machine/`, algorithmic cores of `core/` and `services/`) | Kernel rules PLUS `forbid RawMemory, Mmio, Asm, Extern` and zero target-ISA dependencies (`Store[T]` protocol abstraction where needed): compiles both into the bare-metal kernel AND natively on the host for unit tests, fuzzers, and model checking |
| **host** | `./vb`, ABI/syscall generators, stateless model checker (`check/`), host test runners | Hosted Vestra (with minimal shims only where blocked by open Linux host `vestrac` items, tracked in [retrospectives](../retrospectives/README.md)) |

## State is a type in Vestra

Where ModernBSD approximates ownership and capability rules with C23 wrapper structs and Clang `-Wthread-safety` macros, Vestra enforces them directly in the language and VIL/MIR verifiers:

| Need | Vestra Form | Enforcement (`SPEC.md`) |
|---|---|---|
| A value in one of several states | Algebraic `enum` with typed payloads; raw-value `enum Foo: UInt32` for hardware/ABI constants | Exhaustive `match` is mandatory (§6.2); `E.from(raw:)` validates untrusted integers |
| Distinct address spaces and IDs | Single-field `struct` newtypes (`PhysAddr`, `KernVAddr`, `UserVAddr`, `BusAddr`, `BlockId`, `LeaseId`) with `private` fields where unforgeable | No implicit conversions; `as` cannot forge structs with `private` fields (§4.2, §6.1) |
| Single-owner handles & packets | `unique struct` (move-only, never `Trivial`, never `Copyable`) | Affine `sink` move + flow-sensitive use-after-move rejection (§5.2, §5.7) |
| Must-retire resources (DMA loans, power holds, fences, bios, lock guards) | `linear struct` (or `linear nonescaping struct`) | Must be consumed on **every** non-panicking path (`return`, `break`, `throw`, `try` error edges); no implicit drop; works cleanly in `[N]Linear?` tables via `take()`/`put()`/`replace()` and `for x in sink table` (§5.5) |
| Scoped hardware views & slices | `Span[T]`, `MutSpan[T]`, `Str`, and user-defined `nonescaping struct` (`LiveRegs`, `Arena`) with `@bounded` and `@disjoint` | Views cannot outlive or disturb their source; writable views are exclusive; no `'a` lifetime annotations (§5.3, §5.4) |
| Absence | `Optional[T]` (`T?`); `Ptr[T]?` is guaranteed 1 machine word (`0 == nil`) | No `null` anywhere (§9) |
| Checked & trapping arithmetic | `+`, `-`, `*`, `/`, `%`, shifts, `.to[T]()`, and `@bits(N)` stores **trap in all profiles** (debug and release). Explicit `&+`, `&-`, `&*`, `.addingChecked`, `.dividingChecked`, `.toChecked` | Identical semantics in debug and release; zero silent overflow UB (§4.1, §6.3, §9.1) |
| Safe edge byte parsing | `bytes.loadAs[Header](at: offset)` and `Str.from(utf8: bytes)` | Zero `RawMemory`, no alignment fault, returns `Optional` (§4.2, §4.4) |
| Locks, contexts, power, auth | `using` capability rows + lexical `with` blocks + `capability struct` (cannot live in `static`/`const`) | Compile-time proof of context (`Sleepable`, `IrqCtx`, `EpochCtx`, `FenceSignalCtx`, `BootPhase`) and authority (`AuthToken`); `@without(Cap)` guarantees whole-call absence (§8.1–§8.5) |
| Runtime-discovered device isolation | Rank-2 generative branding (`nonescaping linear [Brand](Device[Brand]) -> Unit`) | Device A's `Queue[Brand]` cannot be submitted to Device B (`Brand2`) — zero runtime cost (§7.4) |
| Compile-time layout & invariants | `comptime { assert(...) }`, `Type.of(T)` reflection, `where` const predicates, `comptime if cfg.arch == ...` | Runs on every instantiation; every `@when` / `comptime if` branch is type-checked (§10) |
| Critical non-trapping paths | `@nopanic` on `@panic_handler`, critical thermal shutdown, and IRQ fast paths | Statically rejects any trap, `panic`, or non-`@nopanic` call/drop (§9.1) |

```vestra
module core.power

public enum IslandState {
    case off
    case rising(step: UInt8)
    case on(holders: UInt32)
    case falling(step: UInt8)
    case failed(step: UInt8, err: Errno)
    case pinned(holder: LeaseId)
}
```

### When not to wrap a type

- Plain counts, sizes, and priorities use `Int`, `UInt32`, or `UInt64` with explicit range checks (`comptime` bounds where constant).
- Cross-object locking invariants spanning multiple distinct lock instances cannot be proved by a single type rule; enforce them with lock ranks (WITNESS-style debug checker) and stateless model checking ([14](14-verification.md)).
- Layouts fixed by FreeBSD's ABI or hardware use `@repr(C)` / `@repr(packed)` / `@bits(N)` pinned by `comptime { assert(...) }` against the Clang 23 FreeBSD C ABI oracle ([13](13-contract.md)).
- Because Vestra forbids storing `nonescaping` views in heap containers (`SPEC.md` §16), long-lived kernel tables store strongly typed indices or `unique`/`linear` handles rather than views.

## Polymorphism and dispatch

Vestra provides three explicit dispatch forms with transparent cost models (`SPEC.md` §7.3):

| Form | Cost | Use for | Example |
|---|---|---|---|
| Closed `enum` + exhaustive `match` | Direct branch | Compile-time-known finite sets | Per-ISA fault decode, VM object backing, island states |
| Generic `[T: Protocol]` or `some Protocol` | Monomorphized, zero overhead | Hot-path abstractions, host-vs-kernel `Store[T]` | Page-table geometry, allocator specialization, `lib/` tables |
| `dyn Protocol` (or protocol capability in `using`) | 2-word borrowed existential view (pointer + witness table), zero allocation | Open sets, driver/filesystem/actuator/MAC ops tables | `DriverOps`, `FsOps`, `GeomOps`, `Actuator`, `MacPolicy` |

Closed modules and `@sealed protocol` / `@sealed struct` prevent external packages from injecting rogue conformances (closing Sky1 bypass A8).

## Errors and allocation

- Every fallible kernel function declares `throws(Errno)` (or an error set `throws(Errno | ...)`), which is sugar for `Result[T, E]` with zero stack unwinding (`SPEC.md` §9). A `Result` can never be silently discarded (`§7.1`).
- Out of memory is always a recoverable `Errno.nomem` error, never a panic.
- Allocation functions explicitly declare sleepability in their `using` row:
  - `func allocWait[T](...) using Sleepable throws(Errno) -> ...` (may block; compile error from IRQ, spinlock, epoch, or fence-signalling contexts).
  - `func allocNoWait[T](...) throws(Errno) -> ...` (non-sleeping; usable in any context).
- `panic` is strictly for broken kernel invariants (never untrusted input from userland, disks, networks, or firmware) and invokes the single `@panic_handler @nopanic` routine.

## Ownership, `RawCell`, and static tables

- **Single ownership & moves:** Values are affine by default; implicit copy applies only to `Trivial` types of canonical 64-bit size ≤ 64 bytes (`SPEC.md` §5.2). Larger `Trivial` buffers require explicit `copy`, eliminating silent multi-kilobyte `memcpy`s.
- **Deterministic cleanup:** `deinit` runs in reverse declaration order at scope exit (never shortened early), and `defer { ... }` handles ad-hoc cleanup on every return and `try` error path (`SPEC.md` §5.5).
- **Shared objects:** Reference-counted kernel objects (`Vnode`, `Proc`, `Cred`, `Buffer`) use an audited `foundation` intrusive `Arc`/`RefCount` built over `Atomic[UInt32]`.
- **Interior mutability in `static` tables:** Plain mutable `static` globals do not exist (`SPEC.md` §4.3). Fixed-address kernel tables live in `static` bindings whose type is `Shareable` (such as `SpinLock[Table]` wrapping `RawCell[Table]` with an audited `@asserted extension ...: Shareable`). Per `SPEC.md` §4.3, `RawCell` inside a `static` may hold `linear` values (such as active `DmaLoan` or `PowerHold` slots) while the lock guarantees exclusive access and prevents views from escaping the critical section.

## The unsafe boundary (`forbid` + `vestrac audit`)

Vestra replaces a single `unsafe` keyword (and C23's manual `raw-boundary.tsv` grepping) with four compiler-enforced capabilities (`SPEC.md` §8.4, §12.1):

| Capability | Gates |
|---|---|
| `RawMemory` | `Ptr`/`MutPtr` load/store/offset/cast/`fromAddress`, `Span.raw`/`MutSpan.raw`, union reads, `@asserted Sendable`/`Shareable` |
| `Mmio` | `volatileLoad`, `volatileStore` |
| `Asm` | Inline `asm`, module-level `asm`, `@naked`, `@cpu` |
| `Extern` | `@extern` calls/declarations, `asFunction`, linkage attributes (`@section`, `@symbol`, `@weak`, `@visibility`, `@panic_handler`) |

- **Zero-unsafe packages (`forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` in `Vestra.toml`):** `packages/lib/*`, `packages/machine/`, `packages/drivers/`, `packages/services/`, and non-ABI `packages/contract/{syscall,sysctl,devfs}/`. The compiler rejects any discharge, any `using` row naming them, and any `[using C]` instantiation carrying them.
- **Allowed audited packages:** `packages/foundation/`, `packages/arch/`, named low-level modules of `packages/core/`, and `packages/contract/abi/`.
- **Mandatory `// Safety:` comments + baseline diff:** Every `with RawMemory` / `with Mmio` / `with Asm` / `with Extern` discharge requires a `// Safety:` comment checked by `vestrac`, and `./vb check` diffs `vestrac audit --unsafe --asm --linkage` output against `unsafe-audit.tsv` so no new unsafe block slips in silently.

## Hardware access, memory ordering, and stacks

- **MMIO:** `volatileLoad` / `volatileStore` live exclusively inside `packages/foundation/src/mmio.vst` (and L1 `arch`). Drivers never have `Mmio` or `RawMemory`; they access typed register descriptors strictly through a `nonescaping struct LiveRegs` ([04](04-power.md), [08](08-drivers.md)).
- **No floating point:** `[build] nofp = true` enforces `-fp-armv8,-neon` / `-sse,-mmx,-x87,+soft-float` across the entire kernel image (`SPEC.md` §12.3).
- **Atomics:** Compiler-known `Atomic[T]` follows the C++20 memory model (`SPEC.md` §12.2) with compile-time checks against invalid `(op, MemoryOrder)` pairs. Any ordering weaker than `.seqCst` carries a comment explaining the synchronization pairing and is checked under the weak-memory model checker ([14](14-verification.md)). Device barriers live in audited L1 HAL helpers using `volatile` `asm` blocks.
- **Stack exhaustion & probing:** `vestrac` emits inline stack probes (`probe-stack=inline-asm`, `SPEC.md` §9.1) against per-thread 16 KiB kernel stack guard pages, and `vestrac audit --stack` verifies worst-case stack depths on non-recursive call chains.
- **Zeroed padding on ABI copyout:** L6 builds outgoing FreeBSD ABI structs inside a zero-initialized `AbiZero[T]` helper (`foundation`) before invoking `arch.uaccess.copyOut`, ensuring padding bytes never leak kernel memory.

## Locks and execution contexts

Context safety is enforced natively by Vestra's `using` rows and `capability struct` rules (`SPEC.md` §8.1–§8.5) — no external static analyzer needed:

- **Context capabilities:** `Sleepable`, `IrqCtx`, `EpochCtx`, `PinnedCtx`, `MaskedCtx`, `FenceSignalCtx`, and `BootPhase` are `capability struct`s with `private` fields so only their defining core module can mint them, and Vestra statically prevents storing any `capability struct` in a `static` or `const` (`§8.3`).
- **Disjoint contexts:** `@interrupt` functions have an empty row and may discharge only `RawMemory`/`Mmio`/`Asm` (`§8.2`), so they can never call a `using Sleepable` function. Entering a spinlock (`SpinLock.withLock`), epoch section (`Epoch.enter`), or fence-signalling section (`Fence.withSignalCtx`) takes a `nonescaping` closure whose row does **not** include `Sleepable` (and critical routines declare `@without(Sleepable)`).
- **Lock rank table:** Every lock carries a compile-time or debug-checked rank verified in ascending order (WITNESS-equivalent) to catch deadlocks across distinct lock instances ([05](05-execution.md)).

## Build checks

Every rule above is enforced automatically by `./vb check`, `./vb probe`, and `./vb build`:

| Check | Enforces | Where |
|---|---|---|
| `vestrac check --all-targets` | Full type, ownership, `linear`, `nonescaping`, capability, `@nopanic`, `@without`, and multi-ISA `@when` checking | `./vb check` |
| Positive & negative Vestra compiler probes | Verifies `vestrac` catches all 18 Sky1 hazards (E01–E18), all 11 bypasses (A1–A11), plus `BootPhase`, `PowerHold`/`LiveRegs`, `Sleepable`/`IrqCtx`, and `forbid` | `tests/probes/` (`./vb probe`) |
| `Vestra.toml` package DAG & closed modules | Strict downward layer dependencies; no undeclared `.vst` files; no foreign module hijacking | `vestrac` + `./vb check` |
| `vestrac audit --unsafe --asm --linkage --stack` | Zero unsafe capabilities in L2/L4/L5/lib/non-ABI L6; exact baseline match against `unsafe-audit.tsv`; bounded kernel stacks | `./vb check` |
| Assembly audit | `.S` files live only in `packages/arch/<isa>/` with justification headers; L1 `asm` blocks reviewed via `--asm` | `./vb check` |
| Linked ELF check | No host libc symbols, no soft-float helpers, no `.init_array` global constructors, W^X `PT_LOAD`, `--orphan-handling=error` | `./vb build` |
| `comptime` ABI layout assertions | `Type.of(T).size`, `.alignment`, and `.field(...).offset` pinned against Clang 23 FreeBSD C ABI oracle on all 3 ISAs | `packages/contract/abi/` (`./vb abi --check`) |

## Text and formatting

Kernel logging uses bounded stack buffers (`std.text.FixedText[N]` / `std.fmt` or `foundation.log` `@nopanic` formatters) with zero dynamic allocation. Paths and strings from userland travel as `Span[UInt8]` byte slices and become `Str` only after `Str.from(utf8:)` validation (`SPEC.md` §4.4).
