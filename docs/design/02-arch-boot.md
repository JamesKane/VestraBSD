# 02 Ports and boot

**Purpose.** Hold everything that depends on the ISA or on how the machine starts behind one clean L1 package interface (`packages/arch/`), so no layer above L1 branches on `cfg.arch`.

## What it replaces

FreeBSD has a directory per port (`sys/amd64`, `sys/arm64`, `sys/riscv`, plus `sys/x86`), each duplicating `locore`, `machdep`, `pmap`, trap glue, and boot bookkeeping. Here L1 holds only true ISA specifics. Page-table *policy* lives in [06](06-memory.md), interrupt *routing* in [03](03-machine-graph.md), and CPU *placement* in [05](05-execution.md).

## What L1 provides

Inside `packages/arch/`, per-ISA implementation files use file-level `@when(cfg.arch == .x86_64)` / `@when(cfg.arch == .aarch64)` / `@when(cfg.arch == .riscv64)` (`SPEC.md` §10). Every inactive ISA branch is still parsed and type-checked on every build, and `vestrac check --all-targets` runs full ownership and borrow checking across all three ISAs.

| Module (`arch.*`) | Contents |
|---|---|
| `arch.boot` | Receive control from `loader.efi`, establish early stack and per-CPU pointer, mint `BootPhase`, jump to `kernelMain` |
| `arch.trap` | Exception/interrupt vectors, `@repr(C)` saved `TrapFrame`, stub-entered `@interrupt` entry decoding hardware faults into one ISA-neutral `Fault` enum |
| `arch.syscall` | Fast syscall entry into L6, return to userland, signal trampoline setup |
| `arch.context` | Thread context switch; runtime-sized FPU/vector save and restore (in audited L1 assembly / `@naked` stubs since the kernel builds `[build] nofp = true`) |
| `arch.cpu` | Secondary CPU startup/shutdown, idle instructions (`wfi`/`hlt`), per-CPU accessor |
| `arch.mmu` | Per-ISA page-table geometry (levels, `@repr(packed) @bits` PTE encoding, leaf sizes, TLB invalidation); the L3 walker calls this interface |
| `arch.uaccess` | `copyIn`, `copyOut`, atomic user fetch/store with exception fixup table |
| `arch.intc` | Interrupt controller hardware drivers: x2APIC/MSI, GICv3/ITS, PLIC/AIA/SBI |
| `arch.timer` | Hardware timer and monotonic counter per ISA |
| `arch.firmware` | UEFI runtime services (`@extern("efiapi")`), PSCI, SBI calls |
| `arch.features` | Per-CPU feature set parsed once at boot into a typed bitmask |

### What is assembly vs Vestra

| Code | Form |
|---|---|
| Entry (`start_{amd64,arm64,riscv64}.vst`), trap vectors, secondary CPU trampoline, context switch, user-copy fixup | Pure Vestra `@when(cfg.arch == ...)` module-level `asm { """ ... """ }` (or `@naked` functions) inside `packages/arch/src/`, keeping zero raw `.S` files in the repository and 100% visibility in `vestrac audit --asm`. Each block opens with a `// Safety:` + rationale header explaining why ordinary Vestra cannot express it |
| System register reads/writes, memory/device barriers, interrupt masking, `cpuid`, cache maintenance | Audited Vestra functions using inline `asm(...)` with `const:` generic register names (`SPEC.md` §12.3), reviewed via `vestrac audit --asm` |
| `TrapFrame`, per-CPU layouts shared with assembly | `@repr(C)` Vestra structs with `comptime { assert(Type.of(TrapFrame).field("...").offset == ...) }` verifying every assembly-visible offset at compile time |
| Everything else (fault decode, feature parsing, controller logic, PTE helpers) | Pure Vestra in `packages/arch/src/` |

Note on `@interrupt` (`SPEC.md` §12.3): because `vestrac` currently implements hardware-entered `@interrupt` on `riscv64` only, VestraBSD uses the uniform stub-entered form `@interrupt func handleTrap(_ frame: inout TrapFrame)` across all three ISAs — matching our exact L1 trap-stub architecture.

## Boot

### The handoff

The kernel is an ELF64 image at `/boot/kernel/kernel`, booted by FreeBSD's unmodified `loader.efi` (charter D2). The loader reads `/boot/loader.conf`, loads the kernel and preloaded modules, exits UEFI boot services, and jumps to L1 passing FreeBSD's boot metadata list. We parse:

| Record | Gives |
|---|---|
| Kernel and preloaded modules | Addresses, names, types, ELF headers, symbol tables |
| Environment | `loader.conf` tunables (`name=value`) |
| Boot flags (`howto`) | Single-user, verbose, askroot, etc. |
| EFI memory map | Usable RAM and firmware-reserved ranges |
| EFI framebuffer | Early console pixels |
| Devicetree blob | FDT on devicetree boards |
| Firmware handle | EFI system table → ACPI RSDP |
| Kernel end | Start of free physical memory |

All metadata records are validated and parsed once at the edge into one typed `BootInfo` struct (`Span[UInt8]` + `loadAs[T]`). Nothing after stage 2 reads raw loader metadata.

### What `loader.efi` accepts

Verified against the reference revision's `loader.efi` under EDK2 in QEMU on all three ISAs (M0 Step 2 validates this for `vestrac` across all 3 ISAs, including the first `x86_64-freestanding` boot under `vestrac`):

| Requirement | Notes |
|---|---|
| ELF64 for the target ISA, program headers within first 4 KiB | Standard `ld/kernel-<isa>.ld` placement |
| `ET_EXEC` (fixed link address) | `ET_DYN` is treated as a module and refused before a kernel |
| Non-empty `PT_DYNAMIC` segment | Linked against a tiny `empty.so` with `--as-needed` so `ld.lld` emits `PT_DYNAMIC` |
| `--hash-style=sysv` | `loader.efi` looks up symbols (`kernphys`, etc.) through `DT_HASH` |
| Entry address outside page 0 | Linked at `KERNBASE` |
| Separate R, RX, RW `PT_LOAD` segments | Strict W^X from boot |
| `kernphys` exported on amd64 (`@symbol("kernphys")`) | Lets loader keep the kernel at its chosen 2 MiB-aligned physical address |

| | amd64 | arm64 | riscv64 |
|---|---|---|---|
| Linked at (`KERNBASE`) | `0xffffffff80200000` | `0xffff000000000000` | `0xffffffc000000000` |
| Loaded at | Any 2 MiB boundary | Any 2 MiB boundary | Any 2 MiB boundary |
| Entered at | Linked virtual address | Physical load address | Physical load address |
| Metadata pointer | `4(%rsp)` (32-bit offset from `KERNBASE`) | `x0` (linked address) | `a0` (linked address) |
| Early paging in `start.S` | Loader maps kernel | `start.S` builds bootstrap TTBR1 tables before jumping high | `start.S` builds bootstrap Sv39/Sv48/Sv57 tables before jumping high |

The entry code always masks interrupts and switches immediately to its own statically allocated boot stack (`@noinit @section(".bss.stack") static bootStack: [16384]UInt8`).

### Boot stages & one-way `BootPhase`

Boot uses Vestra's `capability struct` pattern (`SPEC.md` §12.5) to make early-boot-only code **one-way by construction**:

```vestra
module arch.boot

public capability struct BootPhase {
    private let token: Unit
}

func runEarlyBoot(_ rawMeta: Ptr[UInt8]) {
    with BootPhase = BootPhase(token: ()) {
        let info = try parseBootInfo(rawMeta)       // using BootPhase
        let mem  = try initEarlyMemory(info)        // using BootPhase
        let graph = try buildMachineGraph(info)     // using BootPhase
        initInterruptsAndTimers(graph)              // using BootPhase
        initCoreSubsystems(mem, graph)              // using BootPhase
        bootSecondaryCpus(graph)                    // using BootPhase
    }
    // `BootPhase` is a `capability struct` — it cannot live in any `static` or `const`.
    // Past this closing brace, NO function requiring `using BootPhase` can ever be called again!
    startDriversAndUserland()
}
```

Stages progress cleanly by data dependency:
1. **L1 entry:** boot stack, per-CPU pointer, early serial/framebuffer console.
2. **Parse `BootInfo`:** malformed records fail boot loudly with diagnostics.
3. **L3 early memory:** frame allocator over EFI map, kernel page tables (W^X), direct map ([06](06-memory.md)).
4. **L2 machine graph:** parse ACPI fixed tables or FDT, apply board corrections, resolve & freeze ([03](03-machine-graph.md)).
5. **Interrupts and time:** initialize controller and timer named by the graph.
6. **L3 core:** zone allocator, scheduler/threads, power subsystem (inheriting firmware-enabled islands).
7. **Secondary CPUs:** bring up APs via ACPI MADT (x86-64), PSCI (ARM64), or SBI HSM (RV64).
8. **`BootPhase` ends → L4 drivers:** start concurrently as graph dependencies become ready.
9. **L5 root mount:** mount root per `vfs.root.mountfrom` or preloaded root archive.
10. **L6 userland:** launch `/sbin/init` (or `init_path`) as PID 1.

### Tunables

Loader environment variables (`hw.*`, `kern.*`, `vfs.*`, `debug.*`) are contract and exposed via `kenv(1)`. Each kernel tunable is declared once with its type, bounds, and optional `sysctl` binding, and parsed during `BootPhase`.

## The three ports

| | x86-64 | ARM64 | RV64 |
|---|---|---|---|
| Baseline (D10) | Ivy Bridge | ARMv8.2 | RV64GC (RVA22 detected at runtime) |
| Privilege | Ring 0 | EL1, or EL2 with VHE when entered at EL2 | S-mode |
| Description | ACPI | ACPI or devicetree | Devicetree |
| Interrupts | x2APIC, MSI/MSI-X | GICv3, ITS | PLIC or AIA |
| CPU start | ACPI MADT | PSCI | SBI HSM |
| Timer | TSC deadline (HPET fallback) | Architected Generic Timer | SBI timer or Sstc |
| IOMMU | VT-d, AMD-Vi | SMMUv3 | RISC-V IOMMU (optional) |
| Page sizes | 4 KiB, 2 MiB, 1 GiB | 4 KiB, 2 MiB, 1 GiB | 4 KiB, 2 MiB, 1 GiB |

### ISA quirks surfaced cleanly to upper layers

- **Asymmetric harts** (SpacemiT K3): CPU features are per-CPU, never global; L3 scheduler places threads by feature compatibility ([05](05-execution.md)).
- **Non-coherent DMA without IOMMU** (VisionFive 2): coherence is a property of each device's memory view ([06](06-memory.md)).
- **EL2 VHE on ARM64:** staying at EL2 when firmware enters there preserves the path for `bhyve` (D9).
