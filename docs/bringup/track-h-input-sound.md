# Track H Bring-Up & Verification Report: Input, USB HID, & Sound

*Completed: 2026-12-31 across `amd64`, `arm64`, and `riscv64`.*

## Summary

Track H delivers VestraBSD's complete native, 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`), strictly integer-only (`[build] nofp = true`) input, USB HID, and OSS sound subsystems with **zero new unsafe discharges** in `unsafe-audit.tsv` (57,479 zero-unsafe LOC [75.5%] across 76,091 total kernel+check LOC):

- **H1 (`/dev/input` + VirtIO Input):**
  - Verbatim FreeBSD 16 `dev/evdev/input.h` + `dev/evdev/input-event-codes.h` imported via `./vb abi` (380 headers, 577 ioctls verified), generating `@repr(C)` `InputEvent`, `InputId`, `InputAbsinfo` and oracle-pinned `EVIOC*` constants with per-ISA `comptime` layout assertions in [`packages/contract/abi/src/av_layouts.vst`](../../packages/contract/abi/src/av_layouts.vst).
  - Pure Layer 2 `packages/lib/input` ([`input.vst`](../../packages/lib/input/src/input.vst), 936 LOC): `EvRing` circular queue with `SYN_DROPPED` overflow detection, bitset helpers, complete USB HID Usage Page `0x07` -> `evdev` `KEY_*` + ASCII translation, bounded USB HID Report Descriptor parser (`hidParseReportDesc`, max 64 fields, depth 8), and report decoders for keyboards, mice, absolute tablets, multitouch touchpads, and gamepads.
  - Zero-unsafe Layer 4 `drivers.input_core` ([`input_core.vst`](../../packages/drivers/bus/src/input_core.vst)) and PCI `virtio-input` ([`virtio_input.vst`](../../packages/drivers/bus/src/virtio_input.vst), `0x1af4:0x1052`, up to 8 concurrent VirtIO 1.0 modern input devices) under L3 leases (`linear struct GateToken`) + IOMMU DMA + MSI-X/INTx.
  - Zero-unsafe Layer 5 multi-client `/dev/input/eventN` fan-out service ([`packages/services/input/src/input_svc.vst`](../../packages/services/input/src/input_svc.vst)): blocking & `O_NONBLOCK` `read(2)`, `write(2)` event injection, `poll(2)`, `kqueue(2)` `EVFILT_READ`, exclusive `EVIOCGRAB` (returning `EBUSY` on contention, auto-released on close), permanent per-FD `EVIOCREVOKE` (`ENXIO`), and full FreeBSD `EVIOC*` ioctl dispatch ([`packages/contract/syscall/src/av_ops.vst`](../../packages/contract/syscall/src/av_ops.vst)).
- **H2 (Multi-Device USB HID under xHCI):**
  - Upgraded [`packages/drivers/bus/src/xhci.vst`](../../packages/drivers/bus/src/xhci.vst) to 16 xHCI slots and up to 8 concurrent USB HID devices per controller (`ukbd`, `ums`, `umt`, `ugame`), issuing `GET_DESCRIPTOR(REPORT)` and parsing via `input_lib.hidParseReportDesc` before deciding boot protocol (correctly distinguishing QEMU `usb-tablet` absolute X/Y + relative wheel from `usb-mouse`), exposing `/dev/input/eventN` for every device while preserving M6 `/dev/ukbd0` + console TTY support.
- **H3 (`/dev/dsp`, `/dev/mixer`, `/dev/sndstat` + VirtIO Sound, Intel HDA, USB Audio):**
  - Verbatim FreeBSD 16 `sys/soundcard.h` imported via `./vb abi` with per-ISA `comptime` assertions on `AudioBufInfo` and `CountInfo` plus exact oracle-measured OSSv4 `oss_sysinfo`/`oss_audioinfo`/`oss_mixerinfo` offsets and ioctl command codes.
  - Pure Layer 2 `packages/lib/sound` ([`sound.vst`](../../packages/lib/sound/src/sound.vst), 487 LOC): strictly integer-only PCM format conversions (`AFMT_U8`, `AFMT_S16_LE`, `AFMT_S16_BE`, `AFMT_S24_LE`, `AFMT_S32_LE`), stereo volume scaling (`0..100` per channel), saturating `Int32` -> `Int16` multi-stream `vchan` mixer, checked fragment geometry, Intel HDA stream format / CORB verb / pin-config helpers, and USB Audio Class (UAC 1.0/2.0) descriptor parser (`uacParseConfig`).
  - Three zero-unsafe Layer 4 drivers under L3 leases and IOMMU DMA (`drivers.sound_core`):
    1. PCI `virtio-sound` ([`virtio_snd.vst`](../../packages/drivers/bus/src/virtio_snd.vst), `0x1af4:0x1059`, `vtsnd0` -> `pcm0`): `controlq` `PCM_INFO`/`SET_PARAMS`/`PREPARE`/`START`/`STOP`/`RELEASE` + `txq`/`rxq` streaming.
    2. PCI Intel HD Audio ([`hda.vst`](../../packages/drivers/bus/src/hda.vst), class `0x04/0x03`, `hdac0` -> `pcm1`): `GCTL.CRST` reset, `STATESTS` codec discovery, CORB/RIRB verb enumeration (AFG/DAC/ADC/Pin config), and BDL DMA streaming.
    3. USB Audio Class (`xhci.vst`, `uaudio0` -> `pcm2`): UAC descriptor parsing, alternate interface selection, and PCM playback/capture.
  - Zero-unsafe Layer 5 OSS service ([`packages/services/sound/src/sound_svc.vst`](../../packages/services/sound/src/sound_svc.vst)) exposing `/dev/dsp`, `/dev/dspN`, `/dev/mixer`, `/dev/mixerN`, and `/dev/sndstat`, with concurrent multi-client `vchan` mixing, full-duplex playback/capture, `poll(2)`/`kqueue(2)`, FreeBSD `SNDCTL_DSP_*`/`SOUND_MIXER_*`/OSSv4 ioctls, and `hw.vb.input.*`/`hw.vb.sound.*`/`hw.snd.*`/`debug.vb.{input,sound}.unbind` sysctls.

## Verification Results (2026-12-31)

| Check | Result |
|---|---|
| `./vb check` | PASS (37 kernel packages, exact 3-ISA `unsafe-audit.tsv` match — **0 new unsafe discharges**, 5/5 `.ko` impls at 0 unsafe, SPDX, `.S` placement, doc links, `forbid` ceilings) |
| `./vb abi --check` | PASS (380 verbatim FreeBSD headers, 98 errnos, 494 syscalls, 577 ioctls verified across 3 ISAs) |
| `tests/host_h` (unit + 50k fuzz) | PASS (`input_lib` + `sound_lib` unit tests + 25,000 HID descriptor/report fuzz + 25,000 UAC/HDA/PCM fuzz = 50,000 iterations, 0 panics) |
| `check/` stateless model checker | PASS (**25/25 clean models, 34/34 planted bugs caught** including Models 24 `evdev-grab-unbind` & 25 `sound-vchan-dma-unbind`) |
| `./vb avtest` (`amd64`, `arm64`, `riscv64`) | PASS on all 3 ISAs: 6 `/dev/input/event0..5` (`QEMU Virtio Keyboard/Mouse/Tablet` + `USB HID Keyboard/Mouse/Tablet`), `EVIOC*` + `EVIOCGRAB` + `EVIOCREVOKE`, live HMP `sendkey`/`mouse_move`/`mouse_button` delivered via `kqueue`, `/dev/sndstat` listing `pcm0` (`VirtIO Sound`) + `pcm1` (`Intel HD Audio`) + `pcm2` (`USB Audio Class`), full-duplex play/rec + mixer + `poll` + concurrent `/dev/dsp` `vchan` mixing, live open-FD forced unbinds of `virtio-mouse`, `pcm0`, `pcm1` returning `ENXIO` + `ledger_rem=0`, clean `halt -p` -> `VB_BOOT_OK` |
| Regressions (`./vb test`, `./vb metaltest`, `./vb modtest`) | PASS across `amd64`, `arm64`, and `riscv64` |
