# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""Command implementations for the VestraBSD front-door CLI (`./vb`)."""

from __future__ import annotations

import datetime
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from abi import run_abi
from av_harness import avtest_one_isa
from build_kernel import MODULE_NAMES, build_kernel_isa, build_modules_isa, generate_kld_abi_hash
from c_harness import ctest_one_isa
from drm_harness import drmtest_one_isa
from dump import run_dump
from hetero_harness import heterotest_one_isa
from env import (
    ALL_ISAS,
    ToolInfo,
    WorkspaceEnv,
    child_env,
    discover_workspace,
    git_head_full,
    git_head_short,
    run_capture,
    save_env_file,
)
from metal_harness import metalimg_one_isa, metaltest_one_isa, run_bench
from mod_harness import modtest_one_isa
from net_harness import nettest_one_isa
from adreno_harness import adrentest_one_isa
from panthor_harness import panthtest_one_isa
from radeon_harness import radtest_one_isa
from power_harness import powertest_one_isa
from qemu_harness import (
    boot_one_isa,
    compare_one_isa,
    disktest_one_isa,
    interactive_one_isa,
    multiuser_one_isa,
    run_oracle_one,
)

# Zero-unsafe layers that MUST declare `forbid` on all four unsafe capabilities.
ZERO_UNSAFE_LAYERS = (
    "packages/platform",
    "packages/contract/abi",
    "packages/lib",
    "packages/machine",
    "packages/drivers",
    "packages/services",
    "packages/contract/syscall",
    "packages/contract/sysctl",
    "packages/contract/devfs",
    "check",
)
ALL_FOUR_UNSAFE = ("RawMemory", "Mmio", "Asm", "Extern")


def _run_stream(argv: List[str], cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None) -> int:
    try:
        proc = subprocess.run(argv, cwd=str(cwd) if cwd else None, env=env)
        return proc.returncode
    except OSError as exc:
        print(f"error: failed to run {argv[0]}: {exc}", file=sys.stderr)
        return 127


def _parse_isas(args: Sequence[str]) -> Optional[List[str]]:
    if not args:
        return list(ALL_ISAS)
    out: List[str] = []
    for a in args:
        if a not in ALL_ISAS:
            print(f"error: unknown ISA '{a}' (expected amd64, arm64, riscv64)", file=sys.stderr)
            return None
        out.append(a)
    return out


def _status_line(label: str, ok: bool, detail: str, warn: str = "") -> None:
    tag = "OK  " if ok and not warn else ("WARN" if ok else "MISS")
    print(f"  [{tag}] {label:<22s} {detail}")
    if warn:
        print(f"         note: {warn}")


def cmd_doctor(ws: WorkspaceEnv, _args: Sequence[str]) -> int:
    print(f"VestraBSD workspace doctor ({ws.host.distro}, {ws.host.arch})")
    print(f"  workspace: {ws.root}")
    if ws.env_file.is_file():
        print(f"  config:    {ws.env_file} (loaded)")
    else:
        print("  config:    (none; run `./vb setup` to pin custom sibling paths)")
    print()

    missing_core: List[str] = []
    missing_qemu: List[str] = []

    print("Sibling repositories:")
    if ws.vestra_dir:
        sha = git_head_short(ws.vestra_dir)
        _status_line("Vestra", True, f"{ws.vestra_dir} ({sha})")
    else:
        _status_line("Vestra", False, "not found (set via `./vb setup --vestra <dir>` or VESTRA_DIR)")
        missing_core.append("Vestra")

    pinned_rev = ""
    rev_file = ws.root / ".freebsd-revision"
    if rev_file.is_file():
        pinned_rev = rev_file.read_text().strip()
    if ws.freebsd_src:
        cur_full = git_head_full(ws.freebsd_src)
        cur_short = cur_full[:12] if cur_full else "unknown"
        warn = ""
        if pinned_rev and cur_full and cur_full != pinned_rev:
            warn = f"HEAD is {cur_short}, pinned .freebsd-revision is {pinned_rev[:12]}"
        _status_line("freebsd-src", True, f"{ws.freebsd_src} ({cur_short})", warn=warn)
    else:
        _status_line("freebsd-src", False, "not found (set via `./vb setup --freebsd <dir>` or FREEBSD_SRC)")

    if ws.modernbsd_dir:
        _status_line("ModernBSD", True, f"{ws.modernbsd_dir} ({git_head_short(ws.modernbsd_dir)})")
    else:
        _status_line("ModernBSD", False, "optional reference not found (MODERNBSD_DIR)")

    print("\nVestra compiler:")
    if ws.vestrac.found:
        _status_line("vestrac", True, f"{ws.vestrac.path} ({ws.vestrac.version})")
    else:
        _status_line("vestrac", False, "not built (run `./vb vestrac build` or `./vb setup --build-vestrac`)")
        missing_core.append("vestrac")

    if ws.vestra_lsp.found:
        _status_line("vestra-lsp", True, str(ws.vestra_lsp.path))
    else:
        _status_line("vestra-lsp", False, "optional (build with `./vb vestrac build --lsp`)")

    if ws.swift.found:
        _status_line("swift", True, f"{ws.swift.path} ({ws.swift.version})")
    else:
        _status_line("swift", False, "not found (needed to build vestrac from source)")

    print("\nLLVM 23 & assembly / ABI oracle tools:")
    if ws.llvm_prefix:
        _status_line("LLVM_PREFIX", True, str(ws.llvm_prefix))
    else:
        _status_line("LLVM_PREFIX", False, "llvm-c/Core.h not found (needed to build vestrac)")

    for tool in (ws.clang, ws.lld, ws.llvm_ar, ws.llvm_nm, ws.llvm_objcopy, ws.llvm_objdump):
        if tool.found:
            detail = f"{tool.path}" + (f" ({tool.version})" if tool.version else "")
            _status_line(tool.name, True, detail, warn=tool.warning)
        else:
            _status_line(tool.name, False, "not found")
            if tool.name in ("clang", "ld.lld"):
                missing_core.append(tool.name)

    for tool in (ws.zig, ws.cmake, ws.ninja):
        if tool.found:
            detail = f"{tool.path}" + (f" ({tool.version})" if tool.version else "")
            _status_line(tool.name, True, detail)
        else:
            _status_line(tool.name, False, "optional / not found")

    print("\nQEMU & EDK2 firmware (3 ISAs):")
    for isa in ALL_ISAS:
        q = ws.qemu[isa]
        if q.found:
            _status_line(q.name, True, f"{q.path} ({q.version})")
        else:
            _status_line(q.name, False, "not found")
            missing_qemu.append(q.name)
        fw = ws.edk2.get(isa)
        if fw:
            _status_line(f"edk2 ({isa})", True, str(fw))
        else:
            _status_line(f"edk2 ({isa})", False, "not found")
            missing_qemu.append(f"edk2-{isa}")

    if missing_core or missing_qemu:
        print("\nInstall hints:")
        if ws.host.is_fedora:
            print("  Fedora packages:")
            print("    sudo dnf install clang lld llvm llvm-devel qemu-system-x86 qemu-system-aarch64 \\")
            print("                     qemu-system-riscv edk2-ovmf edk2-aarch64 edk2-riscv cmake ninja-build")
            if not ws.swift.found:
                print("  Swift toolchain (for building vestrac):")
                print("    install swiftly from https://www.swift.org/install/linux/")
        elif ws.host.is_macos:
            print("  macOS (Homebrew + Xcode CLT):")
            print("    xcode-select --install")
            print("    brew install llvm qemu cmake ninja")
            print("    # Homebrew's qemu bundles edk2-{x86_64,aarch64,riscv}-code.fd in $(brew --prefix)/share/qemu")
            print("    # Homebrew's llvm installs to $(brew --prefix llvm); ./vb setup detects it automatically.")
        else:
            print("  Install Clang/LLVM 23, lld, Swift 6+, QEMU (x86_64/aarch64/riscv64), and EDK2 firmware.")

    return 1 if missing_core else 0


def cmd_setup(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    vestra_arg: Optional[str] = None
    freebsd_arg: Optional[str] = None
    modernbsd_arg: Optional[str] = None
    llvm_arg: Optional[str] = None
    build_mode: Optional[str] = None
    check_only = False

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--vestra" and i + 1 < len(args):
            vestra_arg = args[i + 1]
            i += 2
        elif a == "--freebsd" and i + 1 < len(args):
            freebsd_arg = args[i + 1]
            i += 2
        elif a == "--modernbsd" and i + 1 < len(args):
            modernbsd_arg = args[i + 1]
            i += 2
        elif a == "--llvm-prefix" and i + 1 < len(args):
            llvm_arg = args[i + 1]
            i += 2
        elif a == "--build-vestrac":
            if i + 1 < len(args) and args[i + 1] in ("debug", "release"):
                build_mode = args[i + 1]
                i += 2
            else:
                build_mode = "debug"
                i += 1
        elif a == "--check-only":
            check_only = True
            i += 1
        elif a in ("-h", "--help"):
            print(
                "Usage: ./vb setup [options]\n\n"
                "Bootstrap or update local workspace configuration (.vb.env) on Fedora or macOS.\n\n"
                "Options:\n"
                "  --vestra <dir>                  Path to Vestra repository (containing SPEC.md)\n"
                "  --freebsd <dir>                 Path to freebsd-src checkout\n"
                "  --modernbsd <dir>               Path to ModernBSD reference checkout\n"
                "  --llvm-prefix <dir>             Explicit LLVM 23 prefix (e.g. /opt/homebrew/opt/llvm)\n"
                "  --build-vestrac [debug|release] Build vestrac from VESTRA_DIR/compiler via swift build\n"
                "  --check-only                    Do not write .vb.env; only verify workspace\n"
            )
            return 0
        else:
            print(f"error: unknown setup option '{a}'", file=sys.stderr)
            return 1

    new_cfg = dict(ws.config)

    def _pin_dir(key: str, raw: Optional[str], fallback: Optional[Path], marker: Optional[str] = None) -> Optional[Path]:
        if raw is not None:
            p = Path(raw).expanduser().resolve()
            if not p.is_dir():
                print(f"error: {key} directory does not exist: {p}", file=sys.stderr)
                return None
            if marker and not (p / marker).exists():
                print(f"warning: {p} does not contain expected marker '{marker}'", file=sys.stderr)
            new_cfg[key] = str(p)
            return p
        if fallback:
            new_cfg[key] = str(fallback)
            return fallback
        return None

    v_dir = _pin_dir("VESTRA_DIR", vestra_arg, ws.vestra_dir, marker="SPEC.md")
    if vestra_arg and v_dir is None:
        return 1
    fb_dir = _pin_dir("FREEBSD_SRC", freebsd_arg, ws.freebsd_src, marker="sys/kern/syscalls.master")
    if freebsd_arg and fb_dir is None:
        return 1
    mb_dir = _pin_dir("MODERNBSD_DIR", modernbsd_arg, ws.modernbsd_dir, marker="docs/charter.md")
    if modernbsd_arg and mb_dir is None:
        return 1

    if llvm_arg:
        lp = Path(llvm_arg).expanduser().resolve()
        if not lp.is_dir():
            print(f"error: LLVM_PREFIX does not exist: {lp}", file=sys.stderr)
            return 1
        new_cfg["LLVM_PREFIX"] = str(lp)
    elif ws.llvm_prefix:
        new_cfg["LLVM_PREFIX"] = str(ws.llvm_prefix)

    if not check_only:
        for sub in ("build/tools", "build/tmp", "build/logs"):
            (ws.root / sub).mkdir(parents=True, exist_ok=True)
        save_env_file(ws.env_file, new_cfg)
        print(f"==> wrote {ws.env_file}")

    ws = discover_workspace(ws.root)

    if build_mode:
        bargs = ["--release"] if build_mode == "release" else []
        rc = cmd_vestrac(ws, ["build"] + bargs)
        if rc != 0:
            return rc
        ws = discover_workspace(ws.root)

    return cmd_doctor(ws, [])


def cmd_vestrac(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    if not args or args[0] in ("-h", "--help"):
        print(
            "Usage: ./vb vestrac <subcommand>\n\n"
            "Subcommands:\n"
            "  build [--release] [--lsp]   Build vestrac (and optionally vestra-lsp) via swift build\n"
            "  test                        Run `swift test` in VESTRA_DIR/compiler\n"
            "  conformance                 Run Vestra conformance/run.py check\n"
            "  log                         Summarize compiler refusals in build/logs/vestrac.log\n"
            "  version                     Print resolved vestrac path and version\n"
            "  -- <args...>                Invoke vestrac directly with raw arguments\n"
        )
        return 0

    sub = args[0]
    rest = list(args[1:])
    env = child_env(ws)

    if sub == "version":
        if not ws.vestrac.found:
            print("error: vestrac not found (run `./vb vestrac build`)", file=sys.stderr)
            return 1
        print(f"{ws.vestrac.path}: {ws.vestrac.version}")
        return 0

    if sub == "build":
        if not ws.vestra_dir:
            print("error: VESTRA_DIR not found (run `./vb setup --vestra <dir>`)", file=sys.stderr)
            return 1
        if not ws.swift.found:
            print("error: swift toolchain not found", file=sys.stderr)
            return 1
        comp_dir = ws.vestra_dir / "compiler"
        release = "--release" in rest
        with_lsp = "--lsp" in rest
        cfg = "release" if release else "debug"
        cmd = [str(ws.swift.path), "build", "-c", cfg, "--product", "vestrac"]
        print(f"==> building vestrac ({cfg}) in {comp_dir} (LLVM_PREFIX={env.get('LLVM_PREFIX', 'auto')})")
        rc = _run_stream(cmd, cwd=comp_dir, env=env)
        if rc != 0:
            return rc
        if with_lsp:
            cmd_lsp = [str(ws.swift.path), "build", "-c", cfg, "--product", "vestra-lsp"]
            print(f"==> building vestra-lsp ({cfg})")
            rc = _run_stream(cmd_lsp, cwd=comp_dir, env=env)
        return rc

    if sub == "test":
        if not ws.vestra_dir or not ws.swift.found:
            print("error: VESTRA_DIR and swift are required for `./vb vestrac test`", file=sys.stderr)
            return 1
        return _run_stream([str(ws.swift.path), "test"], cwd=ws.vestra_dir / "compiler", env=env)

    if sub == "conformance":
        if not ws.vestra_dir or not ws.vestrac.found:
            print("error: VESTRA_DIR and built vestrac are required", file=sys.stderr)
            return 1
        env["VESTRAC"] = str(ws.vestrac.path)
        return _run_stream([sys.executable, "conformance/run.py", "check"], cwd=ws.vestra_dir, env=env)

    if sub == "log":
        if not ws.vestrac.found:
            print("error: vestrac not found", file=sys.stderr)
            return 1
        if not ws.vestrac_log.is_file():
            print(f"No compiler refusal log yet at {ws.vestrac_log}")
            return 0
        return _run_stream([str(ws.vestrac.path), "log", str(ws.vestrac_log)], cwd=ws.root, env=env)

    if sub == "--":
        if not ws.vestrac.found:
            print("error: vestrac not found (run `./vb vestrac build`)", file=sys.stderr)
            return 1
        return _run_stream([str(ws.vestrac.path)] + rest, cwd=ws.root, env=env)

    # Allow forwarding any direct vestrac subcommand (e.g. `./vb vestrac explain E001`)
    if not ws.vestrac.found:
        print("error: vestrac not found (run `./vb vestrac build`)", file=sys.stderr)
        return 1
    return _run_stream([str(ws.vestrac.path)] + list(args), cwd=ws.root, env=env)


def _find_vst_files(root: Path) -> List[Path]:
    out: List[Path] = []
    for base in ("packages", "modules", "tests", "check", "tools"):
        d = root / base
        if d.is_dir():
            out.extend(sorted(d.rglob("*.vst")))
    return out


def _find_packages(root: Path) -> List[Path]:
    pkgs: List[Path] = []
    pkg_root = root / "packages"
    if pkg_root.is_dir():
        for manifest in sorted(pkg_root.rglob("Vestra.toml")):
            pkgs.append(manifest.parent)
    return pkgs


def _find_package_roots(packages: List[Path]) -> List[Path]:
    """Return packages that are not depended on by any other package in `packages`.

    `vestrac check --all-targets --package <root>` transitively checks all
    dependencies of `<root>`, so checking only the DAG roots avoids re-scanning
    shared upstream packages N times.
    """
    dep_re = re.compile(r'path\s*=\s*"([^"]+)"')
    referenced: set[Path] = set()
    pkg_set = {p.resolve() for p in packages}
    for pkg in packages:
        manifest = pkg / "Vestra.toml"
        if not manifest.is_file():
            continue
        text = manifest.read_text(errors="replace")
        for m in dep_re.finditer(text):
            dep_path = (pkg / m.group(1)).resolve()
            if dep_path in pkg_set and dep_path != pkg.resolve():
                referenced.add(dep_path)
    roots = [p for p in packages if p.resolve() not in referenced]
    return roots if roots else list(packages)


def _check_markdown_links(root: Path) -> List[str]:
    errors: List[str] = []
    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    md_files = [root / "README.md"]
    docs_dir = root / "docs"
    if docs_dir.is_dir():
        md_files.extend(sorted(docs_dir.rglob("*.md")))

    for f in md_files:
        if not f.is_file():
            continue
        text = f.read_text(errors="replace")
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        text = re.sub(r"`[^`]*`", "", text)
        for m in link_re.finditer(text):
            target = m.group(1).split("#")[0]
            if not target or target.startswith(("http://", "https://", "file://", "mailto:")):
                continue
            resolved = (f.parent / target).resolve()
            # Only require existence for links strictly inside VestraBSD; sibling repos may not be mounted.
            if str(resolved).startswith(str(root.resolve())) and not resolved.exists():
                errors.append(f"broken doc link: {f.relative_to(root)} -> {target}")
    return errors


def _check_spdx(root: Path) -> List[str]:
    errors: List[str] = []
    targets: List[Path] = [root / "vb"]
    for folder in ("packages", "modules", "tools", "check"):
        d = root / folder
        if d.is_dir():
            for ext in ("*.vst", "*.py", "*.c", "*.h", "*.S", "*.sh"):
                targets.extend(sorted(d.rglob(ext)))
    for f in targets:
        if not f.is_file():
            continue
        rel = f.relative_to(root).as_posix()
        if rel.startswith("packages/contract/abi/freebsd/"):
            continue
        head = "\n".join(f.read_text(errors="replace").splitlines()[:5])
        if "SPDX-License-Identifier:" not in head:
            errors.append(f"missing SPDX header: {rel}")
    return errors


def _check_asm_placement(root: Path) -> List[str]:
    errors: List[str] = []
    for s_file in sorted(root.rglob("*.S")):
        rel = s_file.relative_to(root)
        parts = rel.parts
        if parts and parts[0] == "build":
            continue
        if len(parts) < 4 or parts[0] != "packages" or parts[1] != "arch" or parts[2] not in ALL_ISAS:
            errors.append(f"assembly file outside packages/arch/<isa>/: {rel}")
        head = "\n".join(s_file.read_text(errors="replace").splitlines()[:15]).lower()
        if "why" not in head and "cannot" not in head and "vestra" not in head:
            errors.append(f"assembly file missing rationale comment explaining why it cannot be Vestra: {rel}")
    return errors


def _check_forbid_ceilings(root: Path, packages: List[Path]) -> List[str]:
    errors: List[str] = []
    for pkg in packages:
        rel = pkg.relative_to(root).as_posix()
        must_forbid = any(rel == z or rel.startswith(z + "/") for z in ZERO_UNSAFE_LAYERS)
        if not must_forbid:
            continue
        manifest = (pkg / "Vestra.toml").read_text(errors="replace")
        for cap in ALL_FOUR_UNSAFE:
            if f'"{cap}"' not in manifest:
                errors.append(f"zero-unsafe package {rel}/Vestra.toml missing forbid entry '{cap}'")
    return errors


def _summarize_audit(ws: WorkspaceEnv) -> Optional[str]:
    img_pkg = ws.root / "packages" / "image"
    if not img_pkg.is_dir():
        return None
    env = child_env(ws)
    root_prefix = str(ws.root.resolve()) + "/"
    counts: Dict[Tuple[str, str], int] = {}
    for isa in ALL_ISAS:
        target = f"vestrabsd-{isa}"
        rc, out = run_capture(
            [str(ws.vestrac.path), "audit", "--unsafe", "--asm", "--linkage", "--target", target, "--package", str(img_pkg)],
            cwd=ws.root,
            env=env,
        )
        if rc != 0:
            print(f"error: vestrac audit failed for {target}:\n{out}", file=sys.stderr)
            return None
        section = ""
        for raw in out.splitlines():
            line = raw.strip()
            if line in ("== unsafe ==", "== asm ==", "== linkage =="):
                section = line.strip("= ").strip()
                continue
            if not section or not line or line == "(none)" or line.startswith(("Safety:", "|")):
                continue
            if line.startswith(root_prefix):
                rel = line[len(root_prefix) :].split(":", 1)[0]
                key = (rel, f"{isa}:{section}")
                counts[key] = counts.get(key, 0) + 1
    lines = ["file\tcategory\tcount"]
    for (rel, cat), cnt in sorted(counts.items()):
        lines.append(f"{rel}\t{cat}\t{cnt}")
    return "\n".join(lines) + "\n"


def cmd_check(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    update_audit = "--update-audit" in args
    all_packages = "--all-packages" in args
    generate_kld_abi_hash(ws)
    print("==> checking VestraBSD workspace invariants")
    errors: List[str] = []
    errors.extend(_check_spdx(ws.root))
    errors.extend(_check_asm_placement(ws.root))
    errors.extend(_check_markdown_links(ws.root))

    packages = _find_packages(ws.root)
    forbid_targets = list(packages)
    check_pkg = ws.root / "check"
    if (check_pkg / "Vestra.toml").is_file():
        forbid_targets.append(check_pkg)
    errors.extend(_check_forbid_ceilings(ws.root, forbid_targets))

    if errors:
        for e in errors:
            print(f"  ERROR: {e}", file=sys.stderr)
        return 1

    check_pkgs = packages if all_packages else _find_package_roots(packages)
    print(
        f"  [OK] SPDX headers, .S placement, doc links, and {len(packages)} package manifest(s) "
        f"({len(check_pkgs)} root(s))"
    )

    if check_pkgs:
        if not ws.vestrac.found:
            print("error: packages exist but vestrac is not built (`./vb vestrac build`)", file=sys.stderr)
            return 1
        env = child_env(ws)
        img_pkg = (ws.root / "packages" / "image").resolve()
        audited_pairs = {(img_pkg, f"vestrabsd-{isa}") for isa in ALL_ISAS} if img_pkg.is_dir() else set()

        for pkg in check_pkgs:
            rel = pkg.relative_to(ws.root)
            pkg_res = pkg.resolve()
            manifest_data = tomllib.loads((pkg / "Vestra.toml").read_text(errors="replace"))
            pkg_targets = list(manifest_data.get("package", {}).get("targets", []))
            if pkg_targets and all((pkg_res, t) in audited_pairs for t in pkg_targets):
                continue
            if pkg_targets and any((pkg_res, t) in audited_pairs for t in pkg_targets):
                for t in pkg_targets:
                    if (pkg_res, t) in audited_pairs:
                        continue
                    print(f"==> vestrac check --target {t} --package {rel}")
                    rc = _run_stream(
                        [str(ws.vestrac.path), "check", "--target", t, "--package", str(pkg)],
                        cwd=ws.root,
                        env=env,
                    )
                    if rc != 0:
                        return rc
            else:
                print(f"==> vestrac check --all-targets --package {rel}")
                rc = _run_stream(
                    [str(ws.vestrac.path), "check", "--all-targets", "--package", str(pkg)],
                    cwd=ws.root,
                    env=env,
                )
                if rc != 0:
                    return rc

        print("==> vestrac audit (--unsafe --asm --linkage) across 3 ISAs (includes full check)")
        audit_tsv = _summarize_audit(ws)
        if audit_tsv is None:
            return 1
        audit_file = ws.root / "unsafe-audit.tsv"
        if update_audit:
            audit_file.write_text(audit_tsv)
            print(f"  [OK] updated {audit_file.name}")
        elif audit_file.is_file():
            if audit_file.read_text() != audit_tsv:
                print(
                    "error: unsafe-audit.tsv drift detected! Review new unsafe/asm/linkage discharges "
                    "and run `./vb check --update-audit` once audited.",
                    file=sys.stderr,
                )
                return 1
            print("  [OK] vestrac audit (--unsafe --asm --linkage) matches unsafe-audit.tsv across 3 ISAs")

        # Verify all reference `.ko` module implementations have zero unsafe discharges.
        mod_root = ws.root / "modules"
        if mod_root.is_dir():
            for mod_name in MODULE_NAMES:
                mod_pkg = mod_root / mod_name
                if not (mod_pkg / "Vestra.toml").is_file():
                    continue
                rc, out = run_capture(
                    [str(ws.vestrac.path), "audit", "--unsafe", "--asm", "--linkage", "--target", "vestrabsd-amd64", "--package", str(mod_pkg)],
                    cwd=ws.root,
                    env=env,
                )
                if rc != 0:
                    print(f"error: vestrac audit failed for modules/{mod_name}:\n{out}", file=sys.stderr)
                    return 1
                for raw in out.splitlines():
                    if "impl.vst:" in raw:
                        print(f"error: zero-unsafe violation in modules/{mod_name}/src/impl.vst:\n{raw}", file=sys.stderr)
                        return 1
            print(f"  [OK] {len(MODULE_NAMES)} loadable .ko module impl(s) audited with 0 unsafe discharges")

    print("==> check passed")
    return 0


def cmd_fmt(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    vst_files = _find_vst_files(ws.root)
    if not vst_files:
        print("==> fmt: no .vst files yet")
        return 0
    if not ws.vestrac.found:
        print("error: vestrac not found (run `./vb vestrac build`)", file=sys.stderr)
        return 1
    check_flag = ["--check"] if "--check" in args else []
    env = child_env(ws)
    for f in vst_files:
        rc = _run_stream([str(ws.vestrac.path), "fmt"] + check_flag + [str(f)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    return 0


def cmd_probe(ws: WorkspaceEnv, _args: Sequence[str]) -> int:
    probe_dir = ws.root / "tests" / "probes"
    if not probe_dir.is_dir():
        print("==> probe: tests/probes/ not created yet (M0 Step 1)")
        return 0
    probes = sorted(probe_dir.rglob("*.vst"))
    if not probes:
        print("==> probe: no .vst probes found in tests/probes/")
        return 0
    if not ws.vestrac.found:
        print("error: vestrac not found (run `./vb vestrac build`)", file=sys.stderr)
        return 1

    env = child_env(ws)
    passed = 0
    failed = 0
    for probe in probes:
        rel = probe.relative_to(ws.root)
        expect_fail = probe.name.startswith("neg_") or "neg_" in probe.parts
        expected_tag = ""
        for line in probe.read_text(errors="replace").splitlines()[:10]:
            m = re.search(r"expect-error:\s*(\[[^\]]+\])", line)
            if m:
                expected_tag = m.group(1)
                break
        rc, out = run_capture([str(ws.vestrac.path), "check", "--message-format", "short", str(probe)], cwd=ws.root, env=env)
        if expect_fail:
            if rc != 0 and (not expected_tag or expected_tag in out):
                tag_note = f" {expected_tag}" if expected_tag else ""
                print(f"  [OK]   {rel} (rejected{tag_note})")
                passed += 1
            elif rc == 0:
                print(f"  [FAIL] {rel} (UNEXPECTEDLY ACCEPTED negative probe!)", file=sys.stderr)
                failed += 1
            else:
                print(f"  [FAIL] {rel} (expected {expected_tag}, got:\n{out})", file=sys.stderr)
                failed += 1
        else:
            if rc == 0:
                print(f"  [OK]   {rel}")
                passed += 1
            else:
                print(f"  [FAIL] {rel}\n{out}", file=sys.stderr)
                failed += 1
    print(f"==> probes: {passed} passed, {failed} failed")
    return 1 if failed else 0


def cmd_retro(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    retro_dir = ws.root / "docs" / "retrospectives"
    if not args or args[0] == "list":
        print("Milestone retrospectives:")
        for p in sorted(retro_dir.glob("*.md")):
            if p.name in ("README.md", "TEMPLATE.md"):
                continue
            print(f"  - docs/retrospectives/{p.name}")
        return 0

    if args[0] == "log":
        return cmd_vestrac(ws, ["log"])

    if args[0] == "new" and len(args) >= 2:
        slug = args[1]
        if slug.endswith(".md"):
            slug = slug[:-3]
        dest = retro_dir / f"{slug}.md"
        if dest.exists():
            print(f"error: retrospective already exists: {dest}", file=sys.stderr)
            return 1
        tmpl = (retro_dir / "TEMPLATE.md").read_text()
        today = datetime.date.today().isoformat()
        v_sha = git_head_short(ws.vestra_dir)
        host_desc = f"{ws.host.distro} {ws.host.arch}"
        if ws.vestrac.found and ws.vestrac.version:
            host_desc += f" ({ws.vestrac.version})"
        content = (
            tmpl.replace("YYYY-MM-DD", today)
            .replace("`<git-sha>`", f"`{v_sha}`")
            .replace("`<e.g., macOS aarch64 (Swift 6.4 / LLVM 23), Fedora 45 x86_64>`", host_desc)
            .replace("Milestone M<N> Retrospective: <Milestone Name>", f"Milestone Retrospective: {slug}")
        )
        dest.write_text(content)
        print(f"==> created {dest.relative_to(ws.root)}")
        return 0

    print("Usage: ./vb retro [list | new <mN-slug> | log]", file=sys.stderr)
    return 1


def _not_yet_implemented(cmd: str, milestone_step: str) -> int:
    print(f"error: `./vb {cmd}` is scheduled for {milestone_step} (not yet scaffolded)", file=sys.stderr)
    return 1


def cmd_abi(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    return run_abi(ws, args)


def cmd_build(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        print(f"==> building kernel + modules for {isa}")
        if build_kernel_isa(ws, isa) is None:
            return 1
        if build_modules_isa(ws, isa) is None:
            return 1
    return 0


def cmd_boot(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        if boot_one_isa(ws, isa) != 0:
            return 1
    return 0


def cmd_oracle(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    script = Path(args[0]) if len(args) >= 1 else (ws.root / "tests" / "oracle" / "shell.sh")
    if not script.is_file():
        print(f"error: script '{script}' not found", file=sys.stderr)
        return 1
    isas = _parse_isas(args[1:]) if len(args) > 1 else list(ALL_ISAS)
    if isas is None:
        return 1
    for isa in isas:
        res = run_oracle_one(ws, isa, script)
        if res is None:
            return 1
        body, status = res
        print(f"--- oracle {isa} (exit {status}) ---\n{body}", end="")
    return 0


def cmd_compare(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    script = Path(args[0]) if len(args) >= 1 else (ws.root / "tests" / "oracle" / "shell.sh")
    if not script.is_file():
        print(f"error: script '{script}' not found", file=sys.stderr)
        return 1
    isas = _parse_isas(args[1:]) if len(args) > 1 else list(ALL_ISAS)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        if compare_one_isa(ws, isa, script) != 0:
            return 1
    return 0


def cmd_interactive(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        if interactive_one_isa(ws, isa) != 0:
            return 1
    return 0


def cmd_disktest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    env = child_env(ws)
    for label, pkg_rel in (
        ("native Vestra M3 unit + 100k parser fuzz (tests/host_m3)", Path("tests/host_m3")),
        ("zero-unsafe stateless model checker (check/)", Path("check")),
    ):
        pkg_dir = ws.root / pkg_rel
        if pkg_dir.is_dir() and ws.vestrac.found:
            print(f"==> running {label}")
            rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(pkg_dir)], cwd=ws.root, env=env)
            if rc != 0:
                return rc
    for isa in isas:
        if disktest_one_isa(ws, isa) != 0:
            return 1
    print("==> disktest passed")
    return 0


def cmd_nettest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if not isas:
        return 1
    for isa in isas:
        rc = nettest_one_isa(ws, isa)
        if rc != 0:
            return rc
    return 0


def cmd_metaltest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        rc = metaltest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> metaltest passed")
    return 0


def cmd_modtest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        rc = modtest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> modtest passed")
    return 0


def cmd_avtest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    env = child_env(ws)
    host_h = ws.root / "tests" / "host_h"
    if host_h.is_dir() and ws.vestrac.found:
        print("==> running Track H native host unit + 50,000-iteration fuzz campaign (tests/host_h)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_h)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = avtest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> avtest passed")
    return 0


def cmd_drmtest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    env = child_env(ws)
    host_g = ws.root / "tests" / "host_g"
    if host_g.is_dir() and ws.vestrac.found:
        print("==> running Track G1-G2 native host unit + 50,000-iteration fuzz campaign (tests/host_g)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_g)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = drmtest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> drmtest passed")
    return 0


def cmd_adrentest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 2
    env = child_env(ws)
    host_g6 = ws.root / "tests" / "host_g6"
    if host_g6.is_dir() and ws.vestrac.found:
        print("==> running Track G6 native host unit + 50,000-iteration fuzz campaign (tests/host_g6)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_g6)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = adrentest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> adrentest passed")
    return 0


def cmd_radtest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 2
    env = child_env(ws)
    host_g5 = ws.root / "tests" / "host_g5"
    if host_g5.is_dir() and ws.vestrac.found:
        print("==> running Track G5 native host unit + 50,000-iteration fuzz campaign (tests/host_g5)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_g5)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = radtest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> radtest passed")
    return 0


def cmd_panthtest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    env = child_env(ws)
    host_g4 = ws.root / "tests" / "host_g4"
    if host_g4.is_dir() and ws.vestrac.found:
        print("==> running Track G3/G4/M8 native host unit + 50,000-iteration fuzz campaign (tests/host_g4)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_g4)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = panthtest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> panthtest passed")
    return 0


def cmd_heterotest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    env = child_env(ws)
    host_g4 = ws.root / "tests" / "host_g4"
    if host_g4.is_dir() and ws.vestrac.found:
        print("==> running Track G3/G4/M8 native host unit + 50,000-iteration fuzz campaign (tests/host_g4)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_g4)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = heterotest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> heterotest passed")
    return 0


def cmd_ctest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = list(args) if args else list(ALL_ISAS)
    for isa in isas:
        if isa not in ALL_ISAS:
            print(f"error: unknown ISA '{isa}'", file=sys.stderr)
            return 2
    env = child_env(ws)
    host_c = ws.root / "tests" / "host_c"
    if host_c.is_dir() and ws.vestrac.found:
        print("==> running Track C1/C3 native host unit + 50,000-iteration fuzz campaign (tests/host_c)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_c)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = ctest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> ctest passed")
    return 0


def cmd_powertest(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    env = child_env(ws)
    host_m7 = ws.root / "tests" / "host_m7"
    if host_m7.is_dir() and ws.vestrac.found:
        print("==> running M7 native host unit + 50,000-iteration fuzz campaign (tests/host_m7)")
        rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(host_m7)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    for isa in isas:
        rc = powertest_one_isa(ws, isa)
        if rc != 0:
            return rc
    print("==> powertest passed")
    return 0


def cmd_bench(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    enforce = "--enforce" in args
    isa_args = [a for a in args if a != "--enforce"]
    isas = _parse_isas(isa_args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    return run_bench(ws, isas, enforce=enforce)


def cmd_metalimg(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        rc = metalimg_one_isa(ws, isa)
        if rc != 0:
            return rc
    return 0


def cmd_multiuser(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    isas = _parse_isas(args)
    if isas is None:
        return 1
    if cmd_check(ws, []) != 0:
        return 1
    for isa in isas:
        if multiuser_one_isa(ws, isa) != 0:
            return 1
    print("==> multiuser passed")
    return 0


def cmd_measure(ws: WorkspaceEnv, args: Sequence[str]) -> int:
    measure_dir = ws.root / "tests" / "measure"
    if not measure_dir.is_dir():
        print("error: tests/measure/ missing", file=sys.stderr)
        return 1
    print("==> contract baseline files verified under docs/contract/{amd64,arm64,riscv64}/")
    for isa in ALL_ISAS:
        sc = ws.root / "docs" / "contract" / isa / "syscall.txt"
        io = ws.root / "docs" / "contract" / isa / "ioctl.txt"
        if not sc.is_file() or not io.is_file():
            print(f"error: missing contract baseline for {isa}", file=sys.stderr)
            return 1
        sc_n = sum(1 for _ in sc.read_text().splitlines() if _.strip())
        io_n = sum(1 for _ in io.read_text().splitlines() if _.strip())
        print(f"  [OK] {isa}: {sc_n} measured syscalls, {io_n} measured ioctls (4ae5cb639ea4)")
    return 0


def cmd_dump(_ws: WorkspaceEnv, args: Sequence[str]) -> int:
    return run_dump(args)


def cmd_test(ws: WorkspaceEnv, _args: Sequence[str]) -> int:
    if cmd_check(ws, []) != 0:
        return 1
    if cmd_abi(ws, ["--check"]) != 0:
        return 1
    if cmd_probe(ws, []) != 0:
        return 1
    env = child_env(ws)
    for label, pkg_rel in (
        ("native Vestra host test (tests/host_foundation)", Path("tests/host_foundation")),
        ("native Vestra M1 unit tests (tests/host_m1)", Path("tests/host_m1")),
        ("native Vestra M2 unit tests (tests/host_m2)", Path("tests/host_m2")),
        ("native Vestra M3 unit + 100k fuzz (tests/host_m3)", Path("tests/host_m3")),
        ("native Vestra M4 unit tests (tests/host_m4)", Path("tests/host_m4")),
        ("native Vestra M5 net/TCP + 100k fuzz (tests/host_m5)", Path("tests/host_m5")),
        ("native Vestra M6 AML/50k-fuzz/sched (tests/host_m6)", Path("tests/host_m6")),
        ("native Vestra Track K ELF64/50k-fuzz (tests/host_k)", Path("tests/host_k")),
        ("native Vestra Track H input/sound + 50k fuzz (tests/host_h)", Path("tests/host_h")),
        ("native Vestra Track G1-G2 DRM/fences + 50k fuzz (tests/host_g)", Path("tests/host_g")),
        ("native Vestra Track G3/G4/M8 Panthor/Linlon/QoS + 50k fuzz (tests/host_g4)", Path("tests/host_g4")),
        ("native Vestra Track G5 Radeon RDNA2/SI + 50k fuzz (tests/host_g5)", Path("tests/host_g5")),
        ("native Vestra Track G6 Adreno 690 / MDSS v8.1 + 50k fuzz (tests/host_g6)", Path("tests/host_g6")),
        ("native Vestra Track C1/C3 Jails/VNET + pf + 50k fuzz (tests/host_c)", Path("tests/host_c")),
        ("native Vestra M7 power/thermal + 50k fuzz (tests/host_m7)", Path("tests/host_m7")),
        ("zero-unsafe stateless model checker (check/)", Path("check")),
    ):
        pkg_dir = ws.root / pkg_rel
        if pkg_dir.is_dir() and ws.vestrac.found:
            print(f"==> running {label}")
            rc = _run_stream([str(ws.vestrac.path), "run", "--package", str(pkg_dir)], cwd=ws.root, env=env)
            if rc != 0:
                return rc
    dump_test = ws.root / "tests" / "test_dump.py"
    if dump_test.is_file():
        print("==> running crash dump reader test (tests/test_dump.py)")
        rc = _run_stream([sys.executable, str(dump_test)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    neg_checks = ws.root / "tests" / "test_build_checks.py"
    if neg_checks.is_file():
        print("==> running negative build-check & audit gates (tests/test_build_checks.py)")
        rc = _run_stream([sys.executable, str(neg_checks)], cwd=ws.root, env=env)
        if rc != 0:
            return rc
    print("==> test passed")
    return 0


def cmd_clean(ws: WorkspaceEnv, _args: Sequence[str]) -> int:
    bdir = ws.root / "build"
    if bdir.exists():
        shutil.rmtree(bdir)
        print(f"==> removed {bdir}")
    else:
        print("==> build/ already clean")
    return 0
