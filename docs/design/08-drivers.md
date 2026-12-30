# 08 Drivers

**Purpose.** Define the L4 driver model, compile-time safe typed register blocks, bus enumeration, and how FreeBSD's driver knowledge is ported cleanly into zero-unsafe Vestra (`forbid RawMemory, Mmio, Asm, Extern`).

## What it replaces

FreeBSD's `newbus` drivers call `bus_alloc_resource`, `bus_space`, `bus_dma`, `clk_*`, `regulator_*`, `ofw_*`, and `acpi_*` directly, with unrestricted pointer access to the entire kernel. VestraBSD restricts every L4 driver package with `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` in `Vestra.toml` — making raw pointers, `volatile`, inline assembly, and C FFI **compile errors** across all drivers — so drivers interact strictly through the resources granted by their lease.

## The shape of a driver

```vestra
module drivers.nvme
forbid RawMemory, Mmio, Asm, Extern

import core.lease
import core.power
import core.exec

const NVME_MATCHES: [1]DriverMatch = [
    DriverMatch.pciClass(base: 0x01, sub: 0x08, progIf: 0x02),
]

public protocol Driver {
    static func name() -> StrConst
    static func matches() -> Span[DriverMatch]
    static func make(_ lease: Lease, _ inputs: DriverInputs) using Sleepable throws(Errno) -> Self
    inout func start(_ live: LiveDriver) using Sleepable throws(Errno)
    inout func stop(_ live: LiveDriver, cause: EndCause) using Sleepable
}
```

| A driver may | A driver may not (compiler-enforced) |
|---|---|
| Use registers, IRQs, timers, and `DmaLoan`s granted by its lease | Name raw physical addresses, I/O ports, or IRQ numbers |
| Touch registers through a `nonescaping struct LiveRegs` bounded by `PowerHold` | Use `volatileLoad`/`volatileStore`, `Asm`, `RawMemory`, or `Extern` (`forbid`) |
| Implement an L5 service protocol (`DiskOps`, `NetIfOps`, `EngineOps`, `CdevOps`, `Actuator`) | Call upward into L5 internals or import L2 ACPI/FDT packages (blocked by `Vestra.toml` DAG) |
| Read typed properties and quirk flags from `inputs` | Branch on board names |
| Hold in-flight `DmaLoan`s in `[N]DmaLoan?` tables | Leak an active `DmaLoan` or `PowerHold` on error/detach (`linear`) |

## Typed register blocks

Hardware register layouts are declared as typed `const` descriptors, checked once against the lease's granted BAR/MMIO range at `lease.grantRegs` time (closing Sky1 hazards E06, E10, E11, E18):

```vestra
public struct RegRO32 { public let offset: UInt32 }
public struct RegRW32 { public let offset: UInt32 }
public struct RegWO32 { public let offset: UInt32 }
public struct RegRO64 { public let offset: UInt32 }

const NVME_REG_CAP:  RegRO64 = RegRO64(offset: 0x00)
const NVME_REG_CC:   RegRW32 = RegRW32(offset: 0x14)
const NVME_REG_CSTS: RegRO32 = RegRO32(offset: 0x1c)

func nvmeDoorbell(_ q: UInt32, stride: UInt32) -> RegWO32 {
    RegWO32(offset: 0x1000 + q * stride)
}
```

- **Read/write direction is type-checked:** `live.write32` accepts `RegRW32` or `RegWO32`, never `RegRO32` (Sky1 E10).
- **Power & lifetime are compiler-checked:** `live` is a `nonescaping struct LiveRegs` tied to `PowerHold` (Sky1 E06).
- **Bitfields are safe & trapping:** `@repr(packed)` register value structs with `@bits(N)` trap on out-of-range writes and convert cleanly via `raw as RegBits` (`SPEC.md` §4.2, §6.3).
- **Zero `Mmio`/`RawMemory` in L4:** the sole `volatileLoad` / `volatileStore` calls sit in `packages/foundation/`.

## Buses

| Bus | Enumeration | Notes |
|---|---|---|
| PCI / PCIe | Bus driver at runtime | Bridges, MSI/MSI-X, hot-plug; `pciconf(8)` and `/dev/pci` are contract |
| USB | xHCI host driver | Hubs, HID, mass storage; `usbconfig` / `libusb` interface is contract |
| Platform blocks | Static machine graph | Parsed from ACPI or FDT in L2 |
| I²C, SPI, GPIO, MDIO, SDIO | Graph or bus driver | Uniform typed transfer value (`BusXfer`) |
| virtio | PCI or MMIO platform | First drivers written (QEMU across all three ISAs) |
| USB4 | Connection manager | Dynamic PCIe and DisplayPort tunnels |

Enumerated child blocks attach under the bus driver's lease ledger and follow the exact same driver lifecycle and ten-step ending.

## Service interfaces and protocol libraries

Drivers expose hardware to L5 via protocols (`DiskOps`, `NetIfOps`, `EngineOps`, `CdevOps`, `Actuator`). Reusable protocol libraries (SCSI/ATA command sets, MII/PHY management, SD/eMMC protocol, EDID, DisplayPort link training) live as pure zero-unsafe `packages/lib/*` packages tested on the host, without carrying `newbus` attach/lifetime baggage.

## Porting FreeBSD drivers

FreeBSD's BSD-licensed drivers remain the primary source for hardware sequences and errata:

- Register offsets and bitmasks → `const` typed register descriptors and `@repr(packed) @bits` structs.
- Reset sequences, delays, hardware workarounds → preserved faithfully with original author notices and `IMPORTS.tsv` provenance.
- `bus_alloc_resource`, `clk_*`, `regulator_*`, `BUS_PASS_*` → deleted (handled by L2 graph & L3 power/lease).
- `detach` teardown soup → reduced to `stop` (plus draining any `[N]DmaLoan?` ring with `for slot in sink ring`).
- `dev.<name>.<unit>.*` sysctls → declarative property tables rendered by L6.

## Testing drivers

1. **Host register-world tests:** driver state machines run against a mocked `RegWorld` protocol on the host with zero hardware.
2. **QEMU differential tests:** disks/packets exchanged with stock FreeBSD.
3. **Teardown under load:** forced unbind must complete with an empty lease ledger (`ledger_rem == 0`).
4. **Fault injection:** allocation failure at every step of `make`/`start` and silent-hardware timeout tests.
