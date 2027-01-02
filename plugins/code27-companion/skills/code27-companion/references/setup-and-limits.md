# Setting up code27-companion, the events bridge, and what the device can't do

> Source: native here (thornfield-plugins, 2027-01-01) · CODE27's "Local Network API" v1 OpenAPI file, firmware 1.6.1.

Read from `SKILL.md` when a device isn't configured or paired yet, when someone wants Codie's events in a
file or an OpenClaw session, or before promising something the API may not offer.

Contents: Add a device · Pair · Files and settings · Events · What the API doesn't offer · Not known until a
live device answers.

## Add a device

```sh
code27 add lounge 192.0.2.10        # NAME HOST [--port N]; port 8081 by default. The first becomes the default
code27 default lounge               # change the default
code27 devices                      # names, addresses, pairing state
```

Names are 1-32 lowercase letters, digits, `-` or `_`. The host is an IP address or a hostname, without
`http://` or a port. Give the device a fixed address (a DHCP reservation) so the entry keeps working.

## Pair

Someone must be signed in on the device, and a person must read its screen.

| Step | CLI | MCP |
| --- | --- | --- |
| Show a code (valid 5 minutes) | `code27 pair lounge` | `code27_pair_begin` |
| Enter the code a person reads out | `code27 pair lounge --code 123456` | `code27_pair_confirm` |
| Give up | `code27 pair lounge --cancel` | |
| Check it works | `code27 status lounge` | `code27_status` |
| Revoke this computer's credential | `code27 unpair lounge` | `code27_unpair` |

In a terminal, `code27 pair lounge` asks for the code itself. Pairing signs one request with the device's
master secret to issue this computer its own credential (label `code27-companion HOSTNAME`), stores that
credential, and drops the master secret. `code27 unpair` revokes the credential on the device.

`--master` keeps the master secret instead (`--scope session|permanent`). Use it only when a call answers
`MASTER_CREDENTIAL_REQUIRED` and the person agrees: the master secret has the owner's full rights and the
API can't revoke it. `status` also checks that whoever answers at the address holds this computer's
credential (a device proof), so a different box on the same address is caught.

## Files and settings

| What | Where | Override |
| --- | --- | --- |
| Devices | `~/.config/code27/devices.json` | `CODE27_CONFIG`, or `CODE27_HOME` for the folder |
| Credentials, one private file per device | `~/.config/code27/credentials/` | `CODE27_CREDENTIALS_DIR` or `credentials_dir` |
| CODE27's OpenAPI file, for `code27 ops` | `~/.config/code27/openapi.json` | `CODE27_OPENAPI` or `openapi` |
| Request timeout | 10 s | `CODE27_TIMEOUT_MS` (500-120000) |

Credential files must be regular files, owned by the caller and readable by nobody else; anything else is
refused. `code27 spec fetch` downloads the OpenAPI file from code27.tech's developer page; only `ops` needs
it.

## Events

`code27 watch --events KINDS` listens for a few seconds and returns what it heard. `code27 events` runs
until stopped and reconnects by itself:

```sh
code27 events -d lounge --events chat_turn --jsonl ~/code27-events.jsonl
code27 events -d lounge --events chat_turn --openclaw http://127.0.0.1:18789/hooks --hook-token-file ~/.config/code27/hook-token
```

Kinds: `chat_turn`, `chat_history`, `character_model`, `bluetooth_state`, `music_page`, `music_playback`,
`music_source`, `music_storage`, `music_audio_route`, `music_track_ended`.

For OpenClaw, the Gateway needs `hooks.enabled` and a `hooks.token` of its own (never the Gateway token),
and the token file must be private. `--hook wake` (the default) sends a short notice that names the device,
the kind and, for a chat turn, how it ended. It carries nothing a person or the device wrote, because
OpenClaw hands wake text to the agent without marking it as external content. `--hook agent` starts an
agent run whose message holds the details, marked as external content (`--agent-id`, and
`--session-key` with `hooks.allowRequestSessionKey` for one persistent session). Either way: a chat turn is
sent once, when it ends; repeats are dropped; at most `--max-per-minute` (default 6) go out; a refused token
(HTTP 401) stops the bridge.

## What the API doesn't offer

- **Pictures.** Codie has a camera, but uses it only for its own triggers (smile, face close by, gesture,
  darkness). No endpoint returns an image.
- **Live audio.** No microphone stream. The API lets a chat turn take one utterance of up to 30 s from the
  device's microphone and returns its transcript; the plugin sends text turns only.
- **Events for presence, the wake word, touches, or a reminder or alarm ringing.** The event kinds above
  are all there is; `code27 board` shows `last_fired`.
- **OpenClaw as Codie's brain.** The API can point Codie's AI at an OpenAI-compatible endpoint. The plugin
  doesn't set that up: it would put an owner-level Gateway token on the device. That is the owner's call.
  `code27 call` can't do it either: it refuses a provider profile's `api_key`, like any credential in a
  raw body, and for the same reason refuses a character reset, which takes the account password.
- **Tool integrations** (Codie calling a seat during a conversation). Not built yet; raw writes there are
  refused, because they belong to the program that runs the tools.

## Not known until a live device answers

The plugin was tested against a mock built from the OpenAPI file. Until someone checks a real device:
whether a client credential may write notes, reminders and alarms (the file lists
`MASTER_CREDENTIAL_REQUIRED` for nearly every call); whether a note shows on Codie's screen; whether a
reminder is read aloud or only rings; and the longest title and body the device keeps. The plugin's README
has the checklist.
