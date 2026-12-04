# Observe a peer from the switch

Use RouterOS v7.4+ advanced Netwatch probes. Decide what failure means before choosing the probe. ICMP observes IP reachability from the switch. A TCP connection to a known Gateway listener observes an accepting port. An HTTP(S) probe of a documented health endpoint tests the response it promises. A TCP handshake alone cannot confirm that the Gateway is processing work. Use an agreed hostname/address, source management IP or VRF, and expected response for the actual service.

## One quiet down/recovered pair

1. Inspect the `netwatch` topic. Match the target and route. Adapt [peer-watch.rsc](../assets/peer-watch.rsc) to that target, giving the watch and both event messages a consistent label. It creates a **disabled** entry. On an existing row compare it or amend it by exact name; the template refuses a duplicate.
2. Each test sends four ICMP packets. A 90% loss threshold requires all four to miss; three lost out of four is 75%. The latency thresholds are deliberately above this LAN example's two-second timeout. RouterOS applies default thresholds even when omitted. This debounce is **four packets in one test window**. If the requirement is three consecutive failed 30-second windows, express that separately as an alert duration or stateful rule in the monitoring system.
3. Enable the reviewed row by exact name. Boot gets a one-minute grace period; enabling a row uses its start delay. Initial healthy state is quiet. Initial unreachable state is actionable. Repeated failed tests stay quiet, and a subsequent recovery gets one event. `test-script` runs after every test and should be empty for this recipe.
4. Test against a controlled endpoint. Record healthy → unreachable → still unreachable → recovered, the switch time, and a fresh reading from the helper. Expect one down and one recovery message with the `switch-watch:` prefix. For a service-specific probe bring down only the test listener while ICMP remains healthy. Disable the exact named watch after the exercise if it was temporary.

The down handler captures the completed test's reply counts once. For a routed known peer, an optional one-time interactive `/tool/traceroute address=192.0.2.31 count=1 max-hops=6 timeout=500ms use-dns=no` bounds the follow-up. A same-VLAN host has no intervening IP hops; bridge membership, port link state and neighbor reachability are more informative. Check the router bond or another known reference endpoint when several watchers transition together. A failed uplink can also prevent webhook delivery. Preserve the local transition and its timestamp.

## Deliver transitions

For the Grafana stack, forward the named Netwatch events or the `switch-watch:` log events to Loki and choose **one** family for the alert rule. When the existing Discord sender is the delivery path, add the following inside each transition handler after the local log. Change the static text for recovery.

```routeros
:do {
    /system/script/run discord-send
    :global discordSend
    $discordSend "The switch cannot reach peer-a by ICMP"
} on-error={ :log warning "switch-watch: Discord delivery unconfirmed" }
```

Netwatch executes as `*sys`. Load the function inside each handler and verify its required policies fit the Netwatch ceiling. A loader that works from an administrator's terminal can be denied here. Do the first transition exercise with log-only delivery; a missing Discord event can then be distinguished from a missing probe transition. If the shared sender needs privileges outside that ceiling, route the logged transition through the collector instead. Choose a single Discord delivery path to avoid duplicate alerts.

[MikroTik Netwatch](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/netwatch/) · [Traceroute command](https://manual.mikrotik.com/docs/cli-reference/tool/traceroute/)
