# Architecture

*Draft of 2026-12-30.*

VestraBSD shares ModernBSD's exact six-layer architecture and replaces C23 discipline macros and regex checks with Vestra's package DAG, `forbid` capability bans, affine/linear ownership, `nonescaping` views, and compile-time `using`/`with` capability rows.

## The cake

```text
                    unmodified FreeBSD userland
 ═══════════════════════════════════════════════════════════════════════
 L6  CONTRACT     syscalls · sysctl · devfs & ioctl · kqueue ·
                  shared page · routing messages · kld calls         [13]
                  (contract.abi: Extern/RawMemory edge;
                   contract.{syscall,sysctl,devfs}: forbid all 4)
 ───────────────────────────────────────────────────────────────────────
 L5  SERVICES     process &      files &      network      graphics,
                  security       storage                   compute, media
                  [10]           [11]         [12]         [09]
                  (forbid RawMemory, Mmio, Asm, Extern)
 ───────────────────────────────────────────────────────────────────────
 L4  DRIVERS      bus · storage · net · GPU · NPU · display · codec
                  firmware peers  (forbid RawMemory, Mmio, Asm, Extern) [08,09]
                  ┄ ckpi: foreign C modules from source (none yet) ┄ [15]
 ───────────────────────────────────────────────────────────────────────
 L3  CORE         POWER            EXECUTION           MEMORY
                  islands          CPU classes         frames
                  performance      engine queues       address spaces
                  thermal budget   contexts            DMA and coherence
                  [04]             [05]                [06]
                  ┄ leases: who may reach a device, and how it ends ┄ [07]
 ───────────────────────────────────────────────────────────────────────
 L2  MACHINE      one typed graph of blocks, islands, buses, IRQs    [03]
                  built from ACPI | devicetree, plus corrections
                  (forbid RawMemory, Mmio, Asm, Extern)
 ───────────────────────────────────────────────────────────────────────
 L1  ARCH         x86-64      |      ARM64      |      RV64          [02]
                  (RawMemory, Mmio, Asm, Extern; @when(cfg.arch))
 ═══════════════════════════════════════════════════════════════════════
 L0  FIRMWARE     UEFI · loader.efi · ACPI/AML · PSCI/TF-A · SBI · SCMI
     & SILICON    CPU clusters · GPU · NPU · DSP · VPU · display · DMA

 FOUNDATION (used by every layer): types, sync, spans, arenas, logs  [01]
 VERIFICATION (tests every layer): stock FreeBSD as the oracle       [14]
```

Numbers in brackets are the [high-level design documents](../README.md).

## Components

```mermaid
flowchart TB
  user["FreeBSD userland"]
  subgraph L6["L6 Contract"]
    abi["contract.abi (C ABI bridge)"]
    sys["Syscall decode (forbid unsafe)"]
    proj["sysctl and devfs projections (forbid unsafe)"]
  end
  subgraph L5["L5 Services (forbid unsafe)"]
    proc["Process and security"]
    vfs["Files and storage"]
    net["Network"]
    accel["Graphics, compute, media"]
  end
  subgraph L4["L4 Drivers (forbid unsafe)"]
    drv["Device drivers"]
    peer["Firmware peers"]
    ckpi["ckpi and foreign modules"]
  end
  subgraph L3["L3 Core"]
    pow["Power"]
    exec["Execution"]
    mem["Memory"]
    lease["Leases"]
  end
  subgraph L2["L2 Machine (forbid unsafe)"]
    graph1["Machine graph + lib.aml"]
  end
  subgraph L1["L1 Arch"]
    arch["x86-64, ARM64, RV64"]
  end
  fw["Firmware and silicon"]

  user --> abi
  abi --> sys & proj
  sys --> proc & vfs & net & accel
  proj -. "reads state" .-> pow & exec & mem & graph1
  proc --> exec & mem
  vfs --> mem & drv
  net --> drv
  accel --> exec & mem & drv
  drv --> pow & exec & mem & lease
  drv --> peer
  vfs -. "registered protocols" .-> ckpi
  ckpi --> exec & mem
  pow -- "Actuator protocol" --> peer
  exec <-- "energy and capacity" --> pow
  pow & exec & mem & lease --> graph1
  graph1 --> arch
  arch --> fw
  peer --> fw
```

## Rules between layers

1. **Calls go down.** A layer may call anything below it. An upward call happens only through a `protocol` (or immutable table of `fn` pointers / `dyn Protocol` view) defined by the lower layer. Power, for example, defines `protocol Actuator`, and the SCMI peer in L4 implements and registers it.
2. **The Vestra package DAG enforces it.** Each box is one or more closed Vestra packages (`Vestra.toml`). A package may import **only** packages explicitly listed in its `[dependencies]`, and Vestra forbids dependency cycles and transitive imports (`SPEC.md` §13.2). Every source file must be explicitly named in `[modules]`, and modules are closed (`SPEC.md` §6.1) — no external file can declare itself part of a lower-layer module to reach `internal` members.
3. **Unsafe capabilities live only in L0 (`foundation`), L1 (`arch`), audited primitives of L3 (`core`), and L6's ABI edge (`contract.abi`).** Every package in L2 (`machine`), L4 (`drivers`), L5 (`services`), `lib/*`, and non-ABI L6 (`contract.syscall`, `contract.sysctl`, `contract.devfs`) sets `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` in its `Vestra.toml`. In a forbidden package, the compiler rejects discharging any of the four capabilities, requesting them in a `using` row, receiving them via a `[using C]` row parameter, writing `@asserted` `Sendable`/`Shareable` conformances, or declaring `@extern`/`@naked`/`asm`/`@section` items (`SPEC.md` §8.4). Every allowed discharge carries a mandatory `// Safety:` comment and is checked against `unsafe-audit.tsv` via `vestrac audit --unsafe --asm --linkage`. The sole L4 exception is `ckpi`, which is not built unless a foreign C module is explicitly accepted ([15](design/15-modules.md)).
4. **Assembly lives only in L1 (`arch/`).** Both `.S` objects (linked via `objects = [...]` in the kernel image manifest) and L1 module-level `asm` / `@naked` functions state in their header comments why ordinary Vestra cannot express them (boot entry, trap vectors, context switch, fault-fixup user copy).
5. **Only L6 knows FreeBSD's binary formats.** Core and service structures never carry fields that exist only for `sysctl` or `ioctl`. L6 renders `kinfo_proc`, `xvnode`, `dev.*`, and routing messages from live internal state.
6. **Only L2 knows firmware's description language.** No driver or service imports ACPI, AML, or devicetree packages.
7. **Board names appear only in L2.** Drivers see typed capabilities, register descriptors, graph edges, and quirk flags.

## Five ideas that shape everything

**Everything that computes is an engine.** A CPU cluster, a Mali GPU, and a Zhouyi NPU have different queues but share four graph edges: a power island, a performance domain, a memory view, and a thermal group. One vocabulary lets one policy divide a heat budget across all of them. ([05](design/05-execution.md))

**Power is a precondition, not a callback.** FreeBSD has separate frameworks for clocks, regulators, and resets, and drivers invoke them by hand. Here, acquiring power returns a **`linear struct PowerHold`** (or enters a scoped `withPower` callback), which mints a **`nonescaping struct LiveRegs`** bounded by the hold (`@bounded(by: hold)`). Because `LiveRegs` cannot outlive `PowerHold`, and `PowerHold` is `linear` and cannot be dropped unretired, touching an unpowered register or leaking a power hold is a Vestra compile error. ([04](design/04-power.md))

**Every ending is designed.** A driver instance owns one `Lease` (optionally branded with rank-2 `[Brand]` so Device A's queues and rings cannot be submitted to Device B). Every resource reaching the device (registers, IRQs, timers, work items, DMA loans, `/dev` nodes) is recorded in its ledger. Active DMA mappings are **`linear struct DmaLoan`** values that must be retired before their buffers return. Detach, unplug, a hung device, and descriptor revocation all execute one ten-step ending sequence, written once. ([07](design/07-lifetimes.md))

**The machine is a graph, resolved before drivers start.** FreeBSD attaches a device tree in hand-tuned passes (`BUS_PASS_*`). Here ACPI or devicetree bytes (`Span[UInt8]`) are parsed by zero-unsafe `lib/` code (`forbid RawMemory, Mmio, Asm, Extern`) into flat tables, corrected by board data, cycle-checked, and frozen before drivers run. Drivers start concurrently as their input edges become ready. ([03](design/03-machine-graph.md))

**FreeBSD compatibility is a projection.** `devinfo` shows a single-parent tree (`nvme0`), and `sysctl` exposes thousands of fields. Internally there is no such tree and no display-only state; L6 projects FreeBSD's ABI cleanly from real state, with every boundary struct layout pinned by `comptime` reflection against the FreeBSD C ABI oracle. ([13](design/13-contract.md))

## Walk-throughs

### A program reads a file from an NVMe disk

1. L6 decodes `read(2)`: validates Capsicum rights via typed `fdLookup(fd, requiring: Rights.READ)`, wraps the user range into a checked `UserMutSpan` (never raw `MutPtr`), or returns the exact FreeBSD `Errno`.
2. L5 resolves the vnode and checks the page cache. On a miss, the filesystem maps file offsets to disk blocks and creates a `linear struct BioRequest`.
3. The request traverses the storage graph (partition → disk) to the NVMe driver in L4 (`forbid RawMemory, Mmio, Asm, Extern`).
4. The driver acquires power on its controller's island (`withPower(lease, { live => ... })` or `let hold = try Power.hold(lease)` under `using Sleepable`), obtaining a `nonescaping struct LiveRegs` tied to the hold. Only through `LiveRegs` can it touch typed register descriptors.
5. L3 memory maps the request buffer into the controller's device view (through the IOMMU if present), yielding a `linear struct DmaLoan` with typed `DmaDir`. The driver writes the submission queue entry and rings the typed write-only doorbell register `NVME_DOORBELL`.
6. The interrupt handler (running with `using IrqCtx` — no `Sleepable` in its row — and a borrowed `LiveRegs`) completes the request, retiring the `DmaLoan` and consuming the `BioRequest`. Pages become valid, the thread wakes, and L6 copies out through the single audited `arch.uaccess.copyOut` routine.
7. After the queue is idle past the break-even delay, the last `PowerHold` is released (`sink func release()`) and the island powers down.

### The SoC gets hot

1. A thermal sensor crosses its passive trip point.
2. L3 Power recomputes the thermal group's wattage budget and divides it across CPU clusters, GPU, and NPU by active demand and policy weight.
3. Each performance domain receives a new ceiling; CPU placement immediately observes reduced cluster capacity.
4. On a critical trip, the thermal path initiates emergency shutdown directly (`@nopanic @without(Alloc)`) without waiting on drivers.

### Booting

UEFI starts `loader.efi` → loader reads `/boot/loader.conf`, loads `/boot/kernel/kernel` and preloaded modules, exits boot services, and jumps to L1 with FreeBSD's metadata pointer → L1 establishes boot stack, per-CPU state, and early console, and mints `capability struct BootPhase` inside `with BootPhase = BootPhase.enter() { ... }` → `bootInfoParse` validates metadata once → L3 brings up early frames, page tables, and direct map → L2 parses ACPI/DT into the machine graph and applies corrections → L1/L3 start interrupt controllers, timers, scheduler, and power (inheriting firmware-enabled islands) → secondary CPUs boot → `with BootPhase` ends (making every `using BootPhase` init routine permanently unreachable!) → L4 drivers start concurrently as graph inputs appear → L5 mounts root → L6 starts `init` as PID 1.

## Source layout

```text
VestraBSD/
├── packages/
│   ├── platform/       target definitions (vestrabsd-{amd64,arm64,riscv64}), ISA baselines
│   ├── foundation/     L0: strong types, spans, arenas, sync, intrusive lists, log, runtime glue
│   ├── arch/           L1: amd64, arm64, riscv64 Vestra + minimal .S behind arch.* modules
│   ├── machine/        L2: machine graph, ACPI/FDT wiring, board corrections (forbid unsafe)
│   ├── core/           L3: power, exec, mem, lease (audited unsafe primitives only where needed)
│   ├── drivers/        L4: bus, block, net, gpu, npu, media, display, peer (forbid unsafe)
│   ├── services/       L5: process, security, vfs, fs-*, geom, net, accel (forbid unsafe)
│   ├── contract/       L6: contract.abi (C ABI bridge + verbatim headers), syscall, sysctl, devfs, kld
│   ├── ckpi/           L4: foreign C module adapter (empty until a foreign module is accepted)
│   ├── lib/            pure Vestra packages (forbid unsafe) compiled for both kernel and host tests/fuzzers
│   └── image/          links one freestanding ELF64 kernel per ISA (amd64, arm64, riscv64)
├── configs/            reference kernel configuration: GENERIC minus published omissions
├── tests/              Vestra compiler probes (Sky1 + kernel idioms), host tests, fuzzers, oracle scripts
├── check/              stateless model checker for concurrent kernel state machines
├── tools/              ./vb front-door CLI, ABI/syscall generator, oracle harness
├── ld/                 linker scripts per ISA for loader.efi compatibility (ET_EXEC, PT_DYNAMIC, W^X)
├── docs/
│   ├── charter.md
│   ├── architecture.md
│   ├── roadmap.md
│   ├── design/         15 high-level designs (01-vestra.md .. 15-modules.md)
│   ├── lld/            just-in-time low-level designs written when each milestone starts
│   ├── contract/       measured FreeBSD 16.0-CURRENT contract baselines
│   ├── benchmarks/     interleaved VestraBSD vs ModernBSD vs stock FreeBSD baselines
│   ├── bringup/        hardware bring-up notebooks
│   └── retrospectives/ per-milestone compiler & language retrospectives for the Vestra team
├── IMPORTS.tsv         provenance registry for FreeBSD/ModernBSD/MIT derived files
└── unsafe-audit.tsv    expected vestrac audit --unsafe/--asm/--linkage baseline per package
```
