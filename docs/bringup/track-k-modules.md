# Track K1 Bring-Up Report: Native Vestra Loadable Kernel Modules (`.ko`)

- **Date:** 2026-12-31
- **Architectures:** `amd64` (QEMU `q35`/KVM), `arm64` (QEMU `virt` GICv3), `riscv64` (QEMU `virt`)
- **Compiler:** `vestrac` (`265b00e`, zero compiler workarounds)
- **Design & LLD:** [15-modules.md](../design/15-modules.md), [module-linking.md](../lld/module-linking.md)

## 1. Architecture Delivered

Track K1 implements native, strictly zero-unsafe Vestra loadable kernel modules (`.ko`) across all three architectures using unmodified FreeBSD 16 `loader.efi`, `kldload(8)`, `kldstat(8)`, `kldunload(8)`, `mount(8)`, and `umount(8)`, with zero C KPI (`ckpi`) and zero foreign binary module support (`kern.vb.foreign_modules == ""`):

| Layer | Package / Artifact | Responsibility | Unsafe Discharges |
|---|---|---|---|
| L0 | `packages/foundation/src/kapi.vst`, `kld_abi_hash.vst`, `sync.vst` | Pure-data `@repr(C) ModuleHeader`, `Kapi`, `ModuleOps`, deterministic per-ISA SHA-256 ABI hash, `RANK_KLD = 24` | 0 (`forbid` all 4) |
| L1 | `packages/arch/src/mmu_ops.vst`, `boot_info.vst` | Cross-ISA `archIcacheSync` (`dc cvau`/`ic ialluis` on `arm64`, `fence.i` + SBI `remote_fence_i` on `riscv64`) and `loader.efi` preloaded `.ko` capture (`MODINFOMD_ELFHDR`/`DYNAMIC`/`SHDR`) | +2 (`arm64`/`riscv64` icache sync) |
| L2 | `packages/lib/kld/src/kld.vst` | ELF64 `ET_DYN` & preloaded parser, strict W^X segment validator, `.dynamic`/`.dynsym`/`.dynstr`/`DT_HASH`/`DT_RELA` parser, `ModuleHeader` validator, 3-ISA relocations | 0 (`forbid` all 4) |
| L3 | `packages/core/src/kld.vst`, `mem_kspace.vst` | `kmapProtect` (W^X lock + icache sync + cross-CPU TLB shootdown), batched `kmapEnd`, ELF64 kernel linker, dependency graph, reverse-dep `EBUSY`, 10-step lease-gated unload | 31 audited L3 discharges |
| L4 | `packages/drivers/bus/src/pci.vst` | Lease-gated dynamic PCI driver registration (`pciRegisterDriver`/`pciUnregisterDriver`) | 0 (`forbid` all 4) |
| L5 | `packages/services/vfs/src/vnode.vst` | Lease-gated dynamic cdev (`/dev/*`) and dynamic VFS filesystem (`FS_DYN`) registries with `Gate`-protected R/W/ioctl/mount/unmount/quiesce | 0 (`forbid` all 4) |
| L6 | `packages/contract/syscall/src/kld_ops.vst`, `io_ops.vst`, `m4_ops.vst`, `sysctl.vst`, `dispatch.vst` | All 12 `kld*`/`mod*` syscalls (`300..309`, `337`, `444`), dynamic `nmount(2)`/`unmount(2)`/`statfs(2)`/`getfsstat(2)`, dynamic cdev `ioctl(2)`, RW `kern.module_path`, `kern.vb.foreign_modules`, `kern.vb.modules.*` | 0 (`forbid` all 4) |
| L7 | `ld/module.ld`, `modules/vb_ko_rt/`, `modules/vb_*` | 3-segment W^X ELF64 `ET_DYN` linker script (`-z defs`), freestanding `.ko` runtime, 5 reference `.ko` modules | **0 across all 5 `impl.vst`** |

## 2. Reference `.ko` Modules & Artifact Sizes

All five reference `.ko` modules compile with `vestrac` (`pie = true`, `nofp = true`), link with `ld.lld -shared -Bsymbolic -z now -z defs --hash-style=sysv -T ld/module.ld`, and pass `CheckModule` (strict W^X `R`/`RX`/`RW` segments, `PT_DYNAMIC`, `DT_HASH`, exported `__vb_module_desc`, zero undefined symbols, zero `.init_array`/soft-float/libc):

| Module | Kind | `amd64` | `arm64` | `riscv64` | Role Verified |
|---|---|---|---|---|---|
| `vb_preload_drv.ko` | Driver | 11 KiB (3 pg) | 11 KiB (3 pg) | 12 KiB (3 pg) | Preloaded by `loader.efi` (`loader.conf`), `/dev/vb_preload0` R/W/ioctl, clean unload |
| `vb_sample_drv.ko` | Driver | 11 KiB (3 pg) | 11 KiB (3 pg) | 12 KiB (3 pg) | Dynamic `/dev/vb_kmod0`, exports `vb_sample_drv_ping`, 4-thread stress unload + reload |
| `vb_dep_drv.ko` | Driver | 11 KiB (3 pg) | 11 KiB (3 pg) | 11 KiB (3 pg) | Depends on `vb_sample_drv`, cross-module call (`1042`/`2042`), reverse-dep `EBUSY` |
| `vb_sample_fs.ko` | FS (`vbfs`) | 100 KiB (25 pg) | 100 KiB (25 pg) | 101 KiB (25 pg) | Dynamic VFS mount/I/O/readdir/statfs, `EBUSY` unload, 4-thread forced `kldunload -f` + reload |
| `vb_bad_abi.ko` | Misc | 9.9 KiB (3 pg) | 9.9 KiB (3 pg) | 11 KiB (3 pg) | Inverted `abiHash` (`~vbModuleAbiHash()`); rejected with `ENOEXEC` pre-relocation |

## 3. Verification Results Across All 3 ISAs

### Host Unit Tests, 50k ELF Fuzzer & Stateless Model Checker (`./vb test`)

- **`tests/host_k`:** Validated synthetic 3-segment W^X `ET_DYN` + preloaded ELF64 parsing, relocation patching (`R_X86_64_RELATIVE`, `R_AARCH64_RELATIVE`, `R_RISCV_RELATIVE`), W^X/machine/`ET_EXEC`/ABI-header rejection, plus **50,000 malformed-ELF fuzz iterations** across all 3 ISAs (caught and fixed an out-of-bounds `.dynsym` `st_value` conversion edge case in `kldFindExportedSym` during bring-up).
- **`check/`:** Added **Model 22 (`kld-load-unload-race`)** (2 planted bugs: free-before-drain, ignore-dep-refs) and **Model 23 (`kld-fs-mount-unload`)** (1 planted bug: unmap-before-drain) -> **23/23 clean models passed, 31/31 planted bugs caught**.

### 3-ISA QEMU Verification (`./vb modtest`)

| ISA | Preload (`loader.efi`) | `vb_bad_abi` Rejection | `kldsym` + Cross-Mod + `EBUSY` | 4-Thread Driver Unload Stress | 4-Thread FS `kldunload -f` Stress | `last_unload_ledger_rem` | Stock `kld*` CLI + `halt -p` |
|---|---|---|---|---|---|---|---|
| `amd64` | PASS (`id=2`) | `ENOEXEC` (`rej=1`) | PASS (`1042`/`2042`, `EBUSY`) | 2,862 ops -> 4/4 `ENXIO` | 2,750 ops -> 4/4 `ENXIO` | `0` | PASS (`VB_BOOT_OK`) |
| `arm64` | PASS (`id=2`) | `ENOEXEC` (`rej=1`) | PASS (`1042`/`2042`, `EBUSY`) | 2,898 ops -> 4/4 `ENXIO` | 3,220 ops -> 4/4 `ENXIO` | `0` | PASS (`VB_BOOT_OK`) |
| `riscv64` | PASS (`id=2`) | `ENOEXEC` (`rej=1`) | PASS (`1042`/`2042`, `EBUSY`) | 1,854 ops -> 4/4 `ENXIO` | 1,386 ops -> 4/4 `ENXIO` | `0` | PASS (`VB_BOOT_OK`) |
