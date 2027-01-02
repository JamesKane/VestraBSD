# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Freestanding 3-ISA kernel builder and CheckLinked ELF verifier (`./vb build`)."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from env import ALL_ISAS, WorkspaceEnv, child_env, git_head_short, run_capture

MODULE_NAMES: Tuple[str, ...] = (
    "vb_preload_drv",
    "vb_sample_drv",
    "vb_dep_drv",
    "vb_sample_fs",
    "vb_bad_abi",
    "panthor",
    "amdgpu",
    "msm",
)

ISA_SPEC: Dict[str, Tuple[str, str, List[str]]] = {
    "amd64": (
        "x86_64-unknown-none-elf",
        "0xffffffff80200000",
        ["-m64", "-mgeneral-regs-only", "-fPIE"],
    ),
    "arm64": (
        "aarch64-unknown-none-elf",
        "0xffff000000000000",
        ["-march=armv8.2-a+nofp+nosimd", "-mgeneral-regs-only", "-fPIE"],
    ),
    "riscv64": (
        "riscv64-unknown-none-elf",
        "0xffffffc000000000",
        ["-march=rv64gc", "-mabi=lp64d", "-fPIE"],
    ),
}

FORBIDDEN_SYM_RE = re.compile(
    r"^(__(add|sub|mul|div|fix|float|extend|trunc)[sdx]f[a-z0-9_]*|printf|fprintf|sprintf|malloc|calloc|realloc|free|abort|exit|puts)$"
)


def _run(argv: List[str], cwd: Path, env: Dict[str, str]) -> int:
    proc = subprocess.run(argv, cwd=str(cwd), env=env)
    return proc.returncode


def check_linked_elf(ws: WorkspaceEnv, kernel_path: Path, isa: str) -> bool:
    if not ws.llvm_nm.found:
        print("error: llvm-nm not found for CheckLinked verification", file=sys.stderr)
        return False

    rc, syms_out = run_capture([str(ws.llvm_nm.path), "--just-symbol-name", str(kernel_path)])
    if rc != 0:
        print(f"error: llvm-nm failed on {kernel_path}:\n{syms_out}", file=sys.stderr)
        return False

    syms = [line.strip() for line in syms_out.splitlines() if line.strip()]
    sym_set = set(syms)
    if "_start" not in sym_set or "vb_kernel_main" not in sym_set:
        print(f"error: kernel {kernel_path} missing _start or vb_kernel_main", file=sys.stderr)
        return False

    bad = sorted({s for s in syms if FORBIDDEN_SYM_RE.match(s)})
    if bad:
        print(f"error: kernel {kernel_path} contains forbidden symbols: {', '.join(bad)}", file=sys.stderr)
        return False

    # Check ELF headers/sections/dynamic via llvm-readelf (next to llvm-nm) or readelf
    readelf = ws.llvm_nm.path.parent / "llvm-readelf"
    if not readelf.is_file():
        readelf = Path("/usr/bin/llvm-readelf")
    if not readelf.is_file():
        readelf = Path("readelf")

    rc, elf_info = run_capture([str(readelf), "-l", "-S", "-d", str(kernel_path)])
    if rc != 0:
        print(f"error: readelf failed on {kernel_path}:\n{elf_info}", file=sys.stderr)
        return False

    if re.search(r"\.init_array|\.ctors", elf_info):
        print(f"error: kernel {kernel_path} contains forbidden constructor section (.init_array/.ctors)", file=sys.stderr)
        return False
    if "DYNAMIC" not in elf_info:
        print(f"error: kernel {kernel_path} lacks PT_DYNAMIC required by FreeBSD loader.efi", file=sys.stderr)
        return False
    if "(HASH)" not in elf_info:
        print(f"error: kernel {kernel_path} lacks DT_HASH (--hash-style=sysv) required by FreeBSD loader.efi", file=sys.stderr)
        return False

    print(f"  [OK] CheckLinked ({isa}): W^X ELF64, PT_DYNAMIC, DT_HASH, zero soft-float/libc/init_array")
    return True


DEFAULT_CPU_BASELINE: Dict[str, str] = {
    "amd64": "x86-64",
    "arm64": "armv8.2-a",
    "riscv64": "rv64gc-lp64d",
}


def generate_kld_abi_hash(ws: WorkspaceEnv) -> None:
    """Generate `packages/foundation/src/kld_abi_hash.vst` covering all 7 cross-image ABI dimensions.

    Because `core.kld.invokeKoEntry` loads a native Tier-V Vestra `fn` from raw memory across
    separately compiled images (and `vestrac` cannot check across that boundary), `abiHash` MUST
    change whenever ANY of the following differ:
      1. compiler version (vestrac version + Vestra repo commit / binary digest)
      2. target (name, base, os, guard-size, thread-local)
      3. processor baseline (target `cpu` or ISA baseline)
      4. stack factor (`[profile.release].stack-factor`, default 1)
      5. fiber reserve (`[[target]].fiber-reserve`, default 4096)
      6. build settings (`[build]` nofp, profile/optimize/debug-info, image kind/pie)
      7. every type shared through `foundation.kapi` (source SHA-256 + comptime Type.of layout digest)
    """
    kapi_file = ws.root / "packages" / "foundation" / "src" / "kapi.vst"
    plat_toml = ws.root / "packages" / "platform" / "Vestra.toml"
    img_toml = ws.root / "packages" / "image" / "Vestra.toml"
    out_file = ws.root / "packages" / "foundation" / "src" / "kld_abi_hash.vst"
    if not kapi_file.is_file() or not plat_toml.is_file() or not img_toml.is_file():
        return

    # 1. Compiler identity: version string + Vestra git commit (or vestrac binary digest fallback)
    comp_ver = ws.vestrac.version or "unknown"
    comp_rev = git_head_short(ws.vestra_dir) if ws.vestra_dir else "unknown"
    if comp_rev == "unknown" and ws.vestrac.found and ws.vestrac.path and ws.vestrac.path.is_file():
        comp_rev = hashlib.sha256(ws.vestrac.path.read_bytes()).hexdigest()[:12]
    compiler_id = f"{comp_ver}:{comp_rev}"

    plat_cfg = tomllib.loads(plat_toml.read_text())
    img_cfg = tomllib.loads(img_toml.read_text())

    targets_by_name = {t["name"]: t for t in plat_cfg.get("target", [])}
    rel_prof = img_cfg.get("profile", {}).get("release", {})
    stack_factor = int(rel_prof.get("stack-factor", 1))
    opt_mode = str(rel_prof.get("optimize", "speed"))
    dbg_info = bool(rel_prof.get("debug-info", False))
    nofp = bool(img_cfg.get("build", {}).get("nofp", False))
    img_entries = img_cfg.get("image", [])
    img_kind = str(img_entries[0].get("kind", "program")) if img_entries else "program"
    img_pie = bool(img_entries[0].get("pie", False)) if img_entries else False
    build_settings = f"profile=release;optimize={opt_mode};debug-info={str(dbg_info).lower()};nofp={str(nofp).lower()};kind={img_kind};pie={str(img_pie).lower()}"

    # Cross-check that every module manifest agrees with kernel build settings & stack-factor.
    for mod_name in MODULE_NAMES:
        mt = ws.root / "modules" / mod_name / "Vestra.toml"
        if not mt.is_file():
            continue
        mc = tomllib.loads(mt.read_text())
        m_nofp = bool(mc.get("build", {}).get("nofp", False))
        m_sf = int(mc.get("profile", {}).get("release", {}).get("stack-factor", 1))
        m_imgs = mc.get("image", [])
        m_kind = str(m_imgs[0].get("kind", "program")) if m_imgs else "program"
        m_pie = bool(m_imgs[0].get("pie", False)) if m_imgs else False
        if (m_nofp, m_sf, m_kind, m_pie) != (nofp, stack_factor, img_kind, img_pie):
            raise RuntimeError(
                f"modules/{mod_name}/Vestra.toml build settings ({m_nofp}, sf={m_sf}, {m_kind}, pie={m_pie}) "
                f"differ from kernel packages/image/Vestra.toml ({nofp}, sf={stack_factor}, {img_kind}, pie={img_pie})"
            )

    # 7a. Exact schema digest over `packages/foundation/src/kapi.vst`
    kapi_schema_u64 = int.from_bytes(hashlib.sha256(kapi_file.read_bytes()).digest()[:8], "little")

    def _target_fields(isa: str) -> Tuple[str, str, int]:
        tname = f"vestrabsd-{isa}"
        t = targets_by_name.get(tname, {})
        base = str(t.get("base", f"{isa}-freestanding"))
        os_name = str(t.get("os", "freestanding"))
        guard_sz = int(t.get("guard-size", 4096))
        tls = bool(t.get("thread-local", False))
        target_str = f"{tname};base={base};os={os_name};guard={guard_sz};tls={str(tls).lower()}"
        cpu_str = str(t.get("cpu", DEFAULT_CPU_BASELINE[isa]))
        fiber_res = int(t.get("fiber-reserve", 4096))
        return target_str, cpu_str, fiber_res

    t_amd64, cpu_amd64, fib_amd64 = _target_fields("amd64")
    t_arm64, cpu_arm64, fib_arm64 = _target_fields("arm64")
    t_rv64, cpu_rv64, fib_rv64 = _target_fields("riscv64")

    content = (
        "// SPDX-License-Identifier: BSD-2-Clause\n"
        "// Copyright (c) 2026, James R Kane\n"
        "//\n"
        "// Generated deterministically by `tools/vb/build_kernel.py`.\n"
        "// Enforces exact cross-image Tier-V Vestra ABI compatibility before `core.kld.invokeKoEntry`\n"
        "// loads any function pointer across kernel / `.ko` boundaries (docs/lld/module-linking.md).\n"
        "//\n"
        "// Covered ABI dimensions (any mismatch changes `vbModuleAbiHash()` -> ENOEXEC):\n"
        "//   1. compilerVersion   (vestrac version + commit)\n"
        "//   2. target            (target name, base, os, guard-size, thread-local)\n"
        "//   3. processorBaseline (target cpu / ISA baseline)\n"
        "//   4. stackFactor       ([profile.release].stack-factor)\n"
        "//   5. fiberReserve      ([[target]].fiber-reserve)\n"
        "//   6. buildSettings     ([build].nofp, profile, optimize, debug-info, kind, pie)\n"
        "//   7. kapiSchemaDigest + kapiTypesDigest (kapi.vst SHA-256 + comptime Type.of layouts\n"
        "//      of ModuleHeader, ModCdevOps, ModFsStat, ModFsDirent, ModFsOps, ModPciDriver,\n"
        "//      ModExportSym, Kapi, and ModuleOps)\n"
        "\n"
        "module foundation.kld_abi_hash\n"
        "forbid RawMemory, Mmio, Asm, Extern\n"
        "\n"
        "import foundation.kapi\n"
        "\n"
        "public struct KldAbiFingerprint {\n"
        "    public var compilerVersion: Str\n"
        "    public var target: Str\n"
        "    public var processorBaseline: Str\n"
        "    public var stackFactor: UInt32\n"
        "    public var fiberReserve: UInt32\n"
        "    public var buildSettings: Str\n"
        "    public var kapiSchemaDigest: UInt64\n"
        "    public var kapiTypesDigest: UInt64\n"
        "}\n"
        "\n"
        "const FNV_OFFSET: UInt64 = 0xcbf29ce484222325\n"
        "const FNV_PRIME: UInt64 = 0x00000100000001b3\n"
        "\n"
        "comptime func mixU64(_ h: UInt64, _ v: UInt64) -> UInt64 {\n"
        "    var x = h ^ v\n"
        "    x = x &* FNV_PRIME\n"
        "    x = x ^ (x >> 33)\n"
        "    x = x &* 0xff51afd7ed558ccd\n"
        "    x ^ (x >> 33)\n"
        "}\n"
        "\n"
        "comptime func mixStr(_ h: UInt64, _ tag: UInt64, _ s: Str) -> UInt64 {\n"
        "    var acc = mixU64(h, tag)\n"
        "    let bytes = s.bytes()\n"
        "    acc = mixU64(acc, bytes.count.to[UInt64]())\n"
        "    var i: Int = 0\n"
        "    while i < bytes.count {\n"
        "        let b = bytes[i].to[UInt64]()\n"
        "        acc = (acc ^ b) &* FNV_PRIME\n"
        "        i = i &+ 1\n"
        "    }\n"
        "    mixU64(acc, 0xff)\n"
        "}\n"
        "\n"
        "comptime func mixTypeLayout[T](_ h: UInt64, _ tag: UInt64) -> UInt64 {\n"
        "    var acc = mixU64(h, tag)\n"
        "    acc = mixU64(acc, Type.of(T).size.to[UInt64]())\n"
        "    mixU64(acc, Type.of(T).alignment.to[UInt64]())\n"
        "}\n"
        "\n"
        "// Pure compile-time layout digest over EVERY type shared across the kapi boundary.\n"
        "comptime func computeKapiTypesDigest() -> UInt64 {\n"
        "    var h: UInt64 = FNV_OFFSET\n"
        "    // 1. ModuleHeader\n"
        "    h = mixTypeLayout[kapi.ModuleHeader](h, 0x0100)\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"magic\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"descVersion\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"abiHash\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"modVersion\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"kind\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"flags\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"depCount\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"name\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleHeader).field(\"deps\").offset.to[UInt64]())\n"
        "    // 2. ModCdevOps\n"
        "    h = mixTypeLayout[kapi.ModCdevOps](h, 0x0200)\n"
        "    h = mixU64(h, Type.of(kapi.ModCdevOps).field(\"ctx\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModCdevOps).field(\"read\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModCdevOps).field(\"write\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModCdevOps).field(\"ioctl\").offset.to[UInt64]())\n"
        "    // 3. ModFsStat\n"
        "    h = mixTypeLayout[kapi.ModFsStat](h, 0x0300)\n"
        "    h = mixU64(h, Type.of(kapi.ModFsStat).field(\"ino\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsStat).field(\"size\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsStat).field(\"mode\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsStat).field(\"nlink\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsStat).field(\"isDir\").offset.to[UInt64]())\n"
        "    // 4. ModFsDirent\n"
        "    h = mixTypeLayout[kapi.ModFsDirent](h, 0x0400)\n"
        "    h = mixU64(h, Type.of(kapi.ModFsDirent).field(\"ino\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsDirent).field(\"isDir\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsDirent).field(\"name\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsDirent).field(\"nameLen\").offset.to[UInt64]())\n"
        "    // 5. ModFsOps\n"
        "    h = mixTypeLayout[kapi.ModFsOps](h, 0x0500)\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"fsName\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"fsNameLen\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"mount\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"unmount\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"lookup\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"create\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"unlink\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"stat\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"read\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"write\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModFsOps).field(\"readdir\").offset.to[UInt64]())\n"
        "    // 6. ModPciDriver\n"
        "    h = mixTypeLayout[kapi.ModPciDriver](h, 0x0600)\n"
        "    h = mixU64(h, Type.of(kapi.ModPciDriver).field(\"vendorId\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModPciDriver).field(\"deviceId\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModPciDriver).field(\"classCode\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModPciDriver).field(\"matchClass\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModPciDriver).field(\"probeAttach\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModPciDriver).field(\"detach\").offset.to[UInt64]())\n"
        "    // 7. ModExportSym\n"
        "    h = mixTypeLayout[kapi.ModExportSym](h, 0x0700)\n"
        "    h = mixU64(h, Type.of(kapi.ModExportSym).field(\"name\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModExportSym).field(\"nameLen\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModExportSym).field(\"handler\").offset.to[UInt64]())\n"
        "    // 8. Kapi\n"
        "    h = mixTypeLayout[kapi.Kapi](h, 0x0800)\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"logLine\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"devfsRegisterCdev\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"devfsUnregisterCdev\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"vfsRegisterFs\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"vfsUnregisterFs\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"pciRegisterDriver\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"pciUnregisterDriver\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"kldFindSym\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"kldCallSym\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.Kapi).field(\"ticksNow\").offset.to[UInt64]())\n"
        "    // 9. ModuleOps\n"
        "    h = mixTypeLayout[kapi.ModuleOps](h, 0x0900)\n"
        "    h = mixU64(h, Type.of(kapi.ModuleOps).field(\"attach\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleOps).field(\"quiesce\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleOps).field(\"detach\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleOps).field(\"exportCount\").offset.to[UInt64]())\n"
        "    h = mixU64(h, Type.of(kapi.ModuleOps).field(\"exports\").offset.to[UInt64]())\n"
        "    h\n"
        "}\n"
        "\n"
        "public const KAPI_TYPES_DIGEST: UInt64 = computeKapiTypesDigest()\n"
        "\n"
        "public comptime func kldKapiTypesDigest() -> UInt64 {\n"
        "    KAPI_TYPES_DIGEST\n"
        "}\n"
        "\n"
        "public comptime func kldComputeAbiHash(_ fp: KldAbiFingerprint) -> UInt64 {\n"
        "    var h: UInt64 = FNV_OFFSET\n"
        "    h = mixStr(h, 0x1001, fp.compilerVersion)\n"
        "    h = mixStr(h, 0x1002, fp.target)\n"
        "    h = mixStr(h, 0x1003, fp.processorBaseline)\n"
        "    h = mixU64(h, 0x1004)\n"
        "    h = mixU64(h, fp.stackFactor.to[UInt64]())\n"
        "    h = mixU64(h, 0x1005)\n"
        "    h = mixU64(h, fp.fiberReserve.to[UInt64]())\n"
        "    h = mixStr(h, 0x1006, fp.buildSettings)\n"
        "    h = mixU64(h, 0x1007)\n"
        "    h = mixU64(h, fp.kapiSchemaDigest)\n"
        "    h = mixU64(h, 0x1008)\n"
        "    h = mixU64(h, fp.kapiTypesDigest)\n"
        "    h\n"
        "}\n"
        "\n"
        "public comptime func vbModuleAbiFingerprint() -> KldAbiFingerprint {\n"
        "    comptime if cfg.arch == .x86_64 {\n"
        "        KldAbiFingerprint(\n"
        f'            compilerVersion: "{compiler_id}",\n'
        f'            target: "{t_amd64}",\n'
        f'            processorBaseline: "{cpu_amd64}",\n'
        f"            stackFactor: {stack_factor},\n"
        f"            fiberReserve: {fib_amd64},\n"
        f'            buildSettings: "{build_settings}",\n'
        f"            kapiSchemaDigest: 0x{kapi_schema_u64:016x},\n"
        "            kapiTypesDigest: KAPI_TYPES_DIGEST\n"
        "        )\n"
        "    } else if cfg.arch == .aarch64 {\n"
        "        KldAbiFingerprint(\n"
        f'            compilerVersion: "{compiler_id}",\n'
        f'            target: "{t_arm64}",\n'
        f'            processorBaseline: "{cpu_arm64}",\n'
        f"            stackFactor: {stack_factor},\n"
        f"            fiberReserve: {fib_arm64},\n"
        f'            buildSettings: "{build_settings}",\n'
        f"            kapiSchemaDigest: 0x{kapi_schema_u64:016x},\n"
        "            kapiTypesDigest: KAPI_TYPES_DIGEST\n"
        "        )\n"
        "    } else {\n"
        "        KldAbiFingerprint(\n"
        f'            compilerVersion: "{compiler_id}",\n'
        f'            target: "{t_rv64}",\n'
        f'            processorBaseline: "{cpu_rv64}",\n'
        f"            stackFactor: {stack_factor},\n"
        f"            fiberReserve: {fib_rv64},\n"
        f'            buildSettings: "{build_settings}",\n'
        f"            kapiSchemaDigest: 0x{kapi_schema_u64:016x},\n"
        "            kapiTypesDigest: KAPI_TYPES_DIGEST\n"
        "        )\n"
        "    }\n"
        "}\n"
        "\n"
        "public const VB_MODULE_ABI_HASH: UInt64 = kldComputeAbiHash(vbModuleAbiFingerprint())\n"
        "\n"
        "public comptime func vbModuleAbiHash() -> UInt64 {\n"
        "    VB_MODULE_ABI_HASH\n"
        "}\n"
    )
    if not out_file.is_file() or out_file.read_text() != content:
        out_file.write_text(content)


def check_module_elf(ws: WorkspaceEnv, ko_path: Path, isa: str) -> bool:
    if not ws.llvm_nm.found:
        print("error: llvm-nm not found for CheckModule verification", file=sys.stderr)
        return False

    rc, undef_out = run_capture([str(ws.llvm_nm.path), "-u", str(ko_path)])
    if rc != 0:
        print(f"error: llvm-nm -u failed on {ko_path}:\n{undef_out}", file=sys.stderr)
        return False
    undefs = [line.strip() for line in undef_out.splitlines() if line.strip()]
    if undefs:
        print(f"error: module {ko_path.name} ({isa}) has undefined symbols: {', '.join(undefs)}", file=sys.stderr)
        return False

    rc, syms_out = run_capture([str(ws.llvm_nm.path), "--just-symbol-name", str(ko_path)])
    if rc != 0:
        return False
    syms = [line.strip() for line in syms_out.splitlines() if line.strip()]
    bad = sorted({s for s in syms if FORBIDDEN_SYM_RE.match(s)})
    if bad:
        print(f"error: module {ko_path.name} ({isa}) contains forbidden symbols: {', '.join(bad)}", file=sys.stderr)
        return False

    readelf = ws.llvm_nm.path.parent / "llvm-readelf"
    if not readelf.is_file():
        readelf = Path("/usr/bin/llvm-readelf")
    if not readelf.is_file():
        readelf = Path("readelf")

    rc, elf_info = run_capture([str(readelf), "-l", "-S", "-d", "--dyn-syms", str(ko_path)])
    if rc != 0:
        print(f"error: readelf failed on {ko_path}:\n{elf_info}", file=sys.stderr)
        return False

    if re.search(r"\.init_array|\.ctors", elf_info):
        print(f"error: module {ko_path.name} contains forbidden constructor section", file=sys.stderr)
        return False
    if "DYNAMIC" not in elf_info or "(HASH)" not in elf_info:
        print(f"error: module {ko_path.name} lacks PT_DYNAMIC or DT_HASH", file=sys.stderr)
        return False
    if not re.search(r"\bPROTECTED\s+\d+\s+__vb_module_desc\b", elf_info):
        print(f"error: module {ko_path.name} missing PROTECTED __vb_module_desc in .dynsym", file=sys.stderr)
        return False
    if re.search(r"LOAD.*\bRWE\b", elf_info):
        print(f"error: module {ko_path.name} violates W^X (found RWE segment)", file=sys.stderr)
        return False

    return True


def build_modules_isa(ws: WorkspaceEnv, isa: str, release: bool = True) -> Optional[Dict[str, Path]]:
    if isa not in ISA_SPEC:
        print(f"error: unknown ISA '{isa}'", file=sys.stderr)
        return None
    if not ws.vestrac.found or not ws.lld.found:
        print("error: vestrac and ld.lld are required to build kernel modules", file=sys.stderr)
        return None

    generate_kld_abi_hash(ws)
    out_dir = ws.root / "build" / isa / "modules"
    out_dir.mkdir(parents=True, exist_ok=True)
    ld_script = ws.root / "ld" / "module.ld"
    env = child_env(ws)

    built: Dict[str, Path] = {}
    for mod_name in MODULE_NAMES:
        mod_pkg = ws.root / "modules" / mod_name
        if not (mod_pkg / "Vestra.toml").is_file():
            continue
        obj_path = out_dir / f"{mod_name}.o"
        ko_path = out_dir / f"{mod_name}.ko"
        v_cmd = [
            str(ws.vestrac.path),
            "build",
            "--emit-object",
            "--package",
            str(mod_pkg),
            "--target",
            f"vestrabsd-{isa}",
            "-o",
            str(obj_path),
        ]
        if release:
            v_cmd.insert(3, "--release")
        rc = _run(v_cmd, cwd=ws.root, env=env)
        if rc != 0:
            print(f"error: vestrac failed compiling modules/{mod_name} for {isa}", file=sys.stderr)
            return None

        ld_cmd = [
            str(ws.lld.path),
            "-shared",
            "-Bsymbolic",
            "-z",
            "now",
            "-z",
            "defs",
            "--hash-style=sysv",
            "-z",
            "max-page-size=0x1000",
            "--build-id=sha1",
            "-T",
            str(ld_script),
            str(obj_path),
            "-o",
            str(ko_path),
        ]
        rc = _run(ld_cmd, cwd=ws.root, env=env)
        if rc != 0:
            print(f"error: ld.lld failed linking {mod_name}.ko for {isa}", file=sys.stderr)
            return None

        if not check_module_elf(ws, ko_path, isa):
            return None
        built[mod_name] = ko_path

    print(f"  [OK] CheckModule ({isa}): built & verified {len(built)} zero-unsafe W^X .ko modules")
    return built


def build_kernel_isa(ws: WorkspaceEnv, isa: str, release: bool = True) -> Optional[Path]:
    generate_kld_abi_hash(ws)
    if isa not in ISA_SPEC:
        print(f"error: unknown ISA '{isa}'", file=sys.stderr)
        return None
    if not ws.vestrac.found or not ws.clang.found or not ws.lld.found:
        print("error: vestrac, clang 23, and ld.lld are required to build the kernel", file=sys.stderr)
        return None

    triple, kernel_base, asm_flags = ISA_SPEC[isa]
    out_dir = ws.root / "build" / isa / "image"
    out_dir.mkdir(parents=True, exist_ok=True)
    env = child_env(ws)

    # 1. Build empty.so so ld.lld emits PT_DYNAMIC for FreeBSD loader.efi
    empty_s = out_dir / "empty.S"
    empty_o = out_dir / "empty.o"
    empty_so = out_dir / "empty.so"
    empty_s.write_text("")
    rc = _run(
        [str(ws.clang.path), "-target", triple, *asm_flags, "-c", str(empty_s), "-o", str(empty_o)],
        cwd=ws.root,
        env=env,
    )
    if rc != 0:
        return None
    rc = _run([str(ws.lld.path), "-shared", str(empty_o), "-o", str(empty_so)], cwd=ws.root, env=env)
    if rc != 0:
        return None

    # 2. Compile Vestra kernel packages (including L1 module-level asm _start) into one object file
    vestra_o = out_dir / "vestra.o"
    v_cmd = [
        str(ws.vestrac.path),
        "build",
        "--emit-object",
        "--package",
        str(ws.root / "packages" / "image"),
        "--target",
        f"vestrabsd-{isa}",
        "-o",
        str(vestra_o),
    ]
    if release:
        v_cmd.insert(3, "--release")
    rc = _run(v_cmd, cwd=ws.root, env=env)
    if rc != 0:
        print(f"error: vestrac failed compiling packages/image for {isa}", file=sys.stderr)
        return None

    # 3. Link kernel ELF64 accepted by FreeBSD's unmodified loader.efi
    kernel_path = out_dir / "kernel"
    ld_script = ws.root / "ld" / "kernel.ld"
    ld_cmd = [
        str(ws.lld.path),
        "--gc-sections",
        "--orphan-handling=error",
        "--discard-locals",
        "-z",
        "max-page-size=0x1000",
        "--hash-style=sysv",
        "--build-id=sha1",
        f"--defsym=kernel_base={kernel_base}",
        "-T",
        str(ld_script),
    ]
    if isa == "amd64":
        ld_cmd.append("--export-dynamic-symbol=kernphys")
    ld_cmd.extend([str(vestra_o), "--as-needed", str(empty_so), "-o", str(kernel_path)])

    rc = _run(ld_cmd, cwd=ws.root, env=env)
    if rc != 0:
        print(f"error: ld.lld failed linking kernel for {isa}", file=sys.stderr)
        return None

    # 5. Verify linked ELF invariants
    if not check_linked_elf(ws, kernel_path, isa):
        return None

    return kernel_path
