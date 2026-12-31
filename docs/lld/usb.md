# LLD: Zero-Unsafe USB 3.x xHCI Host & Class Stack (`usb`)

*Status: Accepted (2026-12-30). Milestone: M6 (First metal).*

## 1. Purpose and Scope

Implement a 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`) Layer 4 USB 3.x xHCI host controller driver and class drivers (`packages/drivers/bus/src/xhci.vst`) operating strictly through L3 leases (`linear struct GateToken`), `foundation.mmio.LiveRegs`, and L3 DMA/IOMMU views:

- **xHCI 1.1 Host Controller (`xhci0`)**: PCI class `0x0c/0x03/0x30` (QEMU `qemu-xhci`, X870E AMD/ASMedia xHCI, Orange Pi 6 Plus Sky1 xHCI).
- **Hub Class**: Root hub port discovery + external USB 2.0/3.0 hub port power/reset/enumeration.
- **USB HID Boot Keyboard (`ukbd0`)**: Configures boot protocol + idle, runs a lease-owned interrupt-IN polling thread, decodes USB HID Usage Page 0x07 keycodes (with Shift/Ctrl modifiers) into ASCII/control bytes, feeds them into `vfs.tty` (`ttyPushInputByte`), and exposes `/dev/ukbd0`.
- **USB Mass Storage BOT/SCSI (`da0`)**: Bulk-Only Transport (`CBW`/`CSW`) executing `INQUIRY`, `TEST UNIT READY`, `READ CAPACITY(10)`, `READ(10)`, `WRITE(10)`, and `SYNCHRONIZE CACHE(10)`, attaching each LUN into L5 GEOM as `da<N>`.

## 2. Vestra Types & Ring Discipline

- **Module:** `drivers.xhci` (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`).
- **Coherent DMA rings (via `core.dma.DmaCoherentHandle`, IOMMU-isolated automatically):**
  - DCBAA (`4 KiB`) + Scratchpad Buffer Array if `MaxScratchpadBufs > 0`.
  - Command Ring (64 TRBs, software producer cycle bit `ccs`).
  - Event Ring (256 TRBs) + 1-segment ERST (consumer cycle bit `ecs`, updating `ERDP` with `EHB` clear).
  - Per-slot Output Device Context, Input Context, EP0 Control Transfer Ring, and Bulk/Interrupt Transfer Rings.
- **Descriptor parsing:** Pure zero-unsafe bounds-checked `Span[UInt8]` parser (`packages/lib/usb/` or helper module fuzzed in `tests/host_m6`).
- **Synchronization:** `sync.RANK_XHCI = 35` protects controller rings and completion slots; blocking command/transfer submissions sleep with timeout + IRQ wakeup + safety poll tick so silent hardware never hangs.

## 3. Enumeration Flow

1. `HCRST` reset (poll `USBSTS.CNR == 0`), program `CONFIG.MaxSlotsEn`, `DCBAAP`, `CRCR`, `ERSTSZ`/`ERSTBA`/`ERDP`, `IMAN.IE`, `USBCMD.RS | INTE`.
2. Scan root-hub `PORTSC[1..maxPorts]`; for `CCS == 1`, issue USB2 `PR` reset (or accept USB3 `PED == 1` U0 link).
3. For each enabled port: `Enable Slot` -> `Address Device` (EP0) -> `GET_DESCRIPTOR(Device)` -> `GET_DESCRIPTOR(Configuration)` -> classify interfaces (`0x03` HID boot keyboard, `0x08` Mass Storage BOT, `0x09` Hub) -> `SET_CONFIGURATION` -> `Configure Endpoint`.
4. Spawn lease-tracked HID worker thread for `ukbd0`; register `drivers.block` (`da<N>`) for Mass Storage LUNs.

## 4. Ten-Step Lease Teardown

- `xhciForceUnbind(unit: UInt32) -> lease_core.EndingReport`:
  - Stops controller (`USBCMD.RS = 0`), halts HID worker thread, detaches `da<N>` from GEOM, frees all coherent DMA rings, releases IRQ/MMIO grants under `core.lease` 10-step ending, returning `leakedGrants == 0`.

## 5. Verification Plan

- Stateless model checker `check/`: Model 20 (`xhci-trb-unbind`, verifying `GateToken` + stop quiescing before TRB ring free; planted bug caught).
- `tests/host_m6`: fuzzes USB device/configuration/HID/CSW descriptor parsers.
- Live QEMU verification (`./vb metaltest`) on `amd64`, `arm64`, and `riscv64`:
  - `-device qemu-xhci -device usb-kbd -device usb-storage,drive=usb0`
  - Verify `ukbd0` receives live QEMU HMP `sendkey` keystrokes and delivers them to the guest.
  - Verify `da0` attaches via GEOM and passes block R/W/verify + forced `xhci0` unbind (`ledger_rem=0`).

## 6. Explicit Non-Goals

- Isochronous USB audio/video streams (deferred to Track H3).
- USB4 PCIe/DP tunnel connection manager (deferred to M10 / Track G).
