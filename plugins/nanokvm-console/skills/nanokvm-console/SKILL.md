---
name: nanokvm-console
description: Operate a machine's console through a NanoKVM with the nanokvm-console MCP tools (screenshot, move_mouse, click_mouse, scroll_mouse, press_keys, type_text). Use when a machine is unreachable over the network or SSH and needs hands at its screen and keyboard, at a boot menu, BIOS or firmware screen, installer, login prompt or frozen desktop, or when asked to look at or type on a NanoKVM console. Works screenshot first, with normalized coordinates and short inputs, and never types credentials or starts media without authorization.
license: MIT
---

# Operate a NanoKVM console

The `nanokvm-console` MCP server forwards a few tools to the NanoKVM boxes in its targets file. In Claude
Code their names begin `mcp__plugin_nanokvm-console_nanokvm-console__`. Every tool except
`nanokvm_targets` takes `target`, the box's configured name.

## Before any input

1. Call `nanokvm_targets` to see the configured boxes (name, host and SPKI pin). Operate only the
   machine you were asked to operate. If the request doesn't say which box, ask; don't guess from a
   name. A machine someone else is responsible for needs that person's go-ahead first.
2. Take a full `screenshot`. Check that it shows the intended machine and the expected screen before
   sending anything. A black or "no signal" image means there is nothing to act on yet.

## Input

- Pointer coordinates are normalized: `x` and `y` run from 0.0 to 1.0 across the screenshot's content
  area. Divide a pixel position by the image's width and height. The box rejects values outside that
  range. A cropped screenshot (`x`, `y`, `w`, `h`) does not change this coordinate system.
- `move_mouse` needs `mode`: `absolute` with `x` and `y`, or `relative` with `deltaX` and `deltaY`.
- `click_mouse` clicks where the pointer is unless you pass `mode: "absolute"` with `x` and `y` (left or
  right button only in that mode).
- `press_keys` sends one chord of `KeyboardEvent.code` names: `["ControlLeft", "AltLeft", "Delete"]`,
  `["Enter"]`, `["KeyA"]`. Use it for Enter, Escape, arrows, function keys and shortcuts.
- `type_text` types at most 1024 characters as a US keyboard would: printable ASCII, tab and newline. A
  newline presses Enter, so text that ends in one is submitted. Other characters are skipped and
  reported in `skipped`; check the screen for them.
- Keep each input short, then take another `screenshot` and check the result before the next step.
  Stop and report when the screen shows anything unexpected.

## Never

- **Never type a password, key, token or other credential into a console.** What you type passes
  through this transcript and the inference provider. Get the machine to the prompt, then hand the step
  to a person at the console.
- Don't use the media tools (`media_session_*`) without the operator's authorization, even when a box
  allows them. They issue WebRTC session tokens for the host's audio, microphone or video.
- Don't resend an input after an error without a screenshot: the box may already have carried it out.

## Errors

| Error | What to do |
| --- | --- |
| `SPKI pin mismatch` | Stop. The box presented another key. The operator must read the pin again over SSH, as the plugin README says. Never copy the `received` value into the configuration yourself. |
| `unsafe or missing key file`, `unsafe key file`, `invalid key token` | The operator's key file for that box needs fixing. Never ask for, read or print the key. |
| `rejected the API key (HTTP 401)` | The key file doesn't match the box's current key. The operator copies it again from the box's AI settings. |
| `refused MCP access (HTTP 403)` | The box's MCP service is off. |
| `has no MCP endpoint` | The address doesn't reach a NanoKVM's MCP service. Report it to the operator. |
| `session expired` | The box lost the session twice running (it restarted, or something else answers there). Take a screenshot once it answers. |
| `remote tools/call failed`, `returned no response`, `returned a malformed response`, `the outcome of … is unknown` | The call may or may not have happened. Take a screenshot before deciding on the next step. |
| `was not listed for <box>` | That box failed the last tool listing or offers another schema. Once it answers, reconnect the server (in Claude Code, from `/mcp`). Don't reshape arguments by hand. |
| `remote deadline of … ms exceeded` | The box is unreachable or stuck. Report it rather than retrying in a loop. |
| `MCP response too large` | Ask for a lower screenshot `quality` or a crop. |

Setup, the targets file and the pin procedure are in the plugin's README.
