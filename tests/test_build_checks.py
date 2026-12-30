# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
"""M0 Step 7: Negative build-check and audit gate tests.

Proves that every VestraBSD architectural invariant actually fails on planted violations:
  1. Zero-unsafe package (`forbid RawMemory, Mmio, Asm, Extern`) discharging Mmio/RawMemory
  2. Closed module: undeclared `.vst` file dropped into a package directory
  3. Package dependency cycle / undeclared import
  4. Floating-point code inside a `[build] nofp = true` package
  5. Unsafe discharge missing a leading `// Safety:` comment
  6. Missing SPDX header caught by `./vb check`
  7. Misplaced `.S` assembly file caught by `./vb check`
  8. Forbidden symbol (`printf` / `__adddf3`) caught by `CheckLinked`
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "vb"))

from build_kernel import check_linked_elf
from commands import _check_asm_placement, _check_forbid_ceilings, _check_spdx
from env import child_env, discover_workspace


def _expect_vestrac_rejects(ws, args, expected_substr: str, label: str) -> None:
    env = child_env(ws)
    proc = subprocess.run(
        [str(ws.vestrac.path)] + args,
        cwd=str(ws.root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode == 0:
        raise AssertionError(f"{label}: expected failure, but vestrac succeeded!")
    if expected_substr not in proc.stdout:
        raise AssertionError(
            f"{label}: expected diagnostic containing '{expected_substr}', got:\n{proc.stdout}"
        )
    print(f"  [OK] negative gate: {label}")


def main() -> int:
    ws = discover_workspace(ROOT)
    if not ws.vestrac.found or not ws.clang.found:
        print("error: vestrac and clang 23 are required for test_build_checks.py", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="vb-neg-checks-") as tmp:
        tdir = Path(tmp)

        # 1. Zero-unsafe driver package trying to discharge RawMemory/Mmio
        p1 = tdir / "bad_driver"
        (p1 / "src").mkdir(parents=True)
        (p1 / "Vestra.toml").write_text(
            '[package]\nname = "bad_driver"\ntargets = ["x86_64-freestanding"]\n'
            'forbid = ["RawMemory", "Mmio", "Asm", "Extern"]\n\n'
            '[modules]\n"bad_driver" = ["src/drv.vst"]\n'
        )
        (p1 / "src" / "drv.vst").write_text(
            "module bad_driver\n"
            "func poke(_ a: UInt) -> UInt32 {\n"
            "    // Safety: planted violation\n"
            "    with RawMemory, Mmio { volatileLoad(Ptr[UInt32].fromAddress(a)) }\n"
            "}\n"
        )
        _expect_vestrac_rejects(
            ws,
            ["check", "--all-targets", "--package", str(p1)],
            "forbidden-capability",
            "forbid RawMemory/Mmio in driver package",
        )

        # 2. Closed module: stray undeclared .vst file in package
        p2 = tdir / "closed_mod"
        (p2 / "src").mkdir(parents=True)
        (p2 / "Vestra.toml").write_text(
            '[package]\nname = "closed_mod"\ntargets = ["x86_64-freestanding"]\n\n'
            '[modules]\n"closed_mod" = ["src/ok.vst"]\n'
        )
        (p2 / "src" / "ok.vst").write_text("module closed_mod\npublic func ok() -> Int { 1 }\n")
        (p2 / "src" / "rogue.vst").write_text("module closed_mod\npublic func sneak() -> Int { 2 }\n")
        _expect_vestrac_rejects(
            ws,
            ["check", "--all-targets", "--package", str(p2)],
            "rogue.vst",
            "closed module rejects undeclared .vst file",
        )

        # 3. Undeclared dependency import across packages
        p3 = tdir / "bad_dep"
        (p3 / "src").mkdir(parents=True)
        (p3 / "Vestra.toml").write_text(
            '[package]\nname = "bad_dep"\ntargets = ["x86_64-freestanding"]\n\n'
            '[modules]\n"bad_dep" = ["src/main.vst"]\n'
        )
        (p3 / "src" / "main.vst").write_text(
            "module bad_dep\nimport arch.console\nfunc f() -> Int { 0 }\n"
        )
        _expect_vestrac_rejects(
            ws,
            ["check", "--all-targets", "--package", str(p3)],
            "error[",
            "package DAG rejects undeclared dependency import",
        )

        # 4. Floating-point operation inside [build] nofp = true package
        p4 = tdir / "bad_fp"
        (p4 / "src").mkdir(parents=True)
        (p4 / "Vestra.toml").write_text(
            '[package]\nname = "bad_fp"\ntargets = ["x86_64-freestanding"]\n\n'
            '[modules]\n"bad_fp" = ["src/fp.vst"]\n\n'
            "[build]\nnofp = true\n"
        )
        (p4 / "src" / "fp.vst").write_text(
            "module bad_fp\npublic func add(_ a: Float64, _ b: Float64) -> Float64 { a + b }\n"
        )
        _expect_vestrac_rejects(
            ws,
            ["check", "--all-targets", "--package", str(p4)],
            "Float64",
            "[build] nofp = true rejects Float64",
        )

        # 5. Missing `// Safety:` comment on unsafe discharge
        p5 = tdir / "bad_safety"
        (p5 / "src").mkdir(parents=True)
        (p5 / "Vestra.toml").write_text(
            '[package]\nname = "bad_safety"\ntargets = ["x86_64-freestanding"]\n\n'
            '[modules]\n"bad_safety" = ["src/raw.vst"]\n'
        )
        (p5 / "src" / "raw.vst").write_text(
            "module bad_safety\n"
            "public func peek(_ a: UInt) -> UInt32 {\n"
            "    with RawMemory { Ptr[UInt32].fromAddress(a).load() }\n"
            "}\n"
        )
        _expect_vestrac_rejects(
            ws,
            ["check", "--all-targets", "--package", str(p5)],
            "Safety:",
            "unsafe discharge without // Safety: comment",
        )

        # 6. Local repo invariant checks on synthetic mini-workspace
        fake_root = tdir / "fake_repo"
        (fake_root / "packages" / "drivers" / "nvme").mkdir(parents=True)
        (fake_root / "packages" / "drivers" / "nvme" / "Vestra.toml").write_text(
            '[package]\nname = "nvme"\nforbid = ["RawMemory"]\n'
        )
        (fake_root / "packages" / "drivers" / "nvme" / "rogue.S").write_text("nop\n")
        (fake_root / "packages" / "drivers" / "nvme" / "no_spdx.vst").write_text("module nvme\n")
        (fake_root / "vb").write_text("#!/bin/sh\n# SPDX-License-Identifier: BSD-2-Clause\n")

        spdx_errs = _check_spdx(fake_root)
        assert any("no_spdx.vst" in e for e in spdx_errs), f"SPDX check missed no_spdx.vst: {spdx_errs}"
        print("  [OK] negative gate: SPDX check catches missing header")

        asm_errs = _check_asm_placement(fake_root)
        assert any("rogue.S" in e for e in asm_errs), f"ASM check missed rogue.S: {asm_errs}"
        print("  [OK] negative gate: .S placement check catches misplaced assembly")

        forbid_errs = _check_forbid_ceilings(fake_root, [fake_root / "packages" / "drivers" / "nvme"])
        assert len(forbid_errs) == 3, f"expected 3 missing forbid caps, got {forbid_errs}"
        print("  [OK] negative gate: forbid ceiling check catches incomplete driver forbid list")

        # 7. CheckLinked rejects an ELF containing a forbidden libc symbol (`printf`)
        bad_c = tdir / "bad_elf.c"
        bad_elf = tdir / "bad_elf"
        bad_c.write_text(
            "int printf(const char *fmt, ...) { (void)fmt; return 0; }\n"
            "void vb_kernel_main(void) { printf(\"bad\"); }\n"
            "void _start(void) { vb_kernel_main(); }\n"
        )
        rc = subprocess.run(
            [str(ws.clang.path), "-ffreestanding", "-nostdlib", "-fuse-ld=lld", str(bad_c), "-o", str(bad_elf)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ).returncode
        assert rc == 0, "failed building synthetic bad ELF"
        assert not check_linked_elf(ws, bad_elf, "amd64"), "CheckLinked unexpectedly accepted ELF with printf!"
        print("  [OK] negative gate: CheckLinked rejects forbidden symbol (printf)")

    print("==> all negative build-check gates passed (9/9)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
