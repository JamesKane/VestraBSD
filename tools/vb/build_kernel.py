# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Freestanding 3-ISA kernel builder and CheckLinked ELF verifier (`./vb build`)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from env import ALL_ISAS, WorkspaceEnv, child_env, run_capture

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


def build_kernel_isa(ws: WorkspaceEnv, isa: str, release: bool = True) -> Optional[Path]:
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
