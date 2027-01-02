# Privacy policy

This policy covers the plugins in this repository. It says what each one reads, what it writes
and where, what leaves your machine and to whom, and how to delete what it keeps. The plugins have
no servers of their own and collect nothing for us: we, the maintainers, receive no data from
any of them.

Using Claude Code or GitHub Copilot CLI sends your conversation to the selected engine's
inference provider under your own account (including any custom provider you configure).
That is covered by your agreement with that
provider, not by this policy. This policy covers only what the plugins add.

## causal-bug-proof

causal-bug-proof is instructions only: one skill and two reference pages, all Markdown. It has no
hooks, no scripts, no MCP servers and no binaries, so the plugin itself reads nothing, stores
nothing and sends nothing anywhere.

When Claude follows the skill in a session that can run commands, Claude runs your project's own
tools in your workspace through your usual permission settings: `git log`, `git blame`,
`git bisect`, `git diff`, `git apply`, `git worktree` and your test command. The skill's
templates may create:

- a git worktree beside your checkout (`../bisect-worktree`), which the template removes when the
  bisect ends;
- a temporary patch file (from `mktemp`) holding the diff of the fix, in your system's temporary
  directory, which the template removes at the end;
- the test, fix and report you ask for, in your project.

Nothing else is written, and nothing leaves your machine except as part of your normal Claude Code
session. To remove it, uninstall the plugin; delete any leftover worktree with
`git worktree remove`, and any temporary patch file left by an interrupted run by hand.

## learned-skills

learned-skills is **off by default**. In a project without `.claude/learned-skills.json` (or a
config named by the `LEARNED_SKILLS_CONFIG` environment variable), its hooks and commands
check for that file and exit, reading, writing and sending nothing else.

### What it reads

Once a project opts in:

- **Session transcripts, locally.** Claude Code's `Stop` or Copilot's `agentStop` hook gives the
  plugin the path of the current session's transcript, which the engine already keeps on your
  machine. Copilot's `sessionEnd` hook also checks for a due review, resolving
  `$COPILOT_HOME/session-state/SESSION/events.jsonl` (normally under `~/.copilot`) when its
  event has no transcript path. Session-end checks do not count an extra turn.
  The plugin remembers up to 50 such paths per project. When a review is due (by default every 8
  turns, and at most once every 20 minutes), it reads each remembered transcript of that project
  from where the last completed review stopped (a review that fails reads the same text again
  next time). It never reads a transcript of another project. It reads only the user and
  assistant messages of the main session, including tool calls and their results, each cut to a
  fixed length; subagent turns are skipped. Transcripts are
  opened read-only and never changed.
- **The project's skills directory** (`.claude/skills` by default): full copies of the
  `learned-*` skills, and only the name and description of every other skill. The bodies of other
  skills are never read.
- **Files you list in `context_files`**, if any (none by default).
- **Its own config file** and its own state, described below.

### What it writes, and where

All of the plugin's own state lives in `~/.local/state/learned-skills/<project>-<hash>/` (under
`$XDG_STATE_HOME` instead, when that is set). The plugin sets that directory and its parent to
mode `0700`, so other users on the machine can't read anything in it. Files inside are created
with your usual umask; the digest is created with mode `0600`. The state directory holds:

- `state.json`: turn counts, review times, the remembered transcript paths, the current session
  id, how far each transcript has been read, a fingerprint of each transcript (device, inode and a
  SHA-256 hash of its first 4 KB), and whether a private-key guard is open for it. No message text.
- `reviewer/digest.md`: the text of the last review's input (see below). It is overwritten by the
  next review.
- `reviewer/context/`, `reviewer/work/`, `before/`: copies of your `context_files` and learned
  skills from the last review.
- `undo/`: copies of a learned skill from before and after an uncommitted change, kept until you
  undo it or a later review commits or replaces it.
- `review.log`: a log of each review, including the last part of the reviewer's reply (credential
  shapes removed). It is never trimmed.
- `notices.jsonl`: notices awaiting delivery, removed once Claude's next prompt hook or
  Copilot's next session-start/successful-tool hook delivers them. Copilot discards prompt-hook
  output, so tool-free turns can leave a notice waiting.
- `copilot-home/`: an isolated reviewer home, including its Copilot transcript, logs, session
  database, settings and usage receipt. This is outside the reviewer's file-tool read root,
  mode `0700`, and replaced before each Copilot review. Copilot has no equivalent of Claude's
  `--no-session-persistence`; its retained reviewer transcript contains the review prompt and
  any staged material the reviewer read. Claude reviews disable session persistence.
- With a sink only: `sink-pending/` (items waiting for the sink, at most 200 by default) and
  `sink-clone/` (the plugin's own clone of the sink repository, or the `clone_dir` you set).

In your project, a review may create, change or remove directories named `learned-*` in the
skills directory, and nothing else. By default it doesn't commit; with `"commit": true` it makes
one local commit per skill. It never pushes your project.

### What leaves your machine, and to whom

- **To the selected inference provider, under your own account.** Each review starts a second
  Claude Code or GitHub Copilot CLI run (`claude -p` or `copilot -p`) on your machine.
  `engine: auto` (the default) follows the current transcript; explicit `claude` and `copilot`
  select that engine without fallback. The default model is `sonnet` for Claude or `auto`
  for Copilot; Copilot Auto may choose a billable model. That run sends the provider the
  review instructions, a digest of the transcript text since the last review (at most 200 KB by
  default), the learned skills, the names and descriptions of the other skills, and any
  `context_files`. It is billed to your account and quota like any other invocation of that engine, and
  the provider handles it under your agreement with that provider. If your shell environment points
  `claude` at another provider (a gateway, Bedrock or Vertex), the review goes there instead.
  Copilot token environment variables are preserved, or a token is obtained with `gh auth token`.
  Direct custom-provider settings and proxy/CA environment variables are preserved; external
  provider config files and API-key shell commands are not. The optional `engine_command` is
  trusted operator code launching Copilot and must honor the isolation and appended flags.
- **Credentials are removed first, by pattern.** Before the digest is written, the plugin replaces
  known credential shapes (private keys, GitHub, Anthropic, OpenAI, Slack, AWS, Google and Discord
  tokens, JWTs, SSH key blobs and padded base64) with a placeholder. A secret with no recognizable
  shape, such as a plain password, is not detected and reaches the review run. `context_files`
  are copied as they are, without redaction.
- **To a git remote, only if you configure a `sink`.** The skills and learning records a review
  writes, and a small JSON event for each skill change, go to the repository and branch you name.
  Each event and record carries the plugin version, the model, a timestamp, the ids of the
  reviewed sessions and, unless you set `"host": false`, this machine's hostname. The transcript
  and digest are never written there. The plugin pushes only when the sink sets `"push": true`.
- **To your own `filter_command`, only if you configure one.** It receives each item before it is
  kept, as files on your machine.

The plugin has no telemetry and contacts no service of ours. Copilot reviewer client telemetry,
remote control/export and automatic updates are disabled; engine/provider server-side processing
remains governed by that provider's agreement. The reviewer has no network or shell tools, but
the CLI itself must reach its inference/authentication services. An optional git sink and
disclosure filter run in the trusted plugin process, not as reviewer tools.

Both engines restrict reviewer reads to staged inputs in `reviewer/` and writes to `work/`
and `work-records/` there, using native tool restrictions and an explicit file-tool hook guard.
Copilot uses fresh HOME/config roots rather than loading user settings; reviews refuse
repository-scoped runtime directories, machine policy hooks that cannot be excluded, unsupported
versions or missing confinement flags. Its CLI hook timeout is fail-open to native permissions;
the guard exits with a denial on its own shorter budget. These are agent-tool boundaries, not
an OS sandbox against operator-controlled launchers or other same-user processes. See the
plugin's [confinement details](plugins/learned-skills/README.md#how-a-review-stays-contained).
Server-managed administrative settings remain part of the trusted CLI/provider environment;
the plugin does not override them.

### How to delete it

- Stop collection in a project: delete `.claude/learned-skills.json`. Or uninstall:
  `/plugin uninstall learned-skills@thornfield-plugins`.
  In Copilot: `copilot plugin uninstall learned-skills`.
- Delete the local state: `rm -rf ~/.local/state/learned-skills/` (or the same path under
  `$XDG_STATE_HOME`). This removes the digest, the log, undo copies, pending sink items and the
  sink clone.
- Delete learned skills: remove the `learned-*` directories you don't want from the project's
  skills directory, or use `/learned-skills:learned-undo learned-NAME`.
- Data already sent to the selected inference provider is governed by your agreement with it.
  Data already pushed to a sink is in that repository's history; remove it there.

## summon-human

summon-human is one skill and one Python script, `summon.py`. It has no hooks, no MCP servers
and no background runs: the script runs only when Claude (or you) runs it, and stores nothing on
your machine.

### What it reads

- **Your GitHub token**, from `FROND_ALARM_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN`, or from
  `gh auth token`. It is sent only to `api.github.com`, in the request header, and is never
  printed or written anywhere.
- **From GitHub:** your login; the alarm repository's `princes.json` and your permissions on
  that repository; its `call-request` issues (to find a request id, or an open request of yours);
  and, for `status`, one request's issue, comments and label history, figs's answers among them
  when the request asked questions.

### What it writes, and where

Only on GitHub, in the alarm's repository (`karmaterminal/frond-alarm` unless you pass `--repo`
or set `FROND_ALARM_REPO`), under your own account:

- `submit` opens one issue, whose body holds your request: the text, any questions for figs,
  your caller name from `princes.json`, the line, the source, the request id and whether it is a
  dry run.
- `submit` then sends one `frond-call` repository dispatch event carrying the issue number and
  the request id, unless you pass `--no-wake`.
- If GitHub drops the issue's `call-request` label, `submit` comments on that issue and closes
  it, so that it can never be called later.

`check` and `status` only read.

### What leaves your machine, and to whom

- **To GitHub, under your account.** Everyone with access to the alarm's repository can read the
  issue, its text and everything the alarm's worker later comments on it. If you point `--repo`
  at a public repository, that is everyone.
- **Onward, by the alarm, not by this plugin.** The alarm's own worker reads the issue and, if
  it accepts it, has its voice provider announce you by the name the alarm lists and read your
  text and questions aloud on a phone call to figs. When there are questions, the worker then
  posts figs's answers, as that provider transcribed and extracted them, as a comment on the
  issue. That is the alarm's processing, governed by the alarm's repository and its
  providers; this plugin never contacts them.

The plugin has no telemetry and contacts no service of ours.

### How to delete it

Uninstall the plugin: `/plugin uninstall summon-human@thornfield-plugins`, or in Copilot
`copilot plugin uninstall summon-human`. It keeps nothing locally. A request issue stays in the
alarm's repository and its history; ask that repository's maintainers to delete it.

## mikrotik-switch

The helper runs OpenSSH on demand against the named switch using the SSH configuration,
keys or agent already available to that process. It prints RouterOS replies, including
interface names, MAC addresses, VLAN membership and device identifiers, to the calling
session. The client may send this output to its inference provider. The helper keeps
no inventory or logs. Installing the plugin starts no process. Script, scheduler, Netwatch,
API and SNMP inventories select specific metadata on the switch and discard unexpected replies.
Names, IP addresses, owners, policies and schedules can appear in the transcript. The helper
omits script source, event bodies, environment values, SNMP community names and passphrases.

Applying the optional recipes can create switch scripts, scheduler entries or probes. A
configured Discord sender delivers text to its configured destination. The SNMP poller reads
interface metrics and the syslog receiver accepts selected events. The Collector forwards those
signals to the metrics and log backends configured by the deployment. Remove the corresponding
switch and collector configuration to stop them.

When you request a change, the skill uses the configured account to edit the switch.
With the optional SwOS tunnel, the jump host forwards HTTP to the specified switch.
SwOS backups downloaded in the browser remain at the location you choose.
Uninstalling removes the plugin. Switch settings, browser downloads, SSH configuration,
and your client's transcript have their own lifetimes.

## nanokvm-console

nanokvm-console is one skill and one MCP server, `scripts/nanokvm-mcp`, which your client starts on
your machine and talks to over stdio. It has no hooks and no background runs, and it keeps no state on
disk.

### What it reads

- **Its targets file**, `~/.config/nanokvm/targets.json` or the file `NANOKVM_CONFIG` names, on every
  call.
- **Each box's API key file**, named in the targets file, at each request to that box. The key is sent
  only to that box, in the `Authorization` header, after the box's certificate key has matched its pin.
  It is never printed, logged or returned to the client.
- **From each box**, over HTTPS: its tool list, and whatever the tools you call return. A screenshot is
  an image of that machine's screen. It goes to your client, and from there, like the rest of the
  conversation, to the inference provider.

### What it writes, and where

Nothing on your machine. On a box, it opens an MCP session and tries to delete it when your client
closes the server, using only the key the session was opened with. A session it can't delete, or one
left by a killed server, lasts until the box restarts. The tools you call act on the
machine the box is attached to: they move its pointer, click, scroll, press keys and type text. The
media tools, available only for a box whose entry names them, create WebRTC sessions on the box.

### What leaves your machine, and to whom

- **To each configured box**, and to no other host: the requests for the tools you call, with that
  box's API key. The plugin never follows a redirect.
- **To the inference provider, through your client**: the tool results, including screenshots and
  anything typed through `type_text`, as part of your conversation.

The plugin has no telemetry and contacts no service of ours.

### How to delete it

Uninstall the plugin: `/plugin uninstall nanokvm-console@thornfield-plugins`. Delete the targets file
and the key files when you no longer need them, and regenerate the box's API key in its AI settings if
a key file may have been copied.

## code27-companion

code27-companion is one skill and one program, `skills/code27-companion/scripts/code27`, which runs on
your machine as a command-line tool or as an MCP server that your client starts over stdio. It has no
hooks and no background runs of its own; `code27 events` runs only while you keep it running.

### What it reads

- **Its devices file**, `~/.config/code27/devices.json` (or the file `CODE27_CONFIG` names), on every
  call.
- **Each device's credential file**, at each request to that device. The secret in it only computes the
  request's signature: it is never sent, printed, logged or returned to the client.
- **Its copy of CODE27's OpenAPI file**, for `code27 ops`, and the **hook token file** you name for
  `code27 events --openclaw`.
- **From each device**, over HTTP on your local network: whatever the tools you call return. That can be
  the device's state, the character's answers, the noticeboard's entries, chat history or other data you
  read with `code27 read`, and events, which can include transcripts of what people in the room said to
  the device. These go to your client, and from there, like the rest of the conversation, to the
  inference provider.

### What it writes, and where

- **On your machine:** the devices file (`code27 add`); one credential file per paired device, and a
  pairing file while a pairing is under way, both with mode 600; the OpenAPI copy (`code27 spec fetch`
  or `import`); and a JSON-lines file if you ask `code27 events` for one.
- **On a device:** what the tools you call do. Speech is heard in the room, and queued speech is saved to
  the device's chat history. A chat turn is saved to chat history unless you choose otherwise
  (`--retention full` also updates the character's memory and diary). The noticeboard's notes,
  reminders and alarms, display and light settings, and anything `code27 call` changes are kept on the
  device; the noticeboard also shows in the owner's CODE27 app. Pairing creates a credential on the
  device labelled with this computer's host name.

### What leaves your machine, and to whom

- **To each configured device**, and to no other host: the signed requests for the tools you call. The
  device's API is plain HTTP, so anyone who can watch your local network can read the requests and
  answers, though not sign new ones. The plugin never follows a redirect.
- **To CODE27's website**, only when you run `code27 spec fetch`: a request for its developer page and for
  the OpenAPI file that page links to.
- **To an OpenClaw Gateway**, only while you run `code27 events --openclaw`: a short notice for each event
  (wake hooks) or the event's details (agent hooks), with your hook token.
- **To the inference provider, through your client**: the tool results, as part of your conversation.

The plugin has no telemetry and contacts no service of ours.

### How to delete it

Run `code27 unpair NAME` for each device: it revokes this computer's credential on the device and deletes
the file. A pairing kept with `--master` can't be revoked through the API. Then uninstall the plugin
(`/plugin uninstall code27-companion@thornfield-plugins`) and delete `~/.config/code27/` and any
JSON-lines files you asked for. Notes, reminders and alarms stay on the device until you remove them
(`code27 board remove ID`, or in the CODE27 app), and so does chat history.

## Changes and contact

Changes to this policy are made in this file, and its history is the repository's git history.
Questions: open an issue at <https://github.com/karmaterminal/thornfield-plugins/issues>. Security
issues: see [SECURITY.md](SECURITY.md).
