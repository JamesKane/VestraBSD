# Milestone Retrospectives (Feedback to the Vestra Language Team)

Per [Charter D17](../charter.md#decisions), **no VestraBSD milestone is complete until its retrospective is published here.**

VestraBSD is both an operating system and a real-world, production-scale stress test for [Vestra](../../../../lang/Vestra/README.md) (`SPEC.md` and `vestrac`). Because `vestrac` is under active development — with known remaining compiler bugs on the macOS host and open target/runtime items — every milestone records structured, reproducible feedback for the language team.

## Rules for every retrospective

1. **Always pin the toolchain snapshot:** record the exact `../../lang/Vestra` git commit, host OS/architecture (`macOS` vs `Linux`), `vestrac` build mode, and targets built (`amd64`, `arm64`, `riscv64`).
2. **Separate compiler bugs from language ergonomics:**
   - **Compiler bugs** (where `vestrac` disagrees with `SPEC.md`, crashes, miscompiles, or fails on macOS/Linux/freestanding) get minimal self-contained `.vst` repros suitable for dropping directly into `../../lang/Vestra/compiler/RunTests/` or `conformance/`.
   - **Language ergonomics / spec friction** (where `SPEC.md` works as written but fights idiomatic kernel code) get concrete code comparisons against ModernBSD (C23) and a clear severity rating (P1 diagnostic/stdlib improvement vs P2 post-freeze RFD candidate).
3. **Record every workaround with a tracking ID** (`VB-WORKAROUND-<N>`) so workarounds can be deleted cleanly when the compiler fix lands.
4. **Capture what went well:** highlight which Vestra features genuinely eliminated bug classes, cut boilerplate, or outperformed C23 discipline macros, so the language team knows what to preserve and protect during future changes.

## Index

| Document | Scope | Date | Status |
|---|---|---|---|
| [TEMPLATE.md](TEMPLATE.md) | Standard template copied at the end of each milestone | 2026-12-30 | Active |
| [m0-baseline.md](m0-baseline.md) | Pre-M0 compiler & spec readiness baseline (day-0 audit of `vestrac` vs VestraBSD needs) | 2026-12-30 | Published |
| [m0-foundations.md](m0-foundations.md) | M0 Foundations (3-ISA `loader.efi` boot, ABI bridge, `foundation`, probes — 7 bugs & 4 ergonomic notes filed) | 2026-12-30 | Published |
| [m1-core-kernel.md](m1-core-kernel.md) | M1 Core kernel (3-ISA 4-CPU SMP, W^X MMU, ACPI/FDT graph, scheduler+PI, crash dumps, model checker — 0 ICEs, 2 minor bugs, 5 ergonomic notes) | 2026-12-30 | Published |
| [m2-first-program.md](m2-first-program.md) | M2 First program (syscalls, VM spaces/COW, processes/ELF/`ld-elf.so.1`, VFS/tmpfs/devfs/pipes/TTY, `/rescue/init` & `/rescue/sh` exact oracle match on 3 ISAs — 0 ICEs, P1 stack-slot coloring feedback) | 2026-12-30 | Published |
| [m3-disks-and-files.md](m3-disks-and-files.md) | M3 Disks and files (leases, `[Brand]` + `linear` DMA loans, zero-unsafe PCIe/virtio-blk/virtio-rng, GEOM, epoch namecache, page cache, crash-consistent UFS2 + ESP msdosfs, 3-ISA power-cut + stock `fsck_ffs` clean — 0 ICEs, 1 rank-2 forwarding bug `BUG-M3-01`) | 2026-12-30 | Published |
| [m4-multi-user.md](m4-multi-user.md) | M4 Multi-user (unmodified stock FreeBSD 16.0-CURRENT boot to `login:` on 3 ISAs, job control/PTYs, kqueue/inotify, umtx/`libthr`, sysctl projections, `lib/auth` + Capsicum/`pdfork`, AF_UNIX + `SCM_RIGHTS` cycle GC + `lo0`/NETLINK, `check/` 15/15 & 22/22 — 0 ICEs, 0 new compiler bugs, 66.4% zero-unsafe across 47.8k kernel LOC) | 2026-12-30 | Published |
| [m5-network.md](m5-network.md) | M5 Network (`unique struct Packet`, `lib/netparse` + BPF VM, `lib/tcp` NewReno/CUBIC, `virtio-net`, `NetStack`, `/dev/bpf`, `dhclient`/`fetch`/`pkg`/`tcpdump` oracle parity, dual-VM 5% loss+reorder TCP on 3 ISAs — **0 new unsafe entries**, 74.2% zero-unsafe across 58.3k kernel LOC, 1 MIR rule 10 ICE `BUG-M5-01`) | 2026-12-30 | Published |
| [m6-first-metal.md](m6-first-metal.md) | M6 First metal (native zero-unsafe ACPI AML + 50k fuzz, Intel VT-d / AMD-Vi / ARM SMMUv3 IOMMUs, zero-unsafe NVMe / Intel `e1000e`+`igb`+`igc` / Realtek `rge` / USB 3.0 xHCI + `ukbd0` + `da0` / SDHCI / Platform Bus + SCMI v2.0, capacity/thermal scheduler, 3-ISA `./vb metaltest` + interleaved `./vb bench` + `./vb metalimg` — **0 ICEs, 0 new compiler bugs**, 75.7% zero-unsafe across 65.9k kernel+check LOC, 0 unsafe across all 6 metal drivers) | 2026-12-30 | Published |
| [track-k-modules.md](track-k-modules.md) | Track K1 Native Vestra `.ko` modules (3-ISA ELF64 `ET_DYN` linker, `loader.efi` preload, strict W^X + icache sync, 7-dimension ABI-hash enforcement, `@visibility(.protected)` descriptor export, 12 `kld*`/`mod*` syscalls, dynamic cdev/VFS/PCI registries, 5 zero-unsafe `.ko` modules, 50k ELF fuzz, 3-ISA `./vb modtest` with 4-thread driver & FS forced unload stress — **0 ICEs, 2 compiler bugs found & fixed in `5983672`, 0 workarounds**) | 2026-12-31 | Published |
| [track-h-input-sound.md](track-h-input-sound.md) | Track H Input, USB HID, & OSS Sound (`lib/input` + `lib/sound`, VirtIO Input, multi-device xHCI USB HID, VirtIO Sound, Intel HDA, USB Audio Class, `/dev/input/event*` evdev + `EVIOCGRAB`/`EVIOCREVOKE` + `kqueue`, `/dev/dsp*`/`/dev/mixer*`/`/dev/sndstat` + integer `vchan` mixing, 50k fuzz, `check/` 25/25 & 34/34, 3-ISA `./vb avtest` with live HMP input & open-FD forced unbinds — **0 new unsafe discharges, 0 ICEs, 0 compiler bugs, 0 workarounds**) | 2026-12-31 | Published |
| [track-g1-g2-drm.md](track-g1-g2-drm.md) | Track G1–G2 Native DRM Core, UEFI GOP `simpledrm`, Engine Buffers, `linear struct FenceCompleter`, `FenceSignalCtx`, `WwMutex`, `dma-buf` (`mmap` + `SCM_RIGHTS`), `sync_file` (`SYNC_IOC_MERGE` + `kqueue`), binary/timeline syncobjs, & PCI `virtio-gpu` (2D + 3D/Venus, real `controlq` + IOMMU), 14/14 probes, 50k fuzz, `check/` 27/27 & 36/36, 3-ISA `./vb drmtest` — **0 new unsafe discharges across 5,016 LOC [77.0% kernel zero-unsafe], 0 ICEs, 0 compiler bugs, 0 workarounds** | 2026-12-31 | Published |
| `m7-power-proof.md` | M7 Power proof (`PowerHold`/`LiveRegs`, islands, thermal budgets, D12 bar) | TBD | Planned |
