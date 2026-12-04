# RouterOS SNMP and syslog with an OpenTelemetry Collector

| Signal | Route |
| --- | --- |
| Port counters and link state | The Collector polls the switch via SNMPv3/UDP 161. Its metrics pipeline writes to a metrics backend such as Mimir, which Grafana queries. |
| Reachability and script events | The switch sends selected syslog messages to the Collector. Its logs pipeline exports to Loki via OTLP/HTTP. |
| Distributed traces | Tempo takes instrumented spans. SNMP samples and Netwatch transitions produce metrics and logs. |

## Configure the switch

1. From the management network, inventory `snmp` with the helper. In **IP → SNMP → Communities** (or the corresponding CLI menu), create a dedicated SNMPv3 user/community with `security=private` (authPriv), `read-access=yes`, `write-access=no`, and `addresses=<poller-IP>/32` for IPv4 or `/128` for IPv6. Use the Collector's source address as the switch sees it, including any Kubernetes egress NAT. Set distinct authentication and privacy passphrases privately. Select SHA256 and AES where both ends offer them. The CHR 7.20.6 integration test used SHA1/AES. On a build that offers only SHA1/AES, use it only when local policy permits. Its Collector names are `SHA` and `AES`.
2. Review **every** existing community, including the factory `public` row. Restrict or retire any broad v1/v2c access as part of the change, accounting for existing pollers. Configure those controls **before** `/snmp/set enabled=yes`. Limit UDP 161 on the switch input path to the actual poller. SNMP traps on UDP 162 are a separate, optional push mechanism.
3. From the Collector's network namespace, check one scalar such as `sysUpTime.0` (1.3.6.1.2.1.1.3.0) and a short IF-MIB walk. Supply credentials through a protected SNMP client configuration. A timeout can also mean source restriction, wrong user, or mismatched auth/privacy settings. Verify that a read succeeds, write access is disabled, and the old community cannot read from an unintended source.
4. On RouterOS builds with `remote-log-format`, configure an unused remote logging action. The example sends BSD syslog to a collector at a documentation address. Replace it with the collector's management address, and restrict the receiver to the switch. On older builds, check the action's CLI help for `bsd-syslog=yes`. UDP syslog is best-effort and unencrypted; use a trusted management link or protected tunnel.

```routeros
/system/logging/action/add name=switchotel target=remote remote=192.0.2.20 remote-port=15514 remote-log-format=syslog
/system/logging/add topics=netwatch,info action=switchotel
```

This forwards Netwatch's native transition messages. To forward the recipe's bounded diagnostics, add a rule for the script messages **after** confirming what other scripts write. Where available, use `topics=script regex="^switch-watch:" action=switchotel`. Avoid broad debug/fetch logs. In Loki, alert on one event family to avoid sending two notifications per transition. Record added rule IDs and previous SNMP settings. For rollback, remove only the added rules, then the unused action; restore the previous poller access and enabled state.

## Wire the Collector

The [two-pipeline example](../assets/otel-switch.yaml) is for a Collector distribution that ships `snmp`, `syslog`, `resource`, `batch` and OTLP/HTTP. Check the installed binary with `otelcol-contrib components` and its version. The native SNMP receiver requires explicit OID mapping. An existing Prometheus `snmp_exporter` using `if_mib` can also feed the Collector's Prometheus receiver. Assign one poller per switch, especially if the Collector is a DaemonSet.

| Example environment setting | Meaning |
| --- | --- |
| `SWITCH_SNMP_ENDPOINT=udp://192.0.2.12:161` | Actual switch management address |
| `SWITCH_SNMP_USER`, `SWITCH_SNMP_AUTH_TYPE`, `SWITCH_SNMP_AUTH_PASSWORD`, `SWITCH_SNMP_PRIV_PASSWORD` | Match the switch. Supply secrets through the deployment's secret mechanism. |
| `SWITCH_SYSLOG_LISTEN=192.0.2.20:15514` | UDP address present on the Collector and reachable from the switch |
| `SWITCH_TIMEZONE=Etc/UTC`, `SWITCH_ID=crs312-lab` | Switch time zone for RFC3164 and stable device identity. This receiver is dedicated to that device. |
| `SWITCH_METRICS_OTLP_BASE` | Metrics backend's OTLP/HTTP base, e.g. `https://mimir.example.net/otlp`. Confirm which metrics store Grafana actually uses. |
| `SWITCH_LOKI_OTLP_BASE` | Loki's OTLP base, e.g. `https://loki.example.net/otlp`. The exporter appends `/v1/logs`. Enable structured metadata and add deployment-specific tenant/auth headers and CA settings as needed. |

Merge the named components and pipelines into the existing configuration. Keep the trace pipeline pointing to Tempo. Validate the merged configuration with the deployed binary, e.g. `otelcol-contrib validate --config=collector.yaml`. Verify receiver **and exporter** accepted/sent counts, then query Grafana's metrics data source for an interface byte counter and Loki for a controlled transition under `{service_name="routeros"}`. If the metrics backend has yet to be selected, confirm local collection with a temporary debug metrics exporter before claiming durable metrics.

The example exports cumulative 64-bit IF-MIB octet counters labeled by `ifName` and numeric operational status (1 = up, 2 = down). Compute `8 × rate(bytes)` in the metrics backend to get bit/s. Treat a counter decrease as a reset. For a two-port LACP bond, chart the two physical member rates separately to see hashing, or sum those two in one direction for utilization. Adding the logical bond to the same sum can double-count traffic. Compare a controlled transfer with RouterOS port counters; actual visibility of hardware-switched traffic depends on the interface and device. Extend with errors/discards and per-model health OIDs after checking their values on the unit.

[MikroTik SNMP](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/snmp/) · [RouterOS logging](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/log/) · [Collector SNMP receiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/receiver/snmpreceiver) · [Collector syslog receiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/receiver/syslogreceiver) · [Loki OTLP](https://grafana.com/docs/loki/latest/send-data/otel/) · [Mimir OTLP](https://grafana.com/docs/mimir/latest/configure/configure-otel-collector/)
