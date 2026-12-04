# Changelog

## 0.3.0 (2026-12-03)

- Added five fixed-field SSH inventories for scripts, scheduler, Netwatch, API services and SNMP access.
- Added one-shot cleanup, startup and recurring schedules, effective-policy troubleshooting, and a disabled Netwatch transition example.
- Added HTTPS REST and native API-SSL reads, SNMPv3 and syslog setup, and a Collector configuration for interface metrics and Loki events.
- Added secret-handling regression tests and opt-in disposable CHR tests for scheduler success, sender failure, permission denial and Netwatch transitions.

## 0.2.0 (2026-12-01)

- Added a three-peer LACP commissioning recipe for one router LAN bond and two machine bonds. It covers the dedicated management port, hardware offload, VLAN membership, peer negotiation, failover and throughput verification.
- Added SwOS LAG checks for the same cabling plan.

## 0.1.0 (2026-11-30)

- Added RouterOS SSH commissioning and scoped switch inspection, including copper/SFP+ combo media, negotiated rate, hardware offload and VLAN membership.
- Added Safe Mode recipes for labeling an interface and moving a single access port between existing VLANs, with readback and rollback.
- Added SwOS browser management over a trusted IPv4 link or an SSH jump host, and documented the stored SwOS configuration available from RouterOS.
