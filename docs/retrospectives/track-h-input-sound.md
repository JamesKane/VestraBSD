# Track H Retrospective: Input, USB HID, & OSS Sound

- **Date:** 2026-12-31
- **Vestra compiler commit:** `265b00e` (`vestrac` release build on Fedora Linux `x86_64`)
- **Targets built & tested:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` + host `x86_64-linux`
- **Active compiler workarounds:** **0**
- **Design / LLDs / Bring-up:** [input.md](../lld/input.md), [sound.md](../lld/sound.md), [track-h-input-sound.md](../bringup/track-h-input-sound.md)

---

## 1. What Went Well

1. **Zero compiler bugs, zero ICEs, and zero workarounds across ~5,600+ lines of new kernel code.** Writing two new L2 libraries (`input_lib`, `sound_lib`), five L4 drivers/cores (`input_core`, `virtio_input`, `sound_core`, `virtio_snd`, `hda`) plus a major multi-HID + UAC upgrade to `xhci`, two new L5 services (`svc_input`, `svc_sound`), L6 `av_ops` + devfs + sysctl projections, a 50k host fuzzer (`tests/host_h`), and two new concurrency models (`check/` Models 24–25) succeeded with zero compiler crashes and **0 new unsafe discharges** across all 3 ISAs.
2. **Capability enforcement caught a real missing `Sleepable` annotation at compile time.** When wiring `handleDspIoctl` (which can invoke sleepable driver ops under lease gates) into `sysIoctl`, `vestrac` immediately rejected the call with `error[missing-capability]: call requires capability Sleepable which is not in scope`, forcing `sysIoctl` to carry `using exec_sched.Sleepable` explicitly before a single line executed.
3. **`[build] nofp = true` enforced strictly integer-only audio DSP.** Every PCM format converter (`AFMT_U8`/`S16_LE`/`S16_BE`/`S24_LE`/`S32_LE`), stereo gain scaler, and saturating `vchan` mixer compiled cleanly with zero FPU instructions across `amd64`, `arm64`, and `riscv64` (verified by `CheckLinked`).
4. **High-signal compiler diagnostics shortened iteration time.** `vestrac`'s explicit error messages (`slice is written slice(from:to:)`, `Vestra has no mutating: write inout func`, `a bare { ... } is an uncalled closure literal, not a scope block; use a helper function or if true { ... }`, `cannot use outSp: out was read while it was viewed (§5.4)`) pointed directly to the exact fix on the first try.
5. **Oracle-generated FreeBSD 16 ABI layouts (`abi.av`) prevented subtle ioctl mismatches.** Generating exact `EVIOC*` and OSS `SNDCTL_*` command codes from Clang 23 targeting FreeBSD 16 immediately revealed that `EVIOCGRAB` (`0x20044590`, `_IOWINT`) carries the integer argument directly in `dataPtr` rather than via a pointer, and pinned the exact 1248B / 1180B / 1136B OSSv4 struct sizes and field offsets across all 3 ISAs.

---

## 2. Compiler Bugs Found

**None (0 new compiler bugs, 0 ICEs).**

---

## 3. Language Ergonomics & Spec Feedback for the Language Team

### ERG-H-01 (P2 — Diagnostics/Syntax): Scoped Non-Overlapping `MutSpan` Borrows Inside One Function

- **Context:** When populating multiple array fields of a struct via `mutSpan()` (e.g., `idesc.evBits.mutSpan()`, `idesc.keyBits.mutSpan()`, `idesc.relBits.mutSpan()`), creating a temporary block `{ var sp = idesc.evBits.mutSpan(); ... }` to limit the `MutSpan` lifetime is parsed as an uncalled closure literal rather than a lexical block (`§7.1`), triggering `error[type-mismatch]` and `error[move-out-of-capture]`.
- **What we did:** Followed `vestrac`'s diagnostic suggestion (`if true { var evSp = idesc.evBits.mutSpan(); ... }`) to bound each mutable view's lexical scope cleanly.
- **Feedback:** The diagnostic is already very clear and helpful. In a post-freeze syntax pass, either allowing `do { ... }` (without `catch`) as a general lexical scope block or supporting non-lexical last-use span lifetime termination (NLL-style) for `MutSpan` would eliminate the `if true { ... }` idiom.

### ERG-H-02 (P2 — `@nopanic` Ergonomics): `@nopanic` on Pure Bit-Parsing Libraries

- **Context:** We initially annotated `packages/lib/input` and `packages/lib/sound` helpers with `@nopanic`, which rejected standard bounded array writes (`bits[idx] = ...`), shifts (`1 << b`), and `comptime static func empty()` calls unless rewritten with `.withMutElement(at:)` and wrapping shifts (`§9.1`).
- **What we did:** Removed `@nopanic` from general L2 parsers/converters (matching `lib/aml`, `lib/kld`, `lib/netparse`, `lib/tcp`), reserving `@nopanic` strictly for panic-path and emergency-trip routines while validating zero traps with 50,000 fuzz iterations in `tests/host_h`.
- **Feedback:** Consider marking `comptime static func` constructors as implicitly `@nopanic` when their bodies contain only pure value construction, and documenting clearly in `PRIMER.md` that `@nopanic` is meant for panic/IRQ/emergency-trip boundaries rather than general bit-level parsers.

---

## 4. Hardware & Bring-Up Findings

- **QEMU `usb-tablet` Interface Protocol Quirk:** QEMU's `usb-tablet` exposes `bInterfaceSubClass = 0x01, bInterfaceProtocol = 0x02` (Boot Mouse) alongside a HID Report Descriptor containing **Absolute X/Y** (`0..32767`) AND a **Relative Scroll Wheel** (`usage 0x38`). Issuing `SET_PROTOCOL(0)` (boot protocol) forces `usb-tablet` out of absolute report mode into relative 3-byte mouse mode, and treating any relative Generic Desktop usage as `hasRelXY` misclassifies it as a mouse. Always fetching `GET_DESCRIPTOR(REPORT)` before deciding boot protocol and restricting `hasRelXY` to usages `0x30`/`0x31` cleanly separated `USB HID Mouse` and `USB HID Tablet` on all 3 ISAs.

---

## 5. Verification Summary

- `./vb check`: PASS across all 37 kernel packages + 5 `.ko` modules (**0 new unsafe discharges**; 57,479 / 76,091 LOC = **75.5% zero-unsafe**).
- `./vb abi --check`: PASS (380 verbatim FreeBSD headers, 577 verified ioctls across 3 ISAs).
- `./vb test`: PASS (`tests/host_h` unit tests + 50,000 HID/UAC/HDA/PCM fuzz iterations; `check/` **25/25 clean models, 34/34 planted bugs caught**).
- `./vb avtest`: PASS on `amd64`, `arm64`, and `riscv64` (all 6 VirtIO + USB HID `/dev/input/event*` devices, `EVIOC*`/`EVIOCGRAB`/`EVIOCREVOKE`, live QEMU HMP `sendkey`/`mouse_move`/`mouse_button` via `kqueue`, `/dev/sndstat` + `/dev/dsp0..2` + `/dev/mixer0..2` across VirtIO Sound, Intel HDA, and USB Audio Class, full-duplex I/O + concurrent `vchan` mixing, and live open-FD forced unbinds returning `ENXIO` + `ledger_rem == 0`).
- `./vb metaltest` & `./vb modtest`: Full 3-ISA regression PASS.
