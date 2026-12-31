# LLD: Native Vestra Kernel Module Linking (`module-linking`)

*Track K1 — Accepted before coding (2026-12-31).*  
*Derived in architectural structure from ModernBSD's `docs/lld/module-linking.md` (BSD-2-Clause) and adapted to Vestra's `forbid`, `linear`, `pie = true`, and capability system.*

Triggers: **I** (shared interface for all loadable drivers, filesystems, GEOM classes, and future GPU `.ko` modules), **C** (concurrent `kldload`/`kldunload`, cross-module dependency graphs, open-FD/active-mount teardown races).

---

## 1. Goals and Non-Goals

### Goals
- Load and unload standard **ELF64 `ET_DYN` (`.ko`)** native Vestra kernel modules on `amd64`, `arm64`, and `riscv64` via:
  1. Stock FreeBSD `loader.efi` preloading (`/boot/loader.conf`: `<name>_load="YES"`), and
  2. Runtime FreeBSD syscalls (`kldload(2)`, `kldunload(2)`, `kldunloadf(2)`, `kldfind(2)`, `kldnext(2)`, `kldstat(2)`, `kldfirstmod(2)`, `kldsym(2)`, `modfind(2)`, `modnext(2)`, `modfnext(2)`, `modstat(2)`).
- Enforce a strict **build-time 64-bit interface fingerprint (`VB_MODULE_ABI_HASH`)** covering compiler version, target, processor baseline, stack factor, fiber reserve, build settings, and every type shared through `foundation.kapi`; refuse mismatched `.ko` binaries with `ENOEXEC` before relocating or executing any module code.
- Enforce **strict W^X** across all 3 ISAs: map `RW` during segment copy and relocation, synchronize instruction caches (`archIcacheSync` on `arm64`/`riscv64`), and lock segments down to `PROT_RO` / `PROT_RX` / `PROT_RW` via `kmapProtect` with cross-CPU TLB shootdown before calling module entry or attach callbacks.
- Enforce **strictly zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`)** on every loadable L4/L5 `.ko` driver and filesystem implementation! Because Vestra `fn(...)` values passed via `foundation.kapi.Kapi` require zero `Extern` capability, loadable `.ko` modules achieve the exact same zero-unsafe discipline as built-in L4/L5 packages (`vestrac audit --unsafe` reports **0** unsafe discharges in module implementations).
- Enforce **lease-based unloading**: every loaded module owns a kernel `Lease` (`core.lease`); every registered character device (`devfs`), dynamic VFS filesystem, or dynamic PCI driver binding is tracked in the module's lease ledger. Unload verifies reverse dependencies (`depRefs == 0`), runs quiesce (`EBUSY` unless `LINKER_UNLOAD_FORCE`), closes gates, drains in-flight callers, empties the ledger (`ledger_rem == 0`), and only then unmaps and frees the `.ko`'s text/data pages.
- Provide a reusable `build_modules_isa()` + `CheckModule` verifier in `tools/vb/build_kernel.py` so future large loadable GPU drivers (`radeon.ko`, `msm.ko`, `nvidia.ko`, `i915.ko`) and filesystems compile as native Vestra `.ko` modules cleanly.

### Explicit Non-Goals
- Loading stock FreeBSD `.ko` binaries or FreeBSD's legacy in-kernel KPI (`docs/design/15-modules.md`).
- Building `ckpi` or accepting any foreign/CDDL module.
- Supporting `ET_REL` object modules (FreeBSD `loader.efi` supports `ET_DYN` uniformly across all 3 ISAs, and `vestrac` `pie = true` emits clean 64-bit PIC code across `amd64`, `arm64`, and `riscv64`).
- Replacing `SPEC.md` §13.4 `loadable` images permanently: once `vestrac` implements §13.4 `loadable` images, Track K's `core.kld` + `foundation.kapi` cleanly transitions to `Image.check`/`Image.adopt` while preserving the FreeBSD `kld*` contract and lease-based unload.

---

## 2. Architecture & Layer Placement

| Layer | Package / File | Unsafe Ceiling | Responsibility |
| :--- | :--- | :--- | :--- |
| **L0** | `packages/foundation/src/sync.vst` | 0 added | `RANK_KLD = 24` lock rank |
| **L0** | `packages/foundation/src/kapi.vst`, `kld_abi_hash.vst` | **0** (`forbid` all 4) | `@repr(C)` `ModuleHeader` (`.vb_module`), `ModuleOps`, `ModCdevOps`, `ModFsOps`, `ModPciDriver`, `Kapi` safe function-pointer table, build-time `VB_MODULE_ABI_HASH` |
| **L1** | `packages/arch/src/mmu_ops.vst` | tracked in `unsafe-audit.tsv` | `archIcacheSync(va, len)` (`amd64` fence; `arm64` `dc cvau` + `ic ialluis`; `riscv64` `fence.i` + SBI `remote_fence_i`) |
| **L1** | `packages/arch/src/boot_info.vst` | existing | Capture up to 16 `loader.efi`-preloaded ELF64 `.ko` modules (`MODINFO_NAME/TYPE/ADDR/SIZE`, `MODINFOMD_ELFHDR/DYNAMIC/SHDR`) |
| **L2** | `packages/lib/kld/` | **0** (`forbid` all 4) | Pure bounds-checked ELF64 `ET_DYN` file & preloaded parser, strict 3-segment W^X planner, `PT_DYNAMIC`/`.dynsym`/`.dynstr`/`DT_HASH`/`DT_RELA`/`DT_JMPREL` validator, `ModuleHeader` parser, 3-ISA relocation engine, and `KldState` machine (host-tested + 50k-iteration fuzzer) |
| **L3** | `packages/core/src/mem_kspace.vst` | existing | `kmapProtect(va, pages, prot)` (leaf PTE update + `archIcacheSync` on `PROT_RX` + cross-CPU shootdown) and arbitrary-size batched `kmapEnd()` |
| **L3** | `packages/core/src/kld.vst` | audited L3 only | Module table (`gKldLock` + `gKldOpLock`), kernel symbol table, ABI-hash gate, dependency graph (`depRefs`), W^X mapping, `e_entry` invocation, cross-module symbol lookup/call, lease-based unload, preloaded module attachment |
| **L4** | `packages/drivers/bus/src/pci.vst` | **0** (`forbid` all 4) | Dynamic PCI driver registry (`pciRegisterDriver` / `pciUnregisterDriver`) binding unclaimed PCI devices under the module's lease |
| **L5** | `packages/services/vfs/src/vnode.vst` | **0** (`forbid` all 4) | Lease-gated dynamic cdev registry (`devfsRegisterCdev` / `devfsUnregisterCdev`), dynamic VFS filesystem registry (`vfsRegisterFs` / `vfsUnregisterFs` / `vfsMountDynamic` / `vfsForceUnmountByFs`), and `kld_svc` VFS `.ko` loader bridge |
| **L6** | `packages/contract/syscall/src/{dispatch,m4_ops,io_ops,sysctl}.vst` | **0** (`forbid` all 4) | Full `kld*`/`mod*` syscalls, dynamic `nmount(2)` dispatch, dynamic cdev `read`/`write`/`ioctl`, `kern.module_path`, `kern.vb.foreign_modules`, `kern.vb.modules.*` sysctls |
| **L7** | `ld/module.ld`, `modules/vb_ko_rt/`, `modules/vb_*` | 0 in driver/FS modules | 3-segment W^X module linker script, tiny L7 `.ko` entry runtime (panic handler + freestanding mem primitives + `.vb_module` header + `vb_ko_entry`), and 5 reference zero-unsafe `.ko` modules |

---

## 3. ELF64 `.ko` Binary Format & Relocations

Each `.ko` package builds with `vestrac build --release --emit-object` using `[[image]] kind = "program", entry = "vb_ko_entry", pie = true` (which produces 64-bit `LLVMRelocPIC` with `no-jump-tables` and relative witness tables across `amd64`, `arm64`, and `riscv64`) and links with:

`ld.lld -shared -Bsymbolic -z now --hash-style=sysv -z max-page-size=0x1000 --allow-shlib-undefined -T ld/module.ld`

- **Segment 0 (`PT_LOAD`, `PF_R`):** `FILEHDR PHDRS`, `.hash`, `.dynsym`, `.dynstr`, `.rela.dyn`, `.rela.plt`, `.vb_module` (exported via `@symbol("__vb_module_desc") @visibility(.protected)` so references inside the `.ko` stay direct while `.dynsym` exposes the descriptor), `.rodata` → `PROT_RO`.
- **Segment 1 (`PT_LOAD`, `PF_R|PF_X`, 4 KiB aligned):** `.text`, `.plt` → `PROT_RX` after `archIcacheSync`.
- **Segment 2 (`PT_LOAD`, `PF_R|PF_W`, 4 KiB aligned):** `.data.rel.ro`, `.dynamic`, `.got`, `.got.plt`, `.data`, `.bss` → `PROT_RW`.

### Supported ELF64 Relocations (`DT_RELA` and `DT_JMPREL`)

| ISA | Relocation | Code | Formula |
| :--- | :--- | :--- | :--- |
| `amd64` (`EM_X86_64 = 62`) | `R_X86_64_NONE` | 0 | no-op |
| | `R_X86_64_64` | 1 | `*(u64 *)P = S + A` |
| | `R_X86_64_GLOB_DAT` | 6 | `*(u64 *)P = S` |
| | `R_X86_64_JUMP_SLOT` | 7 | `*(u64 *)P = S` |
| | `R_X86_64_RELATIVE` | 8 | `*(u64 *)P = B + A` |
| `arm64` (`EM_AARCH64 = 183`) | `R_AARCH64_NONE` | 0 | no-op |
| | `R_AARCH64_ABS64` | 257 | `*(u64 *)P = S + A` |
| | `R_AARCH64_GLOB_DAT` | 1025 | `*(u64 *)P = S + A` |
| | `R_AARCH64_JUMP_SLOT` | 1026 | `*(u64 *)P = S + A` |
| | `R_AARCH64_RELATIVE` | 1027 | `*(u64 *)P = B + A` |
| `riscv64` (`EM_RISCV = 243`) | `R_RISCV_NONE` | 0 | no-op |
| | `R_RISCV_64` | 2 | `*(u64 *)P = S + A` |
| | `R_RISCV_RELATIVE` | 3 | `*(u64 *)P = B + A` |
| | `R_RISCV_JUMP_SLOT` | 5 | `*(u64 *)P = S` |

---

## 4. Pure-Data `.vb_module` Header, `invokeKoEntry` Trust Boundary, & `VB_MODULE_ABI_HASH`

Because Vestra forbids function pointers inside `comptime` `static` initializers (evaluated in `check` as of `vestrac 5983672`), the module descriptor cleanly splits into:
1. **`ModuleHeader` (`@repr(C)` pure data in `.vb_module`, exported via `@symbol("__vb_module_desc") @visibility(.protected)`):**
   - `magic: UInt32` (`0x5642_4b4d`, `"VBKM"`), `descVersion: UInt32` (`1`), `abiHash: UInt64` (`VB_MODULE_ABI_HASH`), `modVersion: UInt32`, `kind: UInt8` (`MOD_MISC/DRIVER/FS/GEOM/PROTO/MAC`), `flags: UInt8`, `depCount: UInt16`, `name: [48]UInt8`, `deps: [8][48]UInt8`.
   - Zero embedded pointers: `core.kld` validates `magic`, `descVersion`, `abiHash`, `name`, and `deps` **before** relocating or executing any instruction in the `.ko`.
2. **`vb_ko_entry` (`e_entry` in `RX` text, invoked by `core.kld.invokeKoEntry`):**
   - `invokeKoEntry` loads a native Tier-V Vestra `fn(kapi.Kapi, inout kapi.ModuleOps) -> UInt64` from raw memory (`with RawMemory`) and invokes it across two separately compiled `pie = true` images (`kernel` and `<mod>.ko`). The compiler performs **zero** cross-image ABI checks at that cast.
   - Therefore, before `invokeKoEntry` is ever called, `core.kld` MUST verify:
     1. `entryOff` lies strictly within an executable, non-writable (`PF_X && !PF_W`) `PT_LOAD` segment (`kldlib.kldEntryInExecSegment`), segments are W^X-locked (`PROT_RO`/`PROT_RX`/`PROT_RW`), and `archIcacheSync` has completed.
     2. `hdr.abiHash == foundation.kld_abi_hash.vbModuleAbiHash()` (`kldlib.kldVerifyAbiHash`), where `KldAbiFingerprint` hashes **all seven** cross-image Tier-V ABI dimensions (mirroring SPEC §13.1 image records):
        - **Compiler version:** `vestrac --version` + Vestra compiler git commit SHA (or binary digest).
        - **Target:** target name (`vestrabsd-{amd64,arm64,riscv64}`), `base`, `os`, `guard-size`, and `thread-local` from `packages/platform/Vestra.toml`.
        - **Processor baseline:** target `cpu` / ISA baseline (`x86-64`, `armv8.2-a`, `rv64gc-lp64d`).
        - **Stack factor:** `[profile.release].stack-factor` (checked identical between kernel and all `.ko` manifests).
        - **Fiber reserve:** `[[target]].fiber-reserve` (default `4096`).
        - **Build settings:** `[build].nofp`, profile (`release`), `optimize`, `debug-info`, `[[image]].kind` (`"program"`), and `pie = true` (checked identical between kernel and all `.ko` manifests).
        - **Every type shared through `foundation.kapi`:** SHA-256 of `packages/foundation/src/kapi.vst` (field names, signatures, `read`/`inout` modes, constants) **plus** a pure `comptime` `Type.of(T)` size/alignment/field-offset digest (`kldKapiTypesDigest()`) over all 9 shared types (`ModuleHeader`, `ModCdevOps`, `ModFsStat`, `ModFsDirent`, `ModFsOps`, `ModPciDriver`, `ModExportSym`, `Kapi`, `ModuleOps`).
   - Any mismatch in any of the seven dimensions changes `abiHash` and causes `core.kld` to refuse the `.ko` with `ENOEXEC` before any relocation or execution.
   - `vb_ko_entry` populates `ModuleOps` (`attach`, `quiesce`, `detach`, `exports[]`) and receives `Kapi` (safe function-pointer table into L3/L4/L5 kernel services) so the module's driver/FS implementation (`src/impl.vst`) stays **100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`)**.

---

## 5. Locking, Lifetimes, & Unload Protocol

- **`gKldOpLock`** (`SleepLockHandle`): serializes `kldLoad`, `kldUnload`, and `kldAttachPreloaded` (never held across user-faulting copyin/copyout; acquired after copying path strings in L6).
- **`gKldLock`** (`RawSpinLock`, `RANK_KLD = 24`): protects `gKldFiles[]` for lock-fast queries (`kldNext`, `kldFind`, `kldStat`, `kldFirstMod`, `kldSym`, `modNext`, `modFNext`, `modFind`, `modStat`). Never held across `kmap*`, `leaseEnd`, VFS I/O, or module callbacks.
- **Unload protocol:**
  1. Reject `fileid == 1` (`EBUSY`), non-live (`ENOENT`), or `depRefs > 0` (`EBUSY`).
  2. Run FS quiesce (`EBUSY` if active mounts exist and `!force`; if `force`, force-unmount active mounts of that fstype and mark open vnodes dead so concurrent I/O receives `ENXIO`) and module `quiesce(leaseId, force)`.
  3. Transition state to `.unloading` (blocking new `kldsym` lookups and new dependents).
  4. Unregister exported symbols and run `leaseEnd(leaseId, cause: .detach)` (closes `Gate` → calls `detach` → drains all in-flight cdev/FS/PCI gate holders → revokes devfs/FS/PCI grants → checks `ledger_rem == 0`).
  5. Decrement `depRefs` on dependencies, unmap and free all `.ko` pages via `kmapEnd` (only when `ledger_rem == 0`!), and free slot.

---

## 6. Verification Plan

1. **Host tests & 50k fuzzer (`tests/host_k`):** ELF64 `ET_DYN` file & preloaded parser, W^X segment rejection, 3-ISA relocation math, `ModuleHeader` validation, ABI mismatch rejection, and 50,000 malformed-ELF fuzz iterations across `amd64`/`arm64`/`riscv64`.
2. **Stateless `check/` concurrency models:**
   - **Model 22 (`kld-load-unload-race`):** concurrent cdev I/O + dependent module load vs `kldunload` (2 planted bugs).
   - **Model 23 (`kld-fs-mount-unload`):** concurrent `mount` + active vnode read vs `kldunload` normal & force (1 planted bug).
3. **Live 3-ISA QEMU exit test (`./vb modtest` on `amd64`, `arm64`, `riscv64`):**
   - Stock `loader.efi` preloaded `vb_preload_drv.ko` via `/boot/loader.conf` (`vb_preload_drv_load="YES"`), verified via stock `kldstat -v` and `/dev/vb_preload0`, then unloaded cleanly via `kldunload`.
   - Strict ABI-hash rejection (`kldload vb_bad_abi` → `ENOEXEC`, `kern.vb.modules.abi_rejections >= 1`).
   - Dynamic `kldload vb_sample_drv` + `kldsym` lookup (`vb_sample_drv_ping`) + `kldload vb_dep_drv` (cross-module call + reverse-dependency `EBUSY` protection).
   - Driver unload under active 4-thread `/dev/vb_kmod0` I/O load → clean `ENXIO`, `ledger_rem == 0`, clean reload.
   - Filesystem (`vbfs`) load & unload under active 4-thread file I/O load → `EBUSY` on normal unload while mounted, forced `kldunload -f` under active load → clean drain & `ledger_rem == 0`, reload + R/W + clean `umount` + clean `kldunload`.
   - Stock FreeBSD `kldload(8)`, `kldstat(8)`, `kldunload(8)` CLI verification and `kern.vb.foreign_modules == ""`.
