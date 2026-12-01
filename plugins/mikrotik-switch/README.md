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

## Try it

- “On `crs312-read`, which ports negotiated 10G, and which medium is active on each combo port?”
- “Using `crs312-read`, check whether the active bridge ports have hardware offload.”
- “Move the storage host's access port to the existing VLAN 30. Use `crs312-change`, verify it from the host, and roll back if the checks fail.”
- “The switch is running SwOS. Open its management UI through my management jump host and check the error counters.”

The [skill](skills/mikrotik-switch/SKILL.md) lists all read topics. The helper runs fixed commands on demand and returns the switch's output. Changes use the documented RouterOS CLI or the SwOS browser controls. SSH identities, credentials and local network topology stay in your deployment configuration.

## Why this package uses OpenSSH

For one switch, an SSH alias, device-side account policies and a handful of repeatable queries are enough. A persistent interactive session also gives a port or VLAN change an owner who can observe Safe Mode and verify it before commit. This package adds no service or hooks.

For clients limited to MCP, [wiresage/mikrotik-mcp](https://github.com/wiresage/mikrotik-mcp) is a separate RouterOS SSH integration with inventory and a read-only tool catalog. Use a restricted RouterOS account to enforce privileges on the device. An MCP adapter still needs the underlying OS to expose the transport it uses.

[Privacy](https://github.com/karmaterminal/thornfield-plugins/blob/main/PRIVACY.md#mikrotik-switch) · [MIT license](LICENSE)
