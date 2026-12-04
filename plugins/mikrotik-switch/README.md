# MikroTik switch

Manage a CRS312-4C+8XG-RM from an agent session. A factory unit boots RouterOS, where SSH can inspect the switch and make configuration changes. If the unit runs SwOS, the skill guides the browser through the IPv4 management UI, directly or over a loopback-only SSH forward to a separate management host.

## Install

In Claude Code, add the marketplace once and install the plugin.

```text
/plugin marketplace add karmaterminal/thornfield-plugins
/plugin install mikrotik-switch@thornfield-plugins
```

In GitHub Copilot CLI, use the same marketplace.

```sh
copilot plugin marketplace add karmaterminal/thornfield-plugins
copilot plugin install mikrotik-switch@thornfield-plugins
```

On the machine that will run SSH, [configure an alias and verify the host key](skills/mikrotik-switch/references/commission.md). Use Python 3 and OpenSSH for the read helper. A separate change account and a persistent terminal are used for the RouterOS write recipes.

For a router and two dual-NIC machines, follow the [three-pair LACP recipe](skills/mikrotik-switch/references/lacp.md). It covers the port map, the management cutover, bridge and VLAN membership, per-peer verification and a bidirectional throughput test.

## Automation and observability

- Use [scripting and scheduler policy](skills/mikrotik-switch/references/scripting.md) for functions, one-shots with cleanup, startup, recurring jobs and permission denials. The Discord recipe reuses a sender already present on the switch.
- Use [Netwatch](skills/mikrotik-switch/references/netwatch.md) for one down/recovered pair and bounded evidence from the switch. The template installs disabled when imported.
- Use [API access](skills/mikrotik-switch/references/api.md) for REST and native TLS reads, and [SNMP and syslog](skills/mikrotik-switch/references/telemetry.md) for the SNMPv3 metrics and Loki logs pipelines.
- The SSH helper now inventories script, scheduler, probe, API and SNMP metadata. Scripts and deployment examples run only when someone applies them.

## Try it

- “On `crs312-read`, show me the policy on discord-send and the next run of its scheduler entry without exposing either body.”
- “On `crs312-read`, which ports negotiated 10G, and which medium is active on each combo port?”
- “Using `crs312-read`, check whether the active bridge ports have hardware offload.”
- “Move the storage host's access port to the existing VLAN 30. Use `crs312-change`, verify it from the host, and roll back if the checks fail.”
- “The switch is running SwOS. Open its management UI through my management jump host and check the error counters.”

The [skill](skills/mikrotik-switch/SKILL.md) lists all read topics. The helper runs fixed commands on demand and returns the switch's output. Changes use the documented RouterOS CLI or the SwOS browser controls. SSH identities, credentials and local network topology stay in your deployment configuration.

## Verification

The automation recipes were exercised on an isolated MikroTik CHR running RouterOS 7.20.6.
The Discord tests used a local logging function. REST and native API reads used verified TLS.
An OTel Contrib 0.137.0 collector polled SNMPv3 interface counters from CHR and received
its UDP syslog, then delivered both signals to local OTLP test endpoints.

The marketplace suite includes SSH fixtures. From a repository checkout, run
`MIKROTIK_TEST_CHR=lab-alias python3 tests/mikrotik-switch/test_routeros_chr.py`
to exercise one-shot cleanup and Netwatch transitions on a disposable CHR.
The test needs OpenSSH/SFTP and a CHR account authorized to create temporary scripts,
schedules, a loopback bridge and a probe. It substitutes a local notifier and uses a
documentation IP. Package installation runs none of these tests.

## Why this package uses OpenSSH

For one switch, an SSH alias, device-side account policies and a handful of repeatable queries are enough. A persistent interactive session also gives a port or VLAN change an owner who can observe Safe Mode and verify it before commit. This package adds no service or hooks.

For clients limited to MCP, [wiresage/mikrotik-mcp](https://github.com/wiresage/mikrotik-mcp) is a separate RouterOS SSH integration with inventory and a read-only tool catalog. Use a restricted RouterOS account to enforce privileges on the device. An MCP adapter still needs the underlying OS to expose the transport it uses.

[Privacy](https://github.com/karmaterminal/thornfield-plugins/blob/main/PRIVACY.md#mikrotik-switch) · [MIT license](LICENSE)
