# Track C1 & C3 Bring-Up & Verification Report (Hierarchical Jails, Per-Jail VNET, `pf(4)`, & Virtual L2/L3 Interfaces)

*Published: 2026-12-31.*

VestraBSD Track C1 and Track C3 deliver FreeBSD 16.0-CURRENT hierarchical jails with per-jail `VNET` network stacks, the `pf(4)` stateful packet filter and NAT/RDR engine, and all five virtual L2/L3 network interfaces (`epair`, `bridge`, `vlan`, `tun`/`tap`, `lagg`) — implemented at **100% zero-unsafe** across every Layer 2, Layer 5, and Layer 6 module, and verified across `amd64`, `arm64`, and `riscv64` with **unmodified stock FreeBSD 16.0-CURRENT `jail(8)`, `jls(8)`, `jexec(8)`, `ifconfig(8)`, `ping(8)`, and `pfctl(8)`**.

## 1. Architecture & Zero-Unsafe Scope

- **Track C1 — Hierarchical Jails & Per-Jail VNET ([`docs/lld/jails.md`](../lld/jails.md)):** 100% zero-unsafe.
  - Pure Layer 2 prison hierarchy (`packages/lib/jail/src/jail.vst`): `PrisonTable`, `PrisonRecord`, `PrisonSpec`, `prisonCreate`/`prisonUpdate`/`prisonMarkDyingSubtree`/`prisonReapZeroRefs`, monotonic permission narrowing across nested jails, `children.max` enforcement, `prisonIsDescendant`, and IPv4/IPv6 address confinement.
  - Layer 5 process & credential integration (`packages/services/proc/src/jail.vst`, `packages/services/proc/src/table.vst`, `packages/lib/auth/src/auth.vst`): `RANK_JAIL = 16`, `fork`/`exit` prison refcounting, hierarchical `procForEachVisible`, `procAttachJail`, `procKillJailSubtree`, `FILE_JAILDESC` descriptors, and jail-scoped `authorize()`.
  - Layer 6 syscalls & sysctls (`packages/contract/syscall/src/c_ops.vst`, `packages/contract/syscall/src/sysctl.vst`): `jail` (338), `jail_attach` (436), `jail_get` (506), `jail_set` (507), `jail_remove` (508), `jail_attach_jd` (597), `jail_remove_jd` (598), `security.jail.{jailed,vnet,list,param.*}` (`libjail` dynamic parameter discovery), and per-jail `kern.hostname`.
- **Track C3 — Virtual Interfaces & `pf(4)` ([`docs/lld/pf.md`](../lld/pf.md)):** 100% zero-unsafe.
  - Multi-VNET `NetStack` (`packages/services/net/src/netstack.vst`, `bpf.vst`, `transport.vst`, `socket.vst`): `MAX_VNETS = 8` isolated network stacks (`netVnetCreate`/`netVnetDestroy`/`netIfMoveVnet`), `SIOCIFCREATE`/`SIOCIFDESTROY`/`SIOCIFGCLONERS`/`SIOCSIFVNET`/`SIOCSIFRVNET`, `epair` cross-VNET virtual wire pairs, `bridge` L2 MAC-learning FDB/flooding/ageing (`SIOCGDRVSPEC`/`SIOCSDRVSPEC`), IEEE 802.1Q `vlan` tagging/demux (`SIOCSETVLAN`/`SIOCGETVLAN`), `lagg` failover/roundrobin/loadbalance/LACP (`SIOCSLAGG*`/`SIOCGLAGG*`), clonable `/dev/tun*`/`/dev/tap*` (`packages/services/net/src/tun.vst`, `RANK_NET_TUN = 33`), and `net.inet.ip.forwarding`.
  - Pure Layer 2 `pf(4)` engine (`packages/lib/pf/src/pf.vst`) & Layer 5 service (`packages/services/net/src/pf.vst`, `RANK_PF = 32`): per-VNET `[8]PfEngine`, last-match & `quick` filter rules, stateful TCP/UDP/ICMP dual-key (`wireKey`/`stackKey`) tracking, SNAT/RDR/BINAT with in-place RFC 1624 incremental IPv4/IPv6+TCP/UDP checksum rewriting, longest-prefix CIDR tables with `!negation`, scrub (`min-ttl`/`max-mss`), atomic ticketed rule transactions, FreeBSD 16 `NETLINK_GENERIC` `"pfctl"` family (`PF_GENL_FAMILY_ID = 32`) handler, and `/dev/pf` ioctls (including packed FreeBSD `nvlist` `DIOCGETSYNCOOKIES` and `DIOCRGETTABLES`).

## 2. Automated Verification (`./vb ctest`)

```sh
./vb ctest amd64 arm64 riscv64
```

Verified on all three ISAs (`amd64`, `arm64`, `riscv64`) on 2026-12-31 running unmodified stock FreeBSD 16 `jail(8)`, `jls(8)`, `jexec(8)`, `ifconfig(8)`, `ping(8)`, `pfctl(8)`, and [`tests/c/c_jail_pf_test.c`](../../tests/c/c_jail_pf_test.c):

| Check | `amd64` | `arm64` | `riscv64` |
| :--- | :---: | :---: | :---: |
| Stock `jail -c vnet`, `jls`, `jexec`, `lo0`-only VNET isolation, nested child jail `sub1` (`C1_JAIL_HIERARCHY_OK`) | PASS | PASS | PASS |
| `epair0`/`epair1` + `bridge0` + `ifconfig epair*b vnet`, Host↔Jail1 & Jail1↔Jail2 ping + FDB (`C3_BRIDGE_EPAIR_VNET_OK`) | PASS | PASS | PASS |
| Cross-VNET TCP stream `10.99.0.2:18080` (`C1_CROSS_VNET_TCP_OK`) | PASS | PASS | PASS |
| IEEE 802.1Q `vlan0`/`vlan1` over `epair2a`/`epair2b` ping (`C3_VLAN_8021Q_OK`) | PASS | PASS | PASS |
| `lagg0` `failover` + member port attach/query/destroy (`C3_LAGG_OK`) | PASS | PASS | PASS |
| Stock `pfctl -e`, `-si`, `-f /tmp/pf.conf`, `-sr`, `-t bad -T show` + block `10.99.0.3` (`C3_PF_BLOCK_OK`) | PASS | PASS | PASS |
| Stock `pfctl -t bad -T delete 10.99.0.3` -> pass + state (`pfctl -ss`) + `-F all` + `-d` (`C3_PF_PASS_STATE_OK`) | PASS | PASS | PASS |
| `c_jail_pf_test`: `JAIL_GET_DESC`/`jail_attach_jd`/`jail_remove_jd`, IPv4 bind confinement, `/dev/tun0` ICMP echo & `/dev/tap0` (`C_JAIL_PF_BIN_PASS`) | PASS | PASS | PASS |
| Clean VNET jail & virtual interface teardown (`jls` empty, `VB_CTEST_ALL_PASS`, `halt -p`) | PASS | PASS | PASS |

## 3. Regressions & Static Audit

- **`./vb check`:** 0 new `unsafe-audit.tsv` entries across all 3 ISAs (locked at 156 audited entries; **82.7%** whole-kernel zero-unsafe across 102,918 LOC in 44 packages + `check/`, plus 6 zero-unsafe `.ko` module `impl`s, 0 `.S` files).
- **`./vb test`:** `abi --check` (380 headers, 98 errnos, 494 syscalls, 577 ioctls), 16/16 compiler probes, all 13 host/fuzz suites including [`tests/host_c`](../../tests/host_c/src/main.vst) (50,000-iteration jail/VNET/pf filter+state+NAT+RDR+table fuzz), `check/` **37/37 clean models passed, 46/46 planted bugs caught** (Models 35–37 added for `jail-vnet-teardown`, `pf-ruleset-swap`, and `bridge-epair-loop`), crash dump test, and 9/9 negative build gates.
- **Cross-subsystem regressions:** `./vb nettest amd64` (Stage 1a/1b 100% FreeBSD 16 oracle parity + forced `vtnet0` unbind `ledger_rem=0` + Stage 2 dual-VM 128 KiB CUBIC & NewReno under 5% loss + 5% reorder) and `./vb multiuser amd64` (100% FreeBSD 16 oracle parity + clean `fsck_ffs`) both PASS.
