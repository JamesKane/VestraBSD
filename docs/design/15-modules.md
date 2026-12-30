# 15 Kernel modules and foreign C code

**Purpose.** Define VestraBSD's native loadable kernel modules, how FreeBSD's module commands (`kldload`, `kldstat`, `loader.conf`) work for userland, how module loading coordinates with Vestra's `SPEC.md` §13.4 `loadable` image design, and the strict rules for accepting any foreign C module.

## Userland vs kernel boundary

- **Contract (kept):** `kldload(2)`, `kldunload`, `kldfind`, `kldnext`, `kldstat`, `kldsym`, `modfind`, `modstat`, `loader.conf` preloading (`<name>_load="YES"`), and FreeBSD's canonical module names (`pf`, `if_bridge`, `ufs`, `zfs`, etc.).
- **Not contract (replaced):** stock FreeBSD `.ko` binaries and FreeBSD's legacy in-kernel KPI. `/boot/kernel/` ships our kernel and our own modules under FreeBSD's names.

## Native Vestra modules (Track K)

Vestra's specification (`SPEC.md` §13.1, §13.3, §13.4) explicitly designs **Vestra-interface dynamic libraries and `loadable` images** with exact compiler-checked interface hashes, zero lazy stubs, and type-checked `Image.adopt(at:)` / `Image.find[F](name)` entry-point binding. However, dynamic linking is **not yet implemented in `vestrac`** (`../../lang/Vestra/docs/03-roadmap.md` §3.0).

VestraBSD handles this cleanly in two phases:

1. **M0–M4 (Built-in static kernel image):** All core drivers and filesystems are linked directly into `/boot/kernel/kernel` (`[[image]] kind = "program"`, `entry = "_start"`, `[build] nofp = true`). `kldstat` and `modstat` accurately report built-in modules.
2. **Track K (after M4 — `docs/lld/module-linking.md`):**
   - **Preferred path (if `vestrac` lands §13.4 `loadable` images):** Each `.ko` is a Vestra `loadable` image built against the kernel image's exported package interfaces (`core`, `foundation`, `services`). The kernel verifies the image's exact interface hashes via `Image.check` / `Image.adopt`, resolves its entry point, and registers its `DriverOps` / `FsOps` / `GeomClass` / `MacPolicy` protocols with full Vestra type, ownership, and capability preservation across the module boundary.
   - **Interim fallback (if §13.4 is still deferred when Track K starts):** Relocatable ELF64 `.ko` objects carrying a `@section(".vb_module")` `ModuleDesc` struct with a build-time interface hash and `@extern("C")` registration entry point, loaded by an audited L3 ELF64 kernel linker.

| Aspect | Design |
|---|---|
| Format | Vestra `loadable` ELF64 image (§13.4) or interim ELF64 `.ko`, preloaded by `loader.efi` or loaded at runtime by `kldload(2)` |
| Interface verification | Exact compiler/build interface hash verified before any module code runs — zero silent ABI drift |
| Unloading | Lease-based ending ([07](07-lifetimes.md)): every registration is a grant in the module's ledger; unload closes gates and drains all users before retiring registrations. (Note: under SPEC §13.4, `loadable` images are never unmapped so `StrConst` / `fn` pointers stay valid; Track K's LLD will reconcile unmapping vs pinned-image retention for `kldunload` and feed findings back to the Vestra team!) |
| Safety checks | Identical to built-in packages: L4 driver modules still declare `forbid RawMemory, Mmio, Asm, Extern` and pass `vestrac audit` |

## Foreign C modules (`ckpi`)

Foreign upstream C code (code not written in Vestra, or carrying a different licence such as CDDL) may run **only** if explicitly approved by a charter decision and isolated behind `packages/ckpi/` (using Vestra's `@extern("C")` Tier C boundary, `SPEC.md` §12.3):

**`ckpi` does not exist and is not built unless a foreign module is approved.**

Rules if one is ever accepted:
1. **Published shortlist:** each entry states why it is not native and what replaces it.
2. **Built from source:** never a binary blob; compiled against `ckpi`'s C headers with its own upstream tree untouched and patches listed.
3. **One-way boundary:** the foreign module calls `ckpi` (`@extern("C")`); VestraBSD reaches it exclusively through standard registered protocols (VFS, GEOM, cdev). No other kernel package may depend on `ckpi`, and `ckpi` is the sole L4 package permitted `Extern`/`RawMemory`.
4. **Licence separation:** CDDL or other upstream files never mix into BSD-2-Clause files. `ckpi` itself is BSD-2-Clause.
5. **Visibility:** `kldstat` and `kern.vb.foreign_modules` explicitly report loaded foreign modules.
6. **Removable:** deleting the foreign module deletes every `ckpi` entry only it required.

### Status of candidates

- **OpenZFS (CDDL):** fallback only if Z0 concludes native clean-room Vestra ZFS is infeasible (charter D6).
- **ACPICA:** fallback only if native Vestra AML in L2 proves insufficient (charter D7 — settled native).
- **DTrace (CDDL):** deferred until after real-hardware contract parity (charter D9).
- **LinuxKPI / `drm-kmod`:** explicitly refused (charter D14).
- **Stock FreeBSD unported drivers:** refused; would recreate the legacy KPI we are replacing.
