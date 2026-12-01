# Manage the running SwOS instance

SwOS exposes configuration in its web UI over IPv4 HTTP. For a nearby management host with an IPv4 route, open the switch's management address directly. For a remote browser, use a trusted SSH host that can reach the switch. SSH terminates at the jump host. Its connection onward to SwOS is ordinary HTTP, so keep that hop on the trusted management segment.

## Open a local forward

Run this on the machine whose browser will open the UI. Substitute the **switch IPv4 as seen by the jump host** for the documentation address and use the jump host's configured SSH alias. The jump host must allow local TCP forwarding and have a verified SSH host key.

```sh
ssh -NT -a -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes \
    -L 127.0.0.1:18080:192.0.2.12:80 mgmt-jump
```

Leave this process running in the foreground. Open `http://127.0.0.1:18080/` in that machine's browser. Sign in to SwOS and verify the switch's identity and version in **System**. A bound local port proves only that SSH opened the listener. If the page fails, check the jump host's route, SwOS management source/VLAN restrictions and forwarding permissions. Close the tunnel with **Ctrl+C**.

## Work in the SwOS UI

| Task | Steps and completion check |
| --- | --- |
| Diagnose a physical link | Inspect **Link** for status, negotiated speed and duplex. Use **SFP** for module diagnostics where present, and compare two **Stats** or **Errors** samples without clearing counters. |
| Check three LACP pairs | In **LAG**, use dynamic LACP with at least one active end on each link. Verify that both members of each pair share a **Trunk** and **Partner**, and that the three peers form three distinct trunks. The **Group** field applies to static LAG. Keep MGMT/BOOT out of the pairs. |
| Rename a port | In **Link**, match the port number and record its existing **Name**. Edit that field. Review pending edits before **Apply All**, then reload and check the new name on the same port. Restore the old value through the same field if needed. |
| Inspect a VLAN | Read **VLANs** for the VLAN ID and port members, **VLAN** for each port's default VLAN ID, receive policy and filtering mode, and **System** for management restrictions. Trace the uplink and management path before proposing edits. |
| Preserve the current configuration | In **System**, use **Save Backup**, store the downloaded file privately and verify it arrived. **Restore Backup** replaces configuration. |
| Switch to RouterOS for direct SSH | For an explicitly requested OS change, first save the SwOS configuration and arrange a management path into RouterOS. Use **System → Boot RouterOS** during the agreed outage. Reconnect to RouterOS at its management address and verify the board and version. |

For a forwarding change, verify both a new browser login over the intended management path and traffic from an affected endpoint. If the switch becomes unreachable, use the previously arranged local management path and saved state. RouterOS Safe Mode applies only while RouterOS is running.

## Maintain stored SwOS settings from RouterOS

When RouterOS is running on a CRS312, its SSH CLI exposes a limited `/system swos` menu for stored SwOS configuration. For example, when a SwOS backup is requested, `/system swos save-config` creates `swos.config` on the device. Download it privately **before reboot** and verify the copy. MikroTik also documents loading the saved configuration, setting the SwOS address and servicing its firmware from this menu. Live SwOS port, VLAN and link work uses the browser procedure above.

[SwOS management interface](https://help.mikrotik.com/docs/spaces/SWOS/pages/328415/SwOS) · [CRS3xx SwOS controls](https://help.mikrotik.com/docs/spaces/SWOS/pages/76415036/CRS3xx%2Band%2BCSS3xx%2Bseries%2BManual) · [SwOS configuration from RouterOS](https://help.mikrotik.com/docs/spaces/ROS/pages/30474317/Marvell%2BPrestera%2Bswitch%2Bchip%2Bfeatures) · [OpenSSH local forwarding](https://man.openbsd.org/ssh.1)
