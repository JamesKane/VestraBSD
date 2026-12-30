# Milestone M<N> Retrospective: <Milestone Name>

- **Date:** YYYY-MM-DD
- **Vestra commit:** `<git-sha>`
- **Host environment(s):** `<e.g., macOS aarch64 (Swift 6.4 / LLVM 23), Fedora 45 x86_64>`
- **Kernel targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64`
- **VestraBSD packages touched:** `<list>`
- **`vestrac audit` summary:** `<unsafe discharges, asm blocks, linkage attrs, max stack depth>`

---

## 1. What Went Well

Concrete wins where Vestra's design made kernel code safer, cleaner, or faster to write than C23 (ModernBSD). Include specific modules/types and short code snippets where illuminating.

- **Ownership & `linear` types:** ...
- **`nonescaping` views & `@bounded` / `@disjoint`:** ...
- **Capabilities (`using` / `with`) & `forbid`:** ...
- **`comptime`, reflection & `@when(cfg.*)`:** ...
- **Codegen quality / performance vs ModernBSD C23:** ...

---

## 2. Compiler Bugs Hit (Mac, Linux, and Freestanding)

Issues where `vestrac` crashed, rejected valid `SPEC.md` code, accepted invalid code, or miscompiled.

| ID | Host / Target | Phase (Syntax/Sema/Comptime/VIL/MIR/LLVM/Link) | Summary | Minimal Repro | Workaround (`VB-WORKAROUND-*`) | Upstream Status |
|---|---|---|---|---|---|---|
| BUG-M<N>-01 | | | | `tests/repros/...` | | Open / Reported / Fixed |

### Detailed bug notes & minimal repros

#### BUG-M<N>-01: `<title>`
- **Expected (`SPEC.md` §X.Y):** ...
- **Observed:** ...
- **Workaround:** ...

---

## 3. Language Friction & Ergonomics

Places where `SPEC.md` behaved as specified, but created notable friction or boilerplate in kernel code.

| ID | Spec § | Subsystem | Friction Description | Frequency / Impact | Suggested Direction |
|---|---|---|---|---|---|
| ERG-M<N>-01 | | | | | |

---

## 4. Diagnostics, Stdlib & Tooling Feedback

- **Error messages (`vestrac check` / `--message-format short`):** which diagnostics helped, which were confusing or pointed at the wrong line.
- **`vestrac audit` (`--unsafe`, `--capabilities`, `--asm`, `--linkage`, `--stack`):** accuracy, false positives, missing filters.
- **`vestrac fmt` & `vestra-lsp`:** formatting/editor experience.
- **Build & check times:** full build, incremental check, `--all-targets`, `comptime` step budgets hit.
- **Standard library (`std.*`):** what freestanding `std` modules worked cleanly in the kernel, what was missing.

---

## 5. Active Workarounds Carried Forward

| Workaround ID | Location(s) | Reason | Removal Trigger |
|---|---|---|---|
| `VB-WORKAROUND-01` | | | |

---

## 6. Prioritized Recommendations for the Vestra Team

### P0 — Compiler bugs / target blockers (no spec change)
1. ...

### P1 — Diagnostics, tooling, or stdlib improvements (no freeze question)
1. ...

### P2 — Language / Spec RFD candidates (for post-freeze review)
1. ...
