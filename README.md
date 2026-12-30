# thornfield-plugins

A small, curated plugin marketplace for Claude Code or GitHub Copilot CLI. Each plugin is general-purpose,
self-contained, MIT licensed, and tested in CI on every change.

## Codex marketplace

The opt-in Codex catalog currently offers the instructions-only causal proof workflow. It is separate from the
Claude Code catalog; entries with hooks, MCP servers, or other
runtime-specific components are not included in this initial catalog.

On the machine/account running your Codex client, register the repository:

```bash
codex plugin marketplace add karmaterminal/thornfield-plugins
codex plugin list --marketplace thornfield-plugins
```

For OpenClaw's **native Codex** runtime, the marketplace must be visible to
the gateway's Codex app-server, not just to a separate terminal's Codex
profile. A conversation bound to a checkout can also discover its
`.agents/plugins/marketplace.json` directly. In that Codex conversation,
the owner or a gateway admin sends:

```text
/codex plugins available causal-bug-proof
/codex plugins install causal-bug-proof@thornfield-plugins
/codex plugins status causal-bug-proof@thornfield-plugins
```

Start a new Codex conversation to verify a skill is visible; plugin status
alone does not check skills. No gateway restart is required for this
Codex-policy change. Refresh a configured Git marketplace with
`codex plugin marketplace upgrade thornfield-plugins`; that refreshes the catalog,
not the installed plugin or OpenClaw policy by itself.

This is not the same as `openclaw plugins install`, which installs an
OpenClaw bundle and can serve non-Codex runtimes. Use one route per skill on
a seat to avoid publishing two copies.

## Add the marketplace

In Claude Code:

```
/plugin marketplace add karmaterminal/thornfield-plugins
```

Then install a plugin by name, for example `/plugin install learned-skills@thornfield-plugins`.

In GitHub Copilot CLI:

```sh
copilot plugin marketplace add karmaterminal/thornfield-plugins
copilot plugin install learned-skills@thornfield-plugins
```

## Plugins

| Plugin | What it does |
| --- | --- |
| [learned-skills](plugins/learned-skills/) | Turns repeated work into reviewable skills using Claude Code or GitHub Copilot CLI, with a confined background review, a notice and one-command undo. Opt-in per project. Read its README for data and cost disclosures. |
| [causal-bug-proof](plugins/causal-bug-proof/) | Proves a bug's cause instead of guessing it: a fossil test that fails today, a traced code path and history, the smallest fix, and a revert that brings the failure back. Instructions only: no hooks, servers or background runs. |
| [summon-human](plugins/summon-human/) | Lets an agent ask [frond-alarm](https://github.com/karmaterminal/frond-alarm) to phone figs, the Thornfield frond's human, and read what happened, using only the caller's GitHub token. For callers the alarm lists; a skill and a standard-library script, no hooks or servers. |
| [mikrotik-switch](plugins/mikrotik-switch/) | Manage a CRS312 via RouterOS SSH or SwOS web access. Includes LACP, Safe Mode changes, scripting and Netwatch, API access, and SNMPv3/OTel monitoring. |
| [nanokvm-console](plugins/nanokvm-console/) | A local MCP bridge to NanoKVM consoles: screenshot, mouse and keyboard for one or many boxes. Each box is pinned by its certificate's public key before anything is sent, and its API key stays in a private file. Media tools only when you name them. |

## Contributing

Each plugin lives in `plugins/NAME/` with its own `.claude-plugin/plugin.json`, a matching root
`plugin.json` ([Agent Plugins 1.0.0](https://github.com/agentplugins/agent-plugins-spec)), a
README and a CHANGELOG. `scripts/validate.sh` runs the manifest checks and every plugin's tests;
CI runs the same script.

## Privacy

What each plugin reads, writes and sends: [PRIVACY.md](PRIVACY.md).

## Support

Questions, bugs and ideas: [GitHub issues](https://github.com/karmaterminal/thornfield-plugins/issues).
Security issues: report them privately through GitHub's private vulnerability reporting, as
[SECURITY.md](SECURITY.md) describes. Please don't open a public issue for one.

License: [MIT](LICENSE).
