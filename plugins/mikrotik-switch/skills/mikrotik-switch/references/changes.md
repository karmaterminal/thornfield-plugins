# Change one RouterOS switch port

## Hold one interactive SSH session

1. Read `identity`, `ports`, `bridge`, `vlans` and, when relevant, `bonding`. Map the physical port to the current interface and trace the SSH management path, including the bridge CPU port for in-band management. Select the requested interface by name. Record the affected properties and their previous values.
2. Open a persistent terminal with `ssh -t -o StrictHostKeyChecking=yes crs312-change`. Verify the device and coordinate one writer. Press **Ctrl+X** and wait for **Safe Mode taken** and the **<SAFE>** prompt. If another session owns Safe Mode, leave its session intact. Safe Mode tracks changes from other sessions too.
3. Run the applicable recipe in that terminal, one line at a time. Examples use an invented port, bridge, VLAN and label. Replace them with the observed names and requested values. The examples use plain identifiers. For a label or name containing RouterOS quoting or substitution characters, use an input field in WinBox or correctly escape the literal before entering it.
4. While the terminal remains open in Safe Mode, read the changed values from a second SSH connection. For forwarding changes, also check traffic from an endpoint on the affected port and verify a fresh login on the intended management path.
5. On success, press **Ctrl+X** once to release Safe Mode and retain the change. Confirm the prompt leaves Safe Mode and read back the final values. To abandon a change while still in Safe Mode, press **Ctrl+D**. If the session drops, wait for RouterOS to detect the loss, reconnect and inspect the actual state before retrying. `/quit` is not a rollback. If the client cannot hold a terminal and send control keys, use an interactive terminal for these steps.

## Label a physical port

Read the existing comment. Expect exactly one matching Ethernet interface. If the requested label is already present, report it and finish.

```routeros
/interface ethernet print detail where name="ether3"
/interface ethernet set [find where name="ether3"] comment="lab storage"
/interface ethernet print detail where name="ether3"
```

Check the comment alongside the same interface's default name and link state. For a later reversal, restore the saved comment (`comment=""` if originally empty).

## Move an existing untagged access port to VLAN 30

This recipe covers a live edge port on an existing VLAN-filtering bridge whose untagged membership is derived from its PVID. The single setting below is sufficient only in that topology.

- Confirm the port is a static member of the identified bridge, with `ingress-filtering=yes` and `frame-types=admit-only-untagged-and-priority-tagged`. Exclude trunk, hybrid, bonding and management-path ports.
- Examine configured and effective VLAN membership. The destination VLAN must already cross the intended uplink, and no static tagged/untagged entries or interface lists may independently admit this edge port. Record the previous PVID. If membership is explicit, a separate change must reconcile the relevant VLAN rows while preserving other members.
- Confirm the destination VLAN's endpoint or peer for a traffic test and an independent path back to the switch. If any prerequisite is missing, report which one before changing the port.

```routeros
/interface bridge port print detail where interface="ether3"
/interface bridge vlan print detail where bridge="bridge1"
/interface bridge port set [find where bridge="bridge1" and interface="ether3"] pvid=30
/interface bridge port print detail where interface="ether3"
/interface bridge vlan print detail where bridge="bridge1"
```

Verify the port now appears in the destination's effective untagged membership and has left the old one. Verify the uplink's effective tagged membership and the active edge port's hardware-offload flag against the baseline. Confirm the endpoint reaches its intended VLAN peer. If any check fails or management access is lost, follow the rollback procedure above. To reverse after commit, restore the previous PVID through the same procedure.

[RouterOS Safe Mode](https://help.mikrotik.com/docs/spaces/ROS/pages/328155/Configuration%2BManagement) · [Bridge VLAN table and CPU port](https://help.mikrotik.com/docs/spaces/ROS/pages/28606465/Bridge%20VLAN%20Table) · [Ethernet monitoring](https://help.mikrotik.com/docs/spaces/ROS/pages/8323191/Ethernet)
