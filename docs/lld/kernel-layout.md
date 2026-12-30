# LLD: `kernel-layout`

*Accepted (2026-12-30). Milestone M1. High-level designs: [02 Ports and boot](../design/02-arch-boot.md), [06 Memory](../design/06-memory.md).*

**Purpose.** Pin the virtual address map, per-CPU register conventions, 32 KiB guard+stack slots, `@repr(C)` trap frames, callee-saved context switch ABI, secondary CPU startup handoff, and structured crash-dump format shared across Vestra module-level `asm`, L1 (`packages/arch/`), L3 (`packages/core/`), and `./vb dump`. **Zero `.S` files** are used anywhere in VestraBSD: all privileged instruction sequences live in audited Vestra `asm { """ ... """ }` blocks inside `packages/arch/src/`.

## Virtual address map (`packages/arch/src/address_map.vst`)

`directMapPhysBase` is computed during `core.mem` bootstrap as the lowest RAM physical address rounded down to 1 GiB so RV64 Sv39's 128 GiB direct-map window is never wasted on low physical holes.

| Region | `amd64` (4-level, 48-bit) | `arm64` (4-level, 48-bit) | `riscv64` (Sv39, 39-bit) |
|---|---|---|---|
| User | `0x10000` .. `0x0000_7fff_fffe_0000` | `0x10000` .. `0x0000_ffff_fffe_0000` | `0x10000` .. `0x0000_003f_ffff_f000` |
| **Direct map** | `0xffff_8000_0000_0000` (64 TiB) | `0xffff_8000_0000_0000` (64 TiB) | `0xffff_ffd0_0000_0000` (128 GiB) |
| **Frame records** | `0xffff_e000_0000_0000` (1 TiB) | `0xffff_e000_0000_0000` (1 TiB) | `0xffff_ffc8_0000_0000` (4 GiB) |
| **Dynamic** | `0xffff_f000_0000_0000` (1 TiB) | `0xffff_f000_0000_0000` (1 TiB) | `0xffff_ffc1_0000_0000` (16 GiB) |
| **Image** | `0xffff_ffff_8020_0000` (2 GiB) | `0xffff_0000_0000_0000` (1 GiB) | `0xffff_ffc0_0000_0000` (1 GiB) |

- **Strict W^X:** Kernel `.rodata` is mapped `Prot.ro`, `.text` is `Prot.rx`, `.data`/`.bss` is `Prot.rw`. Direct map covers RAM as `Prot.rw` (non-executable) and never maps devices (preventing ARM64 mismatched Normal/Device cache attributes).
- **Dynamic region:** 32 KiB-aligned slots (`STACK_SLOT_SIZE = 32768`). Slot 0 (`DYNAMIC_BASE`) is reserved for the early MMIO console (ARM64 PL011) across the final page-table switch.

## Pure page-table layout interface (`packages/lib/mmu/src/mmu.vst`)

All three ISA PTE encoders and decoders live in a zero-unsafe package (`forbid RawMemory, Mmio, Asm, Extern`) so every host build tests `amd64`, `arm64`, and `riscv64` PTE encoding/decoding simultaneously:

```vestra
module lib.mmu
forbid RawMemory, Mmio, Asm, Extern

public enum Prot: UInt8     { case ro = 0; case rw = 1; case rx = 2 }
public enum MemType: UInt8  { case normal = 0; case wc = 1; case device = 2 }
public enum PteKind: UInt8  { case none = 0; case table = 1; case leaf = 2 }
public enum IsaKind: UInt8  { case amd64 = 0; case arm64 = 1; case riscv64 = 2 }

public struct PteDecoded {
    public let kind: PteKind
    public let pa: types.PhysAddr
    public let prot: Prot
    public let memtype: MemType
    public let user: Bool
    public let global: Bool
}

public struct MmuLayout {
    public let isa: IsaKind
    public let topLevel: UInt8       // 3 on amd64/arm64, 2 on riscv64 (Sv39)
    public let allow1gLeaf: Bool
    public let hasSvpbmt: Bool
}
```

Hardware table switch and TLB primitives live in `packages/arch/src/mmu_ops.vst`:
- `archTableSwitch(rootPa: UInt64)`: `mov cr3` on `amd64`; break-before-make through `arm64_empty_table` + `tlbi vmalle1` from identity-mapped `.text.start_page` on `arm64`; `sfence.vma; csrw satp; sfence.vma` on `riscv64`.
- `archTlbInvlLocal(va, pages)`, `archTlbInvlAllLocal()`, `archMmuPublish(va, pages)`, `archTlbInvlRemote(va, pages, cpuMask)`.

## Per-CPU registers & `@repr(C) PerCpu` (`packages/arch/src/percpu.vst`)

| ISA | Per-CPU base register | Current thread fast load |
|---|---|---|
| `amd64` | `%gs` (`MSR_GS_BASE = 0xc0000101`; `KERNEL_GS_BASE = 0xc0000102`) | `movq %gs:8, %rax` |
| `arm64` | `TPIDR_EL1` | `mrs x0, tpidr_el1; ldr x0, [x0, #8]` |
| `riscv64` | `tp` (`sscratch` holds kernel `tp` while in U-mode; `0` in S-mode) | `ld a0, 8(tp)` |

`@repr(C)` `PerCpu` layout verified by `comptime { assert(...) }` (72 bytes, shared with module-level `asm` offsets):
- `+0`: `selfPtr: UInt64`
- `+8`: `threadPtr: UInt64`
- `+16`: `cpuId: UInt32`
- `+20`: `hwIdLow: UInt32`
- `+24`: `scratch0: UInt64`
- `+32`: `scratch1: UInt64`
- `+40`: `portPtr: UInt64` (`&tss` on `amd64`)
- `+48`: `kernelStackTop: UInt64`
- `+56`: `emergencyStackTop: UInt64`
- `+64`: `onEmergencyStack: UInt64`

## 32 KiB stack slots & overflow detection

Every kernel stack occupies a 32 KiB-aligned slot:
- Lower 16 KiB (`bit 14 == 0`): unmapped guard region.
- Upper 16 KiB (`bit 14 == 1`): live stack growing down from `slotBase + 32768 - 16`.
- **`arm64` & `riscv64`:** Trap entry inspects bit 14 of `sp - frameSize` before pushing registers; if clear, switches immediately to `emergencyStackTop`, sets `onEmergencyStack = 1`, and reports `TrapKind.stackOverflow`.
- **`amd64`:** Stack overflow faults into IST1 double-fault emergency stack and reports `TrapKind.doubleFault`.

## Traps, `.fixups`, context switch & crash dump

- **Traps (`packages/arch/src/trap*.vst`):** Per-ISA module-level `asm` vector stubs save a `@repr(C) TrapFrame` with interrupts masked and call `@extern("C") @symbol("vb_arch_trap_enter")`. `arch.trap` decodes hardware cause into ISA-neutral `TrapInfo` (`pageFault`, `irq`, `breakpoint`, `illegal`, `arithmetic`, `alignment`, `stackOverflow`, `doubleFault`, `nmi`, `syscall`, `unknown`). Faults matching an entry in linker section `.fixups` redirect PC to the recovery target (used by `archProbeRead64` for safe backtraces).
- **Context switch (`packages/arch/src/switch*.vst`):** Module-level `asm` exports `vb_arch_context_switch(saveSpPtr, newSp, prevThread) -> leftThread` and `vb_arch_thread_prepare(stackTop, entryFn, arg) -> initialSp`, saving callee-saved GPRs only (`rbp/rbx/r12-r15`, `x19-x30`, `ra/s0-s11`).
- **Secondary CPU bring-up (`packages/arch/src/smp*.vst`):**
  - `amd64`: 16→32→64-bit real-mode trampoline copied to physical `0x8000` with mailbox at `0x8100`, woken via Local APIC INIT + SIPI (vector `0x08`).
  - `arm64`: `arm64_ap_entry` in `.text.boot`, woken via PSCI `CPU_ON_64` (`0xc4000003`, HVC or SMC per machine graph) after `dc cvac` on mailbox.
  - `riscv64`: `riscv_ap_entry` in `.text.boot`, woken via OpenSBI HSM `hart_start` (`EID 0x48534d, FID 0`).
- **Crash dump format (`packages/foundation/src/dump_format.vst`, Charter D8):** Zero-unsafe `@repr(C)` fixed header (`MAGIC = "VBDMP001"`, `VERSION = 1`), ISA string, panic reason, `panicCpu`, `onlineCpus`, `ticks`, `pc`/`sp`/`fp`, up to 16 backtrace frames, up to 32 thread summaries, and kernel log ring tail. Written to a reserved static buffer; panic prints `VB_DUMP_ADDR=0x... SIZE=...` and `./vb dump <file>` formats any captured dump.

## Explicit non-goals for M1

- User-mode `SYSCALL`/`ERET`/`SRET` execution and FPU/SIMD lazy switching (M2/M4).
- KASLR and 5-level paging / Sv48 (post-M1).
