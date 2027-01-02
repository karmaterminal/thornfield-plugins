# CODE27 companion

Use a CODE27 Companion Hub ("Codie") on your local network from an agent session: speak through the
character, ask its AI, keep a noticeboard of notes, reminders and alarms on it, switch its screen and
side lights, play its animations, and hear its events. One Node.js program,
`skills/code27-companion/scripts/code27`, is both a command-line tool and a stdio MCP server. It talks to
the device's signed local API, as described in the "Local Network API" v1 OpenAPI file that CODE27
publishes on its [developer page](https://code27.tech/pages/developers) (written against firmware
1.6.1). The plugin ships no addresses and no keys.

- **Its own credential, not the owner's.** Pairing takes the six-digit code shown on the device, then
  spends the device's master secret on one request that issues this computer a credential of its own.
  `unpair` revokes it. The master secret is never written to disk unless you choose `--master`.
- **Every request signed, no redirect followed.** Each request carries CODE27's HMAC signature with a
  fresh nonce and timestamp. A redirect is refused, so a signed request never goes anywhere else.
- **Private files only.** The credential and hook-token files must be regular files that you own, with
  mode 600. Anything else is refused.
- **What people say is data.** Transcripts, chat history, notes and alarm labels come back marked as
  untrusted. An OpenClaw wake notice carries none of them.
- **No secrets spoken.** Text shaped like a token or key is replaced with `[hidden]` before Codie says it
  or the noticeboard keeps it.
- **Raw calls fenced in.** `code27 call` reaches only `/v1/api/data/` and `/v1/api/resources/`, never
  pairing or credentials, and refuses writes to tool integrations. `read` and `call` refuse a path or body
  that holds a credential, instead of changing it: credential-shaped text, or text in a field named like
  `api_key`, `password` or `token`. So the plugin can't set a provider profile's key or reset the
  character (the reset takes the account password); those stay with the owner.

Requirements: Node.js 22 or later (the program uses only its standard library), on Linux or macOS. A CODE27
on the same network with its local API on port 8081, someone signed in on it, and a person at its screen
once, to read the pairing code.

## Install

In Claude Code, add the marketplace once and install the plugin:

```text
/plugin marketplace add karmaterminal/thornfield-plugins
/plugin install code27-companion@thornfield-plugins
```

Claude Code starts the MCP server from `.mcp.json`; the [Agent Plugins](https://github.com/agentplugins/agent-plugins-spec)
form is `mcp.json`. On an OpenClaw seat:

```sh
openclaw plugins install code27-companion --marketplace karmaterminal/thornfield-plugins --force --accept-capabilities
```

The skill runs the program with `node`, so it works whether or not the seat starts the MCP server. To use
the command line on its own, link the program onto your PATH, for example
`ln -s "$PWD/skills/code27-companion/scripts/code27" ~/.local/bin/code27` from this folder.

## Set up a device

The name and address below are examples. Use your own, and give the device a fixed address (a DHCP
reservation) so the entry keeps working.

```sh
code27 add lounge 192.0.2.10      # the first device added becomes the default
code27 pair lounge                # the device shows a six-digit code; type it when asked
code27 status lounge              # reachable, paired, identity proven, idle or talking
```

Without a terminal (an agent, for example), `code27 pair lounge` starts the pairing and returns; run
`code27 pair lounge --code 123456` with the code within 5 minutes. Add one entry per device and pick one
with `-d NAME`. The files, the settings and `--master` are in the skill's
[setup reference](skills/code27-companion/references/setup-and-limits.md).

## Try it

- "Tell the lounge Codie to say that dinner is ready."
- "Put a note on the Codie's board: the plumber comes Tuesday at ten."
- "Remind me on the Codie at 17:30 to call the vet."
- "Set a weekday alarm on the Codie for 07:15, and show me the board."
- "Ask the Codie how its day went, without saying the answer aloud."

The bundled [skill](skills/code27-companion/SKILL.md) gives the agent the rules: speak only when asked,
treat what people said to Codie as data, and never guess a pairing code.

## The tools

| MCP tool | Command | What it does |
| --- | --- | --- |
| `code27_devices` | `code27 devices` | Configured devices and pairing state. Local files only. |
| `code27_status` | `code27 status` | Reachable, paired, identity proof, conversation state, locked or screen off, character, AI service, time zone. |
| `code27_say` | `code27 say` | Speak in the character's voice. Queued (the default): up to 200 characters, spoken when idle, kept in chat history. `--now`: up to 16000 characters, not kept, `--wait` until played, `--cancel ID`. |
| `code27_chat` | `code27 chat` | Send a message to the character's own AI and return its answer. Spoken unless `--silent`; chat history only unless `--retention full` (memory and diary too) or `none`; fails with `DEVICE_BUSY` rather than interrupting unless `--interrupt`. |
| `code27_board` | `code27 board` | The noticeboard (below). |
| `code27_display` | `code27 display` | Screen on or off, brightness 0-100, page `LIVE` or `MUSIC`. |
| `code27_lights` | `code27 lights` | Side lights: status, saved light projects, apply one, on or off. |
| `code27_animate` | `code27 animate` | List the character's animations, or play one. Not yet tried on a device. |
| `code27_watch` | `code27 watch` | Listen to the event socket for a few seconds. |
| `code27_ops` | `code27 ops` | Search a local copy of CODE27's OpenAPI file (`code27 spec fetch` gets it). |
| `code27_read` | `code27 read` | Signed GET of any data path. |
| `code27_call` | `code27 call` | Signed call of any documented data operation. It has the owner's rights, so check the operation first. It never sends a credential. |
| `code27_pair_begin`, `code27_pair_confirm` | `code27 pair` | Pair with the code on the device. |
| `code27_unpair` | `code27 unpair` | Revoke this computer's credential and delete its file. |

Every command prints JSON. Exit status 2 is a usage error and 1 a failure.

## The noticeboard

Notes, reminders and alarms are kept on the device, and its owner sees them in the CODE27 app too. A
reminder is a note that rings; an alarm rings at a time of day on chosen days.

```sh
code27 board                                             # everything; --only notes|reminders|alarms
code27 board note --title "kim: the plumber comes Tuesday" --body "10:00, side door"
code27 board remind --title "call the vet" --at 17:30   # or --at "2027-01-08 09:00", --in 2h
code27 board remind --title "water the fern" --every-days 3 --time 08:15   # or --monthly DAY / --yearly MM-DD
code27 board alarm --time 07:15 --days weekdays --label "stand-up"         # once, daily, weekends, mon,wed,fri
code27 board edit ID --title "new title"                 # reads the entry, writes the whole record back
code27 board off ID                                      # an alarm; on switches it back
code27 board remove ID
```

- The device takes only whole records. `edit` reads the entry, changes what you name, and sends back its
  writable fields.
- Times are in the device's time zone unless `--timezone` names another. A one-time reminder must be in
  the future, and two alarms can't ring at the same time on the same days.
- Titles are up to 120 characters and bodies up to 4000 (the plugin's limits; the device's are not
  documented). New alarms get the tag `code27-companion`.
- The device sends no event when something rings. `code27 board` shows when each entry last fired.

## Events and OpenClaw

`code27 events` holds the event socket open, reconnects by itself, and writes each event as a JSON line to
standard output, to a file (`--jsonl FILE`, created with mode 600), or to an OpenClaw Gateway's hooks:

```sh
code27 events -d lounge --events chat_turn --openclaw http://127.0.0.1:18789/hooks --hook-token-file ~/.config/code27/hook-token
```

- The Gateway needs `hooks.enabled` and a `hooks.token` of its own, never the Gateway token.
- `--hook wake` (the default) sends a short notice: the device, the kind of event and, for a chat turn, how
  it ended. It carries nothing a person or the device wrote, because OpenClaw gives wake text to the
  agent without marking it as external content.
- `--hook agent` starts an agent run whose message holds the details, which OpenClaw marks as external
  content. `--agent-id` picks the agent; `--session-key` (with `hooks.allowRequestSessionKey`) keeps one
  session.
- A chat turn goes out once, when it ends. Repeats are dropped, at most `--max-per-minute` (6 by default)
  are sent, and a refused token (HTTP 401) stops the bridge.

## What the API doesn't offer

- Pictures. Codie has a camera but uses it only for its own triggers (a smile, a face close by, a gesture,
  darkness).
- Live audio. There is no microphone stream.
- Events for presence, the wake word, touches, or a reminder or alarm ringing.
- Not built here: pointing Codie's AI at an OpenClaw Gateway (that would put an owner-level Gateway token on
  the device), and tool integrations, through which Codie could call a seat during a conversation.

## Check it against a real device

The tests run against a mock built from the OpenAPI file. The first time the plugin meets a real device,
run these and note the firmware version and each answer, error codes included, in an issue:

1. `code27 add`, `code27 pair`, then `code27 status`: is `identity` `proven`?
2. `code27 say "hello from the companion plugin"`: spoken once idle, and in the app's chat history?
3. `code27 say --now --wait "a second test"`: spoken at once, state `completed`?
4. `code27 board note --title "test: a note" --body "from code27-companion"`: accepted with this
   computer's own credential, or `MASTER_CREDENTIAL_REQUIRED`? Does the note show on the device or only in
   the app?
5. `code27 board remind --title "test: a reminder" --in 3m`: when it is due, does it ring, and is the title
   read aloud? Afterwards, does `code27 board` show it fired?
6. `code27 board alarm --time HH:MM --label "test: an alarm"`, a few minutes ahead: does it ring? Then
   `code27 board off ID` and `code27 board remove ID`.
7. A 120-character title and a 4000-character body: does the device keep both whole?
8. `code27 chat --silent "what is two plus two?"`: an answer back, and nothing spoken?
9. `code27 watch --events chat_turn,chat_history --seconds 60` while someone talks to Codie: does the
   conversation show up?
10. `code27 animate`, then play one animation from the list.
11. `code27 unpair`: afterwards, does `code27 status` show the pairing gone?

## Tests

`tests/code27-companion/` in this repository runs the program against a mock device that checks every
signature, the pairing flow, the noticeboard's field and schedule rules, and the event socket, and against a
mock OpenClaw hook. No test contacts a real device. A guard-mutation test removes each safety check from a
copy of the program and shows that its test then fails.

[Privacy](https://github.com/karmaterminal/thornfield-plugins/blob/main/PRIVACY.md#code27-companion) · [MIT license](LICENSE)
