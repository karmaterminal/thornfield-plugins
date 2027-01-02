# NanoKVM console

Drive a NanoKVM's keyboard, mouse and screen from an agent session. The plugin is a small MCP server
that runs on your machine over stdio and forwards six console tools (and, if you name them, the media
tools) to the MCP endpoint of each NanoKVM you configure: one box or many, each under its own name.

It is written for boxes running [NanoKVM-Go](https://github.com/sipeed/NanoKVM-Go), whose web
server offers MCP at `https://BOX/api/mcp` behind an API key. The plugin ships no addresses and no keys:
you write a targets file and one private key file per box.

- **Pinned before anything is sent.** A NanoKVM serves a self-signed certificate for `localhost`, so
  ordinary certificate checks can't work. The bridge checks the SHA-256 of the certificate's public key
  (its SPKI pin) on every connection, before it writes a single HTTP byte. A box with another key gets
  nothing, not even the request line.
- **The key stays in its file.** The bridge reads the API key at each request from a file that must be
  yours, a regular file and unreadable by anyone else. It sends the key only to the configured host and
  port, never follows a redirect, and never prints it.
- **Least tools by default.** Screenshot, mouse and keyboard only. Media tools appear only for a box
  whose entry names them. Tools the bridge doesn't know (for example a box's Memory Fabric tools) are
  never forwarded.

Requirements: Node.js 22 or later (the bridge uses only its standard library), on Linux or macOS. A
NanoKVM running NanoKVM-Go with its MCP service on and HTTPS (the default). OpenSSL and an SSH login to
the box, once, to read its pin.

## Install

In Claude Code, add the marketplace once and install the plugin.

```text
/plugin marketplace add karmaterminal/thornfield-plugins
/plugin install nanokvm-console@thornfield-plugins
```

The plugin declares its server in `.mcp.json`, which Claude Code starts on its own. The
[Agent Plugins](https://github.com/agentplugins/agent-plugins-spec) form is `mcp.json`. GitHub Copilot
CLI installs from the same marketplace; its loading of plugin MCP servers is not exercised by this
repository's tests.

## Set up a box

The names and addresses below are examples. Use your own.

**1. Turn on MCP and copy the key.** In the box's web UI, open Settings, then AI. Turn on
**MCP Service** and copy the **API Key** (the box may ask you to verify with two-factor first). The API
key is not your web login: it is a separate token, shaped `nag_mcp_` followed by 43 characters, and
**Regenerate** replaces it.

**2. Store the key in a private file.** Paste it at the silent prompt, then press Enter.

```sh
mkdir -p -m 700 ~/.config/nanokvm/keys
( umask 077; IFS= read -rs key; printf '%s' "$key" > ~/.config/nanokvm/keys/kvm-example.key )
```

The file must hold exactly the key: no newline, no spaces, no placeholder. The bridge refuses anything
else, a file that a group or other users can read, a file that isn't yours, and a symlink in place of
the file. It doesn't check the directories above the file, so keep them private, as above.

**3. Read the box's pin over SSH.** The box's TLS key pair is `/etc/kvm/server.crt` and
`/etc/kvm/server.key` (the `cert` entries in `/etc/kvm/server.yaml` can name other files). Read the
certificate over an SSH session you log in to with the box's own credentials. Don't take the pin from
whatever first answers on port 443: that is trust on first use, and anyone on the path could answer.
If SSH is off, turn it on in the web UI's settings, and set a strong root password from the web
Terminal, as the setting itself advises.

SSH only moves the trust question; it doesn't settle it. The first time you connect, `ssh` shows the box's
host-key fingerprint. Accept it only after checking it through a route you already trust: the box's own
screen, or a terminal on the box itself (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`). Boxes
flashed from the same image can share one SSH host key. If two of yours show the same fingerprint, that
key proves nothing about which box you reached. Treat the pin as unverified until each box has its own
host key.

```sh
ssh root@kvm.example.lan cat /etc/kvm/server.crt | openssl x509 -pubkey -noout | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | openssl enc -base64 -A
```

The output is 44 characters ending in `=`. As a second check, compare it with what the box presents on
the network. The two must match:

```sh
openssl s_client -connect kvm.example.lan:443 </dev/null 2>/dev/null | openssl x509 -pubkey -noout | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | openssl enc -base64 -A
```

At service start the box makes a new key pair if its certificate or key is missing, invalid or
mismatched. After that the bridge refuses the box with `SPKI pin mismatch` until you read the pin again
the same way.

**4. Write the targets file.** Its default path is `~/.config/nanokvm/targets.json`; set
`NANOKVM_CONFIG` to use another.

```json
{
  "targets": [
    {
      "name": "kvm-example",
      "url": "https://kvm.example.lan/api/mcp",
      "spki_sha256": "sha256//AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
      "key_file": "/home/you/.config/nanokvm/keys/kvm-example.key"
    }
  ]
}
```

- `name`: letters, digits, `-` and `_`. The agent picks a box by this name.
- `url`: `https`, the box's host name or address (an IPv6 address in brackets), the port if not 443,
  and the path `/api/mcp`. Nothing else: no user, query or fragment.
- `spki_sha256`: the pin from step 3, with or without the `sha256//` prefix.
- `key_file`: an absolute path.
- `allow_tools` (optional): the tools this box may get. The default is the six console tools.
  `media_session_create`, `media_session_status`, `media_session_close` and `media_session_help` are
  added only by naming them here.

Add one entry per box. The bridge reads this file and the key files on every call, so edits take effect
without a restart. To see new or changed tools, reconnect the server (in Claude Code, from `/mcp`).

## Try it

- “Take a screenshot of `kvm-example` and tell me what's on screen.”
- “On `kvm-example`, the machine is at a boot menu. Pick the second entry, then show me the screen.”
- “Click the OK button in the dialog on `kvm-example`, then take another screenshot to confirm.”
- “Which consoles are configured, and what pin does each one expect?”

The bundled [skill](skills/nanokvm-console/SKILL.md) gives the agent the working method: screenshot
first, normalized coordinates, short inputs, a screenshot after each.

## Safety rules

- Take a screenshot before any input, and confirm it shows the intended machine and screen.
- Take another screenshot after each input or short sequence. Stop when anything is unexpected.
- Never type a password, key or other credential into a console through this bridge. Everything typed
  passes through the agent's transcript and its inference provider. Hand that step to a person at the
  console.
- `type_text` presses Enter for a newline, so text ending in a newline is submitted.
- Media and audio stay off unless a box's entry names the media tools and the operator has authorized
  their use. The media tools issue WebRTC session tokens; audio and video never pass through this
  bridge.

## The tools

The schemas come from the box. These notes come from NanoKVM-Go's source.

| Tool | Notes |
| --- | --- |
| `screenshot` | A JPEG of the content area, letterbox removed. `quality` 1 to 100 (85 by default). Optional crop `x`, `y`, `w`, `h` in content pixels; a crop never changes mouse coordinates. `timeoutMs` defaults to 1000 and the box caps it at 30000. |
| `move_mouse` | `mode` is required. `absolute` takes `x` and `y` from 0.0 to 1.0 across the screenshot's content area (never pixels; the box rejects values outside that range). `relative` takes `deltaX` and `deltaY`. |
| `click_mouse` | `button`: `left`, `right`, `middle`, `back` or `forward`. `mode` defaults to `relative`, which clicks wherever the pointer is. Pass `mode: "absolute"` with `x` and `y` to click a point (left or right button only). `clicks` 1 to 5. |
| `scroll_mouse` | `deltaY`: wheel movement. |
| `press_keys` | One chord: `keys` holds `KeyboardEvent.code` names, such as `ControlLeft`, `AltLeft`, `Delete`, `Enter`, `KeyA`, with at most six non-modifier keys. Optional `holdMs`. |
| `type_text` | Up to 1024 characters. The box types printable ASCII, tab and newline as a US keyboard would, and skips any other character, reporting it in `skipped`. A host with another layout gets other characters. |

Every tool also takes `target`, the box's name. The bridge removes it before forwarding. A box accepts
each tool at most once every 20 ms.

## Refusals

| Error | Meaning and action |
| --- | --- |
| `SPKI pin mismatch for NAME` | The box presented another public key. Stop, and read the pin over SSH again (step 3). Don't copy the `received` value into the targets file unchecked. |
| `unsafe or missing key file` / `unsafe key file` | The key file is missing, a symlink, not a regular file, not yours, or readable by others. |
| `invalid key token` | The key file doesn't hold exactly one NanoKVM API key. Copy it again from the box's AI settings. |
| `NAME rejected the API key (HTTP 401)` | The key file doesn't match the box's current key, which may have been regenerated. |
| `NAME refused MCP access (HTTP 403)` | The box's MCP service is off. |
| `NAME has no MCP endpoint at /api/mcp (HTTP 404)` | The host answered, but not as a NanoKVM-Go box with MCP: wrong address, or firmware without it. |
| `redirect refused` | The URL must reach the box's MCP endpoint directly. |
| `session expired for NAME` | The box no longer knew the bridge's session, and then didn't know the new one either: it restarted again, or something else answers at that address. (After one restart the bridge opens a new session and sends the request once more on its own.) |
| `remote tools/call failed for NAME: code N` | The box answered the call with an error. The bridge never resends a call that got an answer, because the box may already have carried it out. Take a screenshot before trying again. |
| `returned no response` | The box ended the reply without answering, for example because its service stopped mid-call. Take a screenshot to see whether the input happened. |
| `returned a malformed response (…)` | The box's answer had no result and no error, both, an error without an integer code, a version other than `2.0`, a result that isn't an object, or came twice. The bridge doesn't take it as success or failure and never resends the call. |
| `the outcome of TOOL is unknown` | Ends `returned no response`, `returned a malformed response` and `returned malformed JSON` for a call: the box replied without saying what became of it. The input may have happened: take a screenshot before acting again. A connection cut mid-reply or a deadline that passes after the call was sent leaves an input just as uncertain, without this ending. |
| `was not listed for NAME` | That box failed the last tool listing, or offers the tool with another schema than the first box that does (the server's stderr says which). Reconnect the server once the box answers. |
| `remote deadline of N ms exceeded` | One HTTP request took longer than `NANOKVM_TIMEOUT_MS` (15000 by default). The box is unreachable or stuck. Don't retry in a loop. |
| `MCP response too large` | A reply was over 8 MiB. Ask for a lower `quality` or a crop. |

## Limits

- One request at a time. A tool listing asks all boxes at once, each under its own deadline.
- The deadline covers a whole HTTP request, including the TLS handshake. A screenshot `timeoutMs` above
  `NANOKVM_TIMEOUT_MS` needs a larger deadline.
- The pin replaces name and date checks on the certificate: the box's own certificate names
  `localhost` and lasts ten years.
- The box keeps an MCP session until it is deleted or the box restarts. When its client closes the
  server's input, the bridge tries to delete every session it opened, including one whose setup failed
  (even when the reply that named it broke off) or whose entry changed. It skips a session whose key file now holds another key, so a box never
  receives a key meant for another. A session it can't delete, or one left by a killed bridge, lasts
  until the box restarts.
- A client's cancellation of a call is not passed on: the call runs until the box answers or the
  deadline passes.
- The tool list is fixed when the client lists tools. The bridge doesn't relay a box's list-changed
  notifications.
- Not on Windows: the key file checks use POSIX ownership and permission bits.

## Tests

`tests/nanokvm-console/` in this repository runs the bridge itself against local mock boxes. Each mock
answers as a NanoKVM-Go box does: same certificate recipe, API key check, session rules, SSE replies and
tool schemas. No test contacts a real box. A guard-mutation test removes each refusal and each
session-cleanup rule from a copy of the bridge and shows that its test fails.

`test_go_sdk_conformance.py` is opt-in (`NANOKVM_TEST_GO_SDK=1`, Go 1.25 or later, network access for
Go modules). It builds a server on the MCP SDK release NanoKVM-Go pins, with tools whose parameters
have NanoKVM-Go's names and types, checks that it answers as the mocks do, and runs the bridge against
it.

[Privacy](https://github.com/karmaterminal/thornfield-plugins/blob/main/PRIVACY.md#nanokvm-console) · [MIT license](LICENSE)
