# LLD: `machine-graph`

*Accepted (2026-12-30). Milestone M1. High-level design: [03 Machine graph](../design/03-machine-graph.md).*

**Purpose.** Parse ACPI 2.0+ fixed tables or a Flattened Devicetree (FDT) blob into a flat, cycle-checked, immutable machine graph before any interrupt controller, timer, or driver starts. The entire L2 layer (`packages/machine/` and `packages/lib/machine/`) enforces `forbid RawMemory, Mmio, Asm, Extern` and compiles identically on Linux/macOS hosts for unit tests and fuzzing.

## Package & unsafe boundary

- `packages/machine/`: `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` in `Vestra.toml` AND `forbid RawMemory, Mmio, Asm, Extern` in every source module.
- Depends ONLY on `foundation` (`foundation.types`, `foundation.errno`, `foundation.log`). Never touches raw memory, MMIO, assembly, or `extern`.

## Firmware memory reader protocol

Because L2 sits below L3 memory and must run unmodified on the host, firmware physical reads go through a safe protocol returning bounded `Span[UInt8]` views (or copying into a caller-provided buffer):

```vestra
module machine.graph
forbid RawMemory, Mmio, Asm, Extern

public protocol FwReader {
    // Copies `dst.len` bytes from physical address `pa` into `dst`.
    // Returns false if `[pa, pa + dst.len)` is unmapped or outside RAM runs.
    func readInto(_ pa: types.PhysAddr, _ dst: MutSpan[UInt8]) -> Bool
}
```

Using `readInto(pa, dst: MutSpan[UInt8]) -> Bool` avoids returning `nonescaping Span[UInt8]` across protocol boundaries while staying 100% bounds-checked and zero-unsafe!
- In the kernel, `DirectFwReader` validates `[pa, pa + len)` lies inside `bootMem.ramRuns` and copies from the direct map.
- On the host, `MemFwReader` slices synthetic in-memory ACPI/EFI test images.

## Flat table representation (`packages/machine/src/graph.vst`)

All tables are flat fixed-capacity arrays indexed by `UInt16` IDs (`BLOCK_NONE = 0xffff`, caps: `MAX_BLOCKS = 128`, `MAX_EDGES = 512`, `MAX_RANGES = 256`, `MAX_CPUS = 64`, `MAX_ISOS = 32`):

- `BlockKind`: `unknown`, `cpu`, `intc`, `timer`, `uart`, `clock`, `pciHost`, `peer`, `bus`, `iommu`.
- `IntcModel`: `none`, `lapic`, `ioapic`, `gicv3Dist`, `gicv3Redist`, `gicv3Its`, `plic`, `riscvIntc`.
- `UartModel`: `none`, `ns16550Io`, `ns16550Mmio`, `pl011`, `sbi`, `dwApb`.
- `TimerModel`: `none`, `lapic`, `hpet`, `pmTimer`, `armGeneric`, `riscvSbi`.
- `PeerModel`: `none`, `sipi`, `psciSmc`, `psciHvc`, `sbi`, `scmi`.
- `Block`: `id`, `kind`, `state` (`ok`, `disabled`, `wrong`), `subModel`, `phandle`, `firstRange`, `rangeCount`, `firstEdge`, `edgeCount`, `gsiBase`, `freqHz`, `irqNums[4]`, `irqCount`, `name[32]`, `compat[48]`.
- `Edge`: `kind` (`bus`, `interrupt`, `msi`, `startedBy`), `fromBlock`, `toBlock`, `targetPhandle`, `index`, `irq` (`number`, `trigger`, `valid`), `resolved`.
- `RegRange`: `base: UInt64`, `size: UInt64`, `regShift: UInt8`, `isIoPort: Bool`.
- `CpuDesc`: `hwId: UInt64`, `acpiUid: UInt32`, `canStart: Bool`, `isBootCpu: Bool`.

## Parsers

### EFI table discovery (`packages/machine/src/acpi.vst`)
- `efiFindTables(reader, efiSystab) throws(Errno) -> EfiTables { rsdpPa, dtbPa }`: parses EFI System Table header (`"IBI SYST"`), configuration table entries, and matches ACPI 2.0 GUID (`8868e871-e4f1-11d3-bc22-0080c73c8881`) and FDT GUID (`b1b621d5-f19c-41a5-830b-d9152c69aae0`).

### Devicetree (`packages/machine/src/fdt.vst`)
- Validates FDT header magic (`0xd00dfeed`), version (`>= 16`, `lastCompVersion <= 17`), `totalsize <= 2 MiB`, bounds of struct/strings/memrsv blocks, and max nesting depth (`<= 32`).
- Allocation-free `fdtReservedMemory(dtb: Span[UInt8], onRegion)` called during `core.mem` Step 1 (before direct map exists): reports `/memreserve/` block entries and `/reserved-memory` child regions.
- `graphFromFdt(dtb: Span[UInt8], bootHwCpu: UInt64, out: inout Graph) throws(Errno)`:
  - Parses root `compatible` into `machineId`, `/cpus` (`reg`, `timebase-frequency`, `enable-method`, `status`), interrupt controllers (`arm,gic-v3`, `riscv,plic0`, `sifive,plic-1.0.0`, `riscv,cpu-intc`), timers (`arm,armv8-timer`), UARTs (`arm,pl011`, `ns16550a`), PSCI (`arm,psci-1.0` `method = "hvc"/"smc"`), and `/chosen/stdout-path` (resolving `/aliases`).
  - Synthesizes `Peer(.sbi)` and `Timer(.riscvSbi)` blocks on RV64 when RISC-V CPUs are present.

### ACPI 2.0+ fixed tables (`packages/machine/src/acpi.vst`)
- Validates RSDP signature (`"RSD PTR "`), revision `>= 2`, 20-byte and 36-byte checksums, XSDT signature (`"XSDT"`), checksum, and length (`<= 1 MiB`).
- Parses child fixed tables (checksum verified on every table):
  - `MADT` (`"APIC"`): Local APIC address + 64-bit override, Processor Local APIC (type 0) & x2APIC (type 9) CPUs, I/O APIC (type 1), Interrupt Source Overrides (type 2), GICC (type 11), GICD (type 12), GICR (type 14), GIC ITS (type 15), legacy 8259 dual-PIC flag.
  - `FADT` (`"FACP"`): ARM boot flags (`PSCI_COMPLIANT` / `PSCI_USE_HVC`), PM timer I/O port.
  - `GTDT`: ARM Generic Timer EL1/EL2 physical & virtual GSIs.
  - `HPET`: HPET MMIO base address.
  - `SPCR`: Serial console UART base address and interface subtype.
  - `MCFG`: PCIe ECAM host bridge ranges (recorded for M3).
- Console selection priority: `SPCR` → default `0x3f8` 16550 I/O port on `amd64`.

## Corrections, resolution & topological start order (`packages/machine/src/resolve.vst`)

1. **Corrections (`applyCorrections`):** Declarative table keyed by `machineId` (FDT root `compatible` or ACPI OEM ID). Board-specific quirks never leak into drivers or core kernel.
2. **Resolve (`resolveGraph`):**
   - Resolves `targetPhandle` edges into direct `toBlock` indices; marks dangling references and increments `danglingCount`.
   - Detects overlapping MMIO ranges (`overlapCount`).
   - Deduplicates CPUs by `hwId` and marks `isBootCpu`.
   - Runs Kahn's topological sort over resolved edges (ignoring disabled blocks and self-edges) to populate `startOrder[]`; any remaining unvisited active block participates in a dependency cycle (`state = .wrong`, `cycleCount += 1`).

## Verification

- Native host unit test package (`tests/host_machine`) verifies synthetic ACPI (`RSDP`+`XSDT`+`MADT`+`FADT`+`GTDT`+`HPET`+`SPCR`) and FDT blobs matching QEMU `q35`, ARM64 `virt`, and RV64 `virt`, plus cycle detection, dangling edges, overlapping ranges, board corrections, and malformed/truncated blobs.
- In-kernel boot self-test verifies the live machine graph parsed from QEMU's real firmware tables on all 3 ISAs finds all 4 CPUs, interrupt controller, timer, and console with zero cycles and zero dangling edges.
