# Changelog

## 0.1.0 (2027-01-01)

First release, written against CODE27's "Local Network API" v1 OpenAPI file (firmware 1.6.1) and tested
against a mock device. Not yet tried on a real device: the README's "Check it against a real device" list
is the first run.

- One Node.js program, `skills/code27-companion/scripts/code27`, as a command-line tool and a stdio MCP
  server with 15 tools. It sits in the skill's folder so the skill can reach it where a client links the
  skill folder elsewhere (OpenClaw's `plugin-skills`).
- Pairing with the code on the device's screen. The device's master secret issues this computer its own
  revocable credential and is then dropped, unless `--master` keeps it.
- Speech (queued or at once), chat turns with the character's own AI, screen, brightness, page, side
  lights and animations.
- A noticeboard of notes, reminders and alarms, with whole-record edits.
- An events bridge to standard output, a JSON-lines file or an OpenClaw Gateway's hooks. Wake notices
  carry no device text; agent hooks carry it, marked by OpenClaw as external content.
- Raw signed reads and calls under `/v1/api/data/` and `/v1/api/resources/`, and a search of the OpenAPI
  file. A raw path or body that holds a credential is refused, not changed.
