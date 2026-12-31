# LLD: Native Vestra ACPI AML Interpreter (`aml`)

*Status: Accepted (2026-12-30). Milestone: M6 (First metal). Charter D7: Settled.*

## 1. Purpose and Scope

Implement a 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`) ACPI table extension parser and AML bytecode interpreter in Layer 2 (`packages/lib/aml/`) integrated into `packages/machine/src/acpi.vst`, with zero ACPICA or C FFI dependencies (Charter D7).

- Parses `DSDT` and `SSDT` definition blocks into an explicit, flat, cycle-free namespace table (`struct AmlState`).
- Evaluates ACPI control methods and static objects required by real UEFI hardware (X870E, Orange Pi 6 Plus, QEMU `q35` and ARM64 `virt`): `_HID`, `_CID`, `_UID`, `_ADR`, `_STA`, `_CRS`, `_PRT`, `_OSC`, `_PS0`, `_PS3`, `_ON`, `_OFF`, `_DSM`, `_BBN`, `_SEG`, `_S5`.
- Hardware side effects (`SystemMemory`, `SystemIO`, `PCI_Config`, `EmbeddedControl`, `SMBus`) route strictly through a typed `AmlHostOps` callback table supplied by L2/L3 or host tests — `packages/lib/aml` itself can never touch raw memory or MMIO.
- Extends `packages/machine/src/acpi.vst` to parse M6 ACPI fixed tables: `DMAR` (Intel VT-d), `IVRS` (AMD-Vi), `IORT` (ARM SMMUv3 + ITS), `PPTT` (CPU topology/classes), and `DSDT`/`SSDT` physical addresses from `FADT`/`XSDT`.

## 2. Vestra Types & Module Boundaries

- **Package:** `packages/lib/aml` (`Vestra.toml`: `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]`, `[build] nofp = true`, depends only on `foundation`).
- **Tagged value & object representation:**
  - `public enum AmlValKind`: `.uninit`, `.int`, `.str`, `.buf`, `.pkg`, `.device`, `.processor`, `.thermal`, `.powerRes`, `.opRegion`, `.field`, `.method`, `.mutex`.
  - `public enum AmlSpace`: `.systemMemory`, `.systemIo`, `.pciConfig`, `.embeddedControl`, `.smbus`.
  - `public struct AmlNode`: fixed-pool flat node (`AML_MAX_NODES = 1024`) with `parentIdx: Int16`, `nameSeg: [4]UInt8`, `kind: AmlValKind`, integer/string/buffer/method/opRegion/field payload indices.
  - `public struct AmlResource`: decoded `_CRS` resource descriptor (`.irq`, `.mem32Fixed`, `.qwordSpace`, `.ioPort`, `.dma`).
- **Execution safety budgets:**
  - `AML_MAX_STEPS = 65536` per evaluation.
  - `AML_MAX_DEPTH = 16` nested method calls (prevents stack overflow on cyclic or hostile firmware bytecode).
  - Bounded `PkgLength` skipping for unknown vendor opcodes so parsing always terminates cleanly.

## 3. Public Interface

- `amlInit(_ st: inout AmlState, ops: AmlHostOps)`
- `amlLoadTable(_ st: inout AmlState, bytes: Span[UInt8]) throws(errno.Errno)`
- `amlEval(_ st: inout AmlState, path: Span[UInt8], pathLen: Int, args: Span[AmlVal], nargs: Int) throws(errno.Errno) -> AmlVal`
- `amlFindDevices(_ st: AmlState, hid: Span[UInt8], hidLen: Int, outNodes: inout MutSpan[UInt16]) -> Int`
- `amlDecodeCrs(buf: Span[UInt8], len: Int, out: inout MutSpan[AmlResource]) -> Int`

## 4. Concurrency & Lock Order

- Boot-time `DSDT`/`SSDT` ingestion runs single-threaded during L2 machine-graph build before drivers attach.
- Runtime method evaluation (`_STA`, `_PS0`, `_PS3`, `_ON`, `_OFF`, `_DSM`) is serialized under `sync.RANK_AML` (rank 37, strictly below `RANK_ZONE = 40`).

## 5. Failure Handling

- Truncated `PkgLength`, invalid `NameString`, out-of-range indices, divide-by-zero, or exceeded step/depth budgets throw `errno.EINVAL` / `errno.EOVERFLOW` / `errno.ETIMEDOUT` without mutating or corrupting committed namespace nodes.
- Unknown opcodes inside a valid `PkgLength` skip cleanly to the end of their package and increment `st.skippedOpcodes`.

## 6. Verification Plan

- `tests/host_m6`: unit tests for AML bytecode loading, control flow (`If`/`Else`/`While`/`Method`/`Return`), arithmetic/logic, `OperationRegion`/`Field` callbacks, `_CRS` decoding, `_HID`/`_STA` lookup, plus **50,000** malformed-input fuzz iterations across `amlLoadTable`, `amlEval`, and `amlDecodeCrs`.
- Live QEMU `q35` (`amd64`) and `virt` (`arm64`) UEFI boots loading real firmware `DSDT`/`SSDT` tables and exposing `hw.acpi.aml_nodes`, `hw.acpi.aml_tables`, `hw.acpi.aml_devices`, and `hw.acpi.s5_slp_typ` via `sysctl`.

## 7. Explicit Non-Goals

- Linking ACPICA via `Extern` (prohibited by Charter D7).
- Full ACPI EC GPE event loop or battery/AC hot-plug (deferred to M7).
