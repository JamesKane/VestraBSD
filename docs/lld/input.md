# LLD: Zero-Unsafe Input Subsystem & USB HID (`input`)

*Status: Accepted (2026-12-31). Track: H (H1 + H2). Triggers: **I** (shared `/dev/input` evdev driver/service interface), **C** (IRQ producer vs multi-client fan-out, grab/revoke, and lease unbind).*

## 1. Purpose and Scope

Implement a 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`) input subsystem delivering FreeBSD 16's `/dev/input/eventN` (`evdev`) userland contract, VirtIO 1.0 modern PCI input devices (**H1**: `virtio-keyboard-pci`, `virtio-mouse-pci`, `virtio-tablet-pci`, `virtio-multitouch-pci`), and multi-device USB HID class support under xHCI (**H2**: keyboards, mice, touchpads/tablets, and game controllers), operating strictly inside L3 leases (`linear struct GateToken`) and IOMMU-backed DMA views.

## 2. Vestra Types & Tagged States

- **Layer 2 (`packages/lib/input`, `module input_lib`, `forbid RawMemory, Mmio, Asm, Extern`):**
  - `public enum InputDevKind { case keyboard; case mouse; case touchpad; case tablet; case gamepad }`
  - `public struct EvEvent { public var timeNs: UInt64; public var evType: UInt16; public var code: UInt16; public var value: Int32 }`
  - `public struct AbsInfo { public var value: Int32; public var minimum: Int32; public var maximum: Int32; public var fuzz: Int32; public var flat: Int32; public var resolution: Int32 }`
  - `public struct EvRing`: fixed-capacity 128-slot ring buffer tracking `head`, `tail`, `count`, `dropped`, emitting `(EV_SYN, SYN_DROPPED, 0)` on overflow without dynamic allocation or panics.
  - `public struct HidField` & `public struct HidReportDesc`: bounded (max 64 fields, max nesting depth 8) parsed USB HID Report Descriptor IR classifying `InputDevKind` and decoding bitfields safely from `Span[UInt8]`.
  - Complete USB HID Usage Page `0x07` -> FreeBSD `evdev` `KEY_*` table and ASCII/control translator.

## 3. Package & Module Boundaries

- **L6 ABI (`packages/contract/abi`):**
  - Verbatim FreeBSD 16 `dev/evdev/input.h` and `dev/evdev/input-event-codes.h` imported via `./vb abi`.
  - `@repr(C)` `InputEvent`, `InputId`, `InputAbsinfo` with per-ISA `comptime` `sizeof`/`alignment`/`offsetof` assertions in `packages/contract/abi/src/av_layouts.vst`.
- **L2 (`packages/lib/input`):** Pure zero-unsafe parsers, bitset helpers, ring buffer, HID report descriptor & report decoders.
- **L4 (`packages/drivers/bus`):**
  - `drivers.input_core`: lease-associated `InputDevDesc` registry (`inputRegister`, `inputUnregister`, `inputPushEvent`, `inputForceUnbind`, stats).
  - `drivers.virtio_input`: VirtIO 1.0 modern PCI Input (`0x1af4:0x1052`, up to 8 concurrent units) over `foundation.mmio.RegHandle`/`LiveRegs`, `core.dma.DmaCoherentHandle` (IOMMU-isolated), MSI-X/INTx, and 10-step lease teardown.
  - `drivers.xhci`: upgraded to 16 xHCI slots and up to 8 concurrent USB HID devices per controller (`ukbd`, `ums`, `umt`, `ugame`), issuing `GET_DESCRIPTOR(REPORT)` with boot-protocol fallback, registering each device into `drivers.input_core` while preserving `/dev/ukbd0` + console TTY for keyboards.
- **L5 (`packages/services/input`, `module svc_input.input_svc`, `forbid RawMemory, Mmio, Asm, Extern`):**
  - Multi-client fan-out (`EvdevClient` table) per `InputDevDesc`, exclusive `EVIOCGRAB` (auto-released on close), permanent per-FD `EVIOCREVOKE` (`ENXIO`), blocking & `O_NONBLOCK` `read(2)` (exact multiples of 24-byte `struct input_event`), `write(2)` event injection, `poll(2)`, and `kqueue(2)` `EVFILT_READ`.
- **L6 (`packages/contract/syscall/src/{av_ops.vst,io_ops.vst,sysctl.vst}`, `packages/services/vfs/src/{fd.vst,vnode.vst}`):**
  - `/dev/input` directory and `/dev/input/eventN` nodes in `devfs`.
  - Full FreeBSD `EVIOC*` (`'E'` group) ioctl dispatch.
  - Sysctls: `hw.vb.input.{devices,virtio_devices,usb_hid_devices,total_events,last_unbind_ledger_rem}`, `debug.vb.input.unbind`, `kern.evdev.input.<N>.name`.

## 4. Capability Rows, Ownership, & Lock Ordering

- `sync.RANK_INPUT = 23` guards `drivers.input_core` and `svc_input.input_svc` (strictly below `sync.RANK_XHCI = 35` and `sync.RANK_VIRTIO_INPUT = 35`).
- IRQ handlers (`virtio_input`) and USB HID worker threads (`xhci`) release their driver spinlock before invoking `input_core.inputPushEvent(...)`.
- `svc_input` releases its spinlock before invoking `event.eventWakeAll()` (`wchanWakeAll`) so no lock-order inversion with `RANK_WCHAN = 65` can occur.
- On `lease.leaseEnd`, hardware is stopped, `inputUnregister` revokes all open clients (waking blocked `read`/`poll`/`kqueue` waiters with `POLLHUP`/`ENXIO`), and the lease ledger drains to `0`.

## 5. Failure Handling

- Client ring overflow drops oldest events and inserts `(EV_SYN, SYN_DROPPED, 0)`.
- Malformed HID report descriptors or out-of-range bit offsets never trap or loop; `hidParseReportDesc` enforces strict loop and nesting bounds and falls back to boot-protocol layouts for boot-capable keyboards/mice.
- Device unbind with open FDs returns `errno.ENXIO` on all subsequent reads, writes, and ioctls.

## 6. Verification Plan

- `tests/host_h`: unit tests + 50,000-iteration fuzz campaign on `hidParseReportDesc`, `hidDecodeReport`, keycode tables, and `EvRing` `SYN_DROPPED`.
- `check/` Model 24 (`evdev-grab-unbind`): concurrent IRQ push, exclusive `EVIOCGRAB`, non-grabber read, and lease unbind (planted bug caught).
- 3-ISA QEMU `./vb avtest` (`amd64`, `arm64`, `riscv64`): `virtio-keyboard-pci`, `virtio-mouse-pci`, `virtio-tablet-pci`, `usb-kbd`, `usb-mouse`, `usb-tablet`, live HMP `sendkey`/`mouse_move`/`mouse_button` via `kqueue`, `EVIOC*`/`EVIOCGRAB`/`EVIOCREVOKE`, and live open-FD forced unbind (`ENXIO` + `ledger_rem == 0`).

## 7. Non-Goals

- Userspace synthetic `uinput` device creation (deferred to Track C).
- Force-feedback actuator waveforms (`EVIOCGEFFECTS` returns `0`; `EVIOCSFF` returns `EOPNOTSUPP`).
