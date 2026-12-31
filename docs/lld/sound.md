# LLD: Zero-Unsafe OSS Sound Subsystem & Drivers (`sound`)

*Status: Accepted (2026-12-31). Track: H (H3). Triggers: **I** (shared PCM/mixer driver interface), **C** (concurrent vchan writers vs DMA IRQ vs unbind), **P** (structural port of FreeBSD OSS `/dev/dsp` & `/dev/mixer` contract).*

## 1. Purpose and Scope

Implement a 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`), strictly zero-floating-point (`[build] nofp = true`) audio subsystem implementing FreeBSD 16's OSS `/dev/dsp`, `/dev/dspN`, `/dev/mixer`, `/dev/mixerN`, and `/dev/sndstat` contract, backed by three Layer 4 drivers under L3 leases and IOMMU DMA:

1. PCI `virtio-sound` (`0x1af4:0x1059`, `vtsnd0` -> `pcm0`).
2. PCI Intel HD Audio (`class 0x04/0x03`, `hdac0` -> `pcm1`).
3. USB Audio Class (`class 0x01/0x01` + `0x01/0x02` on xHCI, `uaudio0` -> `pcm2`).

## 2. Vestra Types & Tagged States

- **Layer 2 (`packages/lib/sound`, `module sound_lib`, `forbid RawMemory, Mmio, Asm, Extern`):**
  - `public enum SoundBackendKind { case virtio; case hda; case usb }`
  - `public enum SoundStreamState { case idle; case prepared; case running; case draining; case dead }`
  - `public struct PcmParams { public var format: UInt32; public var rateHz: UInt32; public var channels: UInt8; public var fragSize: UInt32; public var fragCount: UInt32 }`
  - Supports `AFMT_U8`, `AFMT_S16_LE`, `AFMT_S16_BE`, `AFMT_S24_LE`, `AFMT_S32_LE`, 1–2 channels, 8000–192000 Hz (default 48000 Hz, `AFMT_S16_LE`, 2 ch), power-of-two `fragSize` in `[256, 16384]`, `fragCount` in `[2, 32]`.
  - Pure integer gain scaling (`0..100` packed as `(right << 8) | left`) and saturating `Int32` accumulation into `Int16` for multi-client `vchan` mixing.
  - Intel HDA encoders/parsers (`hdaEncodeFmt`, `hdaMakeVerb`, `hdaParsePinCfg`) and USB Audio Class (UAC 1.0/2.0) configuration descriptor parser (`uacParseConfig`).

## 3. Package & Module Boundaries

- **L6 ABI (`packages/contract/abi`):**
  - Verbatim FreeBSD 16 `sys/soundcard.h` imported via `./vb abi`.
  - `@repr(C)` `AudioBufInfo`, `CountInfo`, `OssSysinfo`, `OssAudioinfo`, `OssMixerinfo` with per-ISA `comptime` layout assertions in `packages/contract/abi/src/av_layouts.vst`.
- **L2 (`packages/lib/sound`):** Pure integer PCM converters/mixers, `PcmRing`, HDA & UAC helpers.
- **L4 (`packages/drivers/bus`):**
  - `drivers.sound_core`: `SoundDevDesc`, `SoundOps` (`configure`, `start`, `stop`, `play`, `capture`, `setMixer`), registry, unbind dispatch, stats.
  - `drivers.virtio_snd`: VirtIO 1.0 modern PCI Sound (`controlq`, `eventq`, `txq`, `rxq`), `PCM_INFO`/`SET_PARAMS`/`PREPARE`/`START`/`STOP`/`RELEASE`, coherent IOMMU DMA, MSI-X/INTx, 10-step lease teardown.
  - `drivers.hda`: Intel HDA (`GCTL.CRST`, `STATESTS`, CORB/RIRB verbs, AFG/DAC/ADC/Pin config, BDL DMA streaming), 10-step lease teardown.
  - `drivers.xhci`: USB Audio Class enumeration via `sound_lib.uacParseConfig`, alternate streaming interface selection, PCM playback/capture registration (`uaudio0`).
- **L5 (`packages/services/sound`, `module svc_sound.sound_svc`, `forbid RawMemory, Mmio, Asm, Extern`):**
  - Per-device OSS audio engine supporting up to 8 concurrent `vchan` clients per `pcmN`, full-duplex playback & capture rings, mixer channels (`VOLUME`, `PCM`, `MIC`, `RECLEV`, `IGAIN`, `OGAIN`, `RECSRC`), `/dev/sndstat` FreeBSD-format text generator, `read(2)`/`write(2)`/`poll(2)`/`kqueue(2)`.
- **L6 (`packages/contract/syscall/src/{av_ops.vst,io_ops.vst,sysctl.vst}`, `packages/services/vfs/src/{fd.vst,vnode.vst}`):**
  - `/dev/dsp`, `/dev/dspN`, `/dev/mixer`, `/dev/mixerN`, and `/dev/sndstat` in `devfs`.
  - FreeBSD OSS ioctl groups `'P'`, `'M'`, `'X'`.
  - Sysctls: `hw.snd.{default_unit,verbose,maxautovchans}`, `hw.vb.sound.{devices,virtio_snd,hda,usb_audio,frames_played,frames_captured,last_unbind_ledger_rem}`, `debug.vb.sound.unbind`, `dev.pcm.<N>.%desc`.

## 4. Capability Rows, Ownership, & Lock Ordering

- `sync.RANK_SOUND = 23` guards L5 DSP/mixer state and software rings (strictly below L4 driver locks `RANK_VIRTIO_SND = 35`, `RANK_HDA = 35`, `RANK_XHCI = 35`).
- Driver I/O callbacks (`play`, `capture`, `configure`, `start`, `stop`) enter the driver's `linear struct GateToken` via `lease.leaseEnter(lid)` with `defer { lease.leaseLeave(gateTok) }`, preventing hardware access after lease teardown.
- `svc_sound` never holds `gSound` across blocking driver calls or `event.eventWakeAll()`.

## 5. Failure Handling

- `SNDCTL_DSP_SETFMT`/`SPEED`/`CHANNELS`/`SETFRAGMENT` negotiate to closest supported values or return `errno.EINVAL` for invalid requests.
- Playback underruns emit silence; capture overruns drop oldest unread frames and increment `xruns`.
- Forced unbind with open `/dev/dspN` or `/dev/mixerN` FDs marks all clients dead, wakes waiters, returns `errno.ENXIO`, and leaves `ledger_rem == 0`.

## 6. Verification Plan

- `tests/host_h`: unit tests + 50,000-iteration fuzz campaign covering UAC descriptor parsing, HDA verb/format/pin-cfg helpers, PCM conversions, volume scaling, and saturating `vchan` mixing.
- `check/` Model 25 (`sound-vchan-dma-unbind`): concurrent OSS writes, DMA completion IRQ, and forced unbind (planted bug caught).
- 3-ISA QEMU `./vb avtest` (`amd64`, `arm64`, `riscv64`): `virtio-sound-pci`, `intel-hda` + `hda-duplex`, `usb-audio` (`-audiodev none,id=snd0`), verifying `/dev/sndstat`, `/dev/dsp*`, `/dev/mixer*`, OSSv4 `SYSINFO`/`AUDIOINFO`/`MIXERINFO`, full-duplex playback/capture, concurrent `vchan` mixing, `poll`, and live open-FD forced unbinds (`ENXIO` + `ledger_rem == 0`).

## 7. Non-Goals

- Floating-point DSP pipelines or arbitrary-ratio polyphase FIR resampling.
- Raw MIDI sequencer (`/dev/midi*`) and legacy ISA SoundBlaster/AC97 hardware.
