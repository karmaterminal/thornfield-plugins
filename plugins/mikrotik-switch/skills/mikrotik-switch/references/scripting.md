# RouterOS scripts, policies and schedules

Start with the helper's `scripts` and `scheduler` topics. Match the installed version, owner, exact script name, declared policy and `dont-require-permissions`. Source, event bodies and environment values can contain a Discord webhook credential. Inspect these privately on the device when necessary. A request to review or prepare a schedule can be answered using these reads.

## Call the existing Discord function

The local deployment contract is a stored script named `discord-send` that defines a global function named `discordSend` accepting one text argument. Confirm the contract with its owner. The stored script survives a reboot. A global function is runtime state scoped to an execution environment. Load it, declare it and invoke it in the **same calling context**, including after boot.

For an in-memory one-shot ten seconds from now, enter this in a RouterOS terminal. The job ends after one attempt, works across midnight and leaves no scheduler row. Reboot discards a pending in-memory job.

```routeros
:execute {
    :delay 10s
    :do {
        /system/script/run discord-send
        :global discordSend
        $discordSend "Switch notification test"
    } on-error={ :log warning "switch-notify: delivery unconfirmed" }
}
```

Use brace blocks for `source={...}`, `on-event={...}` and Netwatch handlers. A RouterOS double-quoted outer string expands variables when **creating** the entry. Inside that string, `\$discordSend` preserves the dollar for execution time and `\"` preserves a literal quote. In a brace block, write `$discordSend "message"` directly. For OpenSSH exec, keep one RouterOS command on one line and quote it against local shell expansion. Use a terminal or reviewed `.rsc` for multiline code. Pass notification text as data to the function. JSON-encode it inside the sender if building a webhook payload. Keep untrusted text out of executable script strings.

## Select the schedule

| Intent | RouterOS configuration | How to verify |
| --- | --- | --- |
| One dated execution | The [self-removing one-shot](../assets/discord-oneshot.rsc) uses the switch clock plus ten seconds and `interval=0s`. It refuses a duplicate name and a target that crosses midnight. For a dated job that must cross midnight, enter the correct next-day local date and time. | Inventory the row promptly and check `next-run`. After the due time verify its absence **and** the notification outcome separately. |
| Once per boot | `/system/scheduler/add name=boot-marker start-time=startup interval=0s policy=read on-event={ :log info "switch-notify: boot" }` | Compare the switch's uptime and log after a planned boot. Network, DNS and time sync may still be starting. Bound any readiness wait. |
| Recurring | `/system/scheduler/add name=clock-marker start-time=00:00:00 interval=5m policy=read on-event={ :log info "switch-notify: tick" }` | Check next run, run count across two intervals and the matching log. Disable or remove the exact entry when finished. |

`start-time=startup` combined with a nonzero interval first runs one interval after boot. Use separate entries if boot and recurring work have different timing. Check `/system/device-mode/print` if scheduling is unavailable. For civil-time schedules verify the device time zone, date and sync, especially around clock changes. A missed one-shot has no durable delivery guarantee.

The one-shot catches loader, function and delivery errors that propagate. Cleanup then removes the named row. A power loss, denied scheduler edit, parse error, or a sender that swallows an HTTP error has a different outcome. If a row is left behind, check its identity, run count and next run, then remove that specific row. An ambiguous HTTP timeout may mean Discord accepted the message. Reconcile delivery before rearming. An HTTP sender should check the outcome, handle rate limits without an unbounded retry loop, and log only a fixed diagnostic.

## Effective permissions

| Invocation | Execution policy and implication |
| --- | --- |
| Interactive `/system/script/run NAME` | Normally inherits the caller's permissions. The callee's declared policy must fit the caller's policy when permission checks are enabled. |
| Scheduler event body invoking `/system/script/run NAME` | Runs under the scheduler entry's policy. Use this explicit form for portable recipes. Confirm the owner is allowed to create/edit the entry with that policy. |
| Bare `on-event=NAME` | The current manual documents scheduler-policy inheritance. Older releases/documentation have differed. Use the explicit form above and test on the deployed build. |
| `/system/script/run NAME use-script-permissions` | Requests the script's own policy. With the normal permission check, a caller cannot use this to acquire missing rights. |
| Netwatch | Runs as `*sys` with a ceiling of `read,write,test,reboot`. An interactive or scheduler global is unavailable there. Check the called script's whole policy set. |
| `dont-require-permissions=yes` | Relaxes the caller-versus-script check and can allow an otherwise restricted caller to trigger privileged actions. Keep it off for these examples. If the sender requires extra rights, use a restricted adapter or deliver alerts from the monitoring stack. |

The one-shot example assumes the loader and transport work with `read,write,test`; scheduler cleanup needs write access. Compare that set with the actual loader. The sample from the switch also granted `policy`. That permission can manage access policy and deserves a specific reason. Read-only SSH inspection and script management have different account requirements.

## Exercise failure without contacting Discord

In a disposable RouterOS instance, create a harmless loader under the expected name **only when that name is unused**. Its body can be `:global discordSend do={ :log info "fixture delivered" }`. Set its script policy to `read,test` and leave permission checking enabled. Import the one-shot, confirm one fixture event and an absent row. Repeat with the stub throwing `:error "fixture failure"` and verify one fixed warning and an absent row. With a denied callee policy, expect the warning and cleanup. Finally test with the actual scheduler owner. RouterOS 7.16+ also offers `/import file-name=example.rsc verbose=yes dry-run` for syntax checks on a secret-free file. The dry run cannot prove execution policy, transport delivery or cleanup.

[MikroTik scripting](https://manual.mikrotik.com/docs/developer-guides/scripting/) · [Scheduler](https://manual.mikrotik.com/docs/system-information-and-utilities/scheduler/) · [Netwatch execution context](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/netwatch/)
