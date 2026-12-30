# 03 Machine graph

**Purpose.** Describe the entire machine as one typed, cycle-checked graph built once from firmware descriptions before any driver starts. No layer outside L2 ever reads ACPI or devicetree, and the entire `packages/machine/` package enforces `forbid RawMemory, Mmio, Asm, Extern`.

## What it replaces

FreeBSD's `newbus` discovers dependencies dynamically via recursive probe/attach and hand-tuned `BUS_PASS_*` numbers. On modern SoCs a single block has a bus parent, interrupt controller, power island, multiple clocks, resets, an IOMMU stream ID, and a thermal group — and drivers duplicate `acpi_*` and `ofw_bus_*` attachment glue.

Here all dependencies are explicit typed edges resolved into flat tables before drivers start.

## The graph

The graph lives in compact, arena-allocated flat arrays indexed by small strongly typed IDs (`BlockId`, `IslandId`, `EdgeIdx`), making it trivially inspectable, serializable, and host-testable in `packages/lib/`:

```vestra
module machine.graph
forbid RawMemory, Mmio, Asm, Extern

public enum Edge {
    case bus(parent: BlockId, addr: BusAddr)
    case interrupt(intc: BlockId, spec: IrqSpec)
    case island(id: IslandId)
    case performance(domain: PerfId)
    case thermal(group: ThermalId)
    case iommu(unit: BlockId, streamId: UInt32)
    case memoryView(view: MemViewId)
    case link(target: BlockId, role: LinkRole)   // PHY, panel, codec, companion
}

public struct Block {
    public let id: BlockId
    public let kind: BlockKind                   // .nvme, .uart(.ns16550), .gpu(.maliCsf), ...
    public let regRanges: IndexRange             // slice indices into flat register-range table
    public let edges: IndexRange                 // slice indices into flat edge table
    public let quirks: QuirkFlags
}
```

Note how `IndexRange` (typed integer range into flat backing storage) avoids storing `nonescaping` views inside heap/arena structs (`SPEC.md` §16) while remaining `Trivial`, `Eq`, and `Hash`.

| Node kind | Role |
|---|---|
| Block | Register-bearing hardware block or enumerated bus function |
| Island | Powerable unit: firmware domain, rails, clocks, resets ([04](04-power.md)) |
| Performance domain | Blocks sharing operating points (frequency/voltage) |
| Thermal group | Heat producers, sensors, and cooling actuators sharing one heat budget |
| Engine | Compute block: CPU cluster, GPU, NPU, VPU, DSP ([05](05-execution.md)) |
| Peer | Firmware communication channel: SCMI, PSCI, SBI, EC, ACPI methods |

## Construction pipeline

```text
 ACPI tables + AML ──┐
                     ├─► parse ─► raw description ─► corrections ─► resolve ─► frozen graph
 devicetree blob ────┘                                  ▲              │
                                              table keyed by       reject cycles,
                                              machine identity     dangling edges
```

1. **Parse:** Pure Vestra `packages/lib/` parsers (`forbid RawMemory, Mmio, Asm, Extern`) turn ACPI fixed tables + namespace or FDT blobs (`Span[UInt8]`) into an intermediate description using `Span.loadAs[T](at:)`, `std.endian`, and `Span.slice(from:to:)`. Fuzzed continuously on the host ([14](14-verification.md)).
2. **Correct:** A declarative table of corrections keyed by SMBIOS strings, ACPI OEM IDs, or FDT root `compatible` edits the description. Board names appear **only** here.
3. **Resolve:** References become verified edges. Dangling references and dependency cycles are diagnosed together and prevent affected blocks from starting. Overlapping MMIO ranges are logged (real hardware has them).
4. **Freeze:** Static boot tables become immutable `read`-only state. Dynamic buses (PCIe, USB, USB4) attach child blocks under their bridge's lease ([07](07-lifetimes.md)) using the same resolution checks without mutating static boot tables.

### ACPI and AML (Charter D7)

VestraBSD implements a native Vestra ACPI table parser and AML bytecode interpreter in `packages/lib/aml` (`forbid RawMemory, Mmio, Asm, Extern`):

- Compiles on the host to run differentially against ACPICA on captured board tables and under fuzzing.
- Hardware side effects (MMIO, I/O ports, PCI config, EC, SMBus) go strictly through a narrow typed `protocol AmlHost` supplied by L2/L3 — `lib.aml` itself can never touch raw memory or MMIO.
- Runtime power methods (`_PS0`, `_ON`, `_DSM`) are exposed via a firmware **peer**, identical to SCMI or RPMh.

### Corrections

Firmware bugs are treated as expected input, never scattered across driver board checks:

```vestra
public enum Correction {
    case setCoherence(block: BlockSelector, coherent: Bool)
    case addEdge(block: BlockSelector, edge: Edge)
    case removeBlock(block: BlockSelector)
    case replaceIrq(block: BlockSelector, index: UInt32, spec: IrqSpec)
    case setQuirk(block: BlockSelector, quirk: QuirkFlags)
}
```

Every correction entry records the board, the defect, and the board-notebook entry proving it.

## Starting drivers

Each driver registers a static match table and `DriverOps` protocol implementation. The graph orchestrator starts a driver as soon as every provider edge of its block is ready:

- Independent subgraphs start concurrently.
- A failed provider marks dependent blocks `.blockedBy(provider)` by name — nothing hangs on probe timeouts.
- No `BUS_PASS_*` tuning and no deferred-probe polling loops.

## What userland sees

`devinfo(8)`, `dev.*` and `hw.bus.*` `sysctl` trees, canonical FreeBSD names (`nvme0`, `pci0`), and `devd` events are projected in L6 from the graph's `.bus` edges ([13](13-contract.md)). Deterministic unit-number assignment ensures `nvme0` matches stock FreeBSD regardless of concurrent attach order. User-specified `hint.<dev>.<unit>.disabled` tunables translate into graph corrections.
