# Three two-port LACP bonds on a CRS312

Use this RouterOS v7 layout to switch traffic between two machines and the LAN side of their internet router. Each peer has its own IEEE 802.3ad aggregator. The three logical bonds share the CRS312's hardware-offloaded data bridge. Routing, firewalling and NAT for internet access remain on the upstream router.

| Peer | Example switch ports | Logical bridge port |
| --- | --- | --- |
| Router, two LAN ports in the same LACP group | `ether1`, `ether2` | `bond-router` |
| Machine A, two NICs in one host bond | `ether3`, `ether4` | `bond-host-a` |
| Machine B, two NICs in one host bond | `ether5`, `ether6` | `bond-host-b` |
| Administration or recovery | Front-panel MGMT/BOOT, normally `ether9` | Standalone management interface |

These are example assignments. Match the actual cables, default names and current names on the unit. Any of the eight copper data ports or four logical combo ports can participate. A combo port's T and F sockets are two media choices for one interface. Each pair needs two distinct ports at the same speed and full duplex.

## Establish management before changing bridge membership

The 10/100 MGMT/BOOT jack attaches to the CPU. The twelve 10G interfaces attach to the 98DX8212 switch chip. Bridging MGMT into the data LAN makes traffic crossing that jack CPU-forwarded and joins the two networks at Layer 2. Other eligible switch-chip ports can still show hardware offload. Keep MGMT outside the data bridge and all three bonds.

Check the live configuration before assuming that plugging into MGMT provides an independent path. The factory management IP may belong to the bridge.

```routeros
/interface ethernet print detail
/interface bridge port print detail
/interface bridge vlan print detail
/interface bonding print detail
/ip address print detail
/ip dhcp-client print detail
```

If MGMT is already bridged, use the RJ45 **serial console** or another verified path independent of the port being moved. Record the existing bridge row, management addressing and access rules. In Safe Mode, detach only the identified MGMT row, configure the intended standalone management address or DHCP client on that interface, and verify service/firewall access from the management network. Use a separate management subnet if the data bridge keeps an IP. Commit this step only after a **fresh SSH login** to the standalone address succeeds. If management already works independently, leave it in place.

## Build one pair at a time

1. Inventory the six ports, their existing bridge/bond membership, VLAN rows, interface lists, and any IP, DHCP or VLAN interfaces bound to them. Record the original bridge-port settings and the peer configuration for rollback. Confirm that the router supports **LAN-side** LACP on the selected ports. WAN aggregation on a router can be a separate feature.
2. On each peer, prepare one dynamic LACP group. On a host, put the IP configuration on the bond or its VLAN subinterface. Match the intended access or trunk policy on both ends. Keep the second cable disconnected or administratively down until both ends are configured. This avoids briefly joining two independent forwarding ports to the same peer.
3. From the verified management path, open a persistent Safe Mode session using the [interactive change procedure](changes.md#hold-one-interactive-ssh-session). Reuse the existing data bridge. On a clean switch with no data bridge, create one for the intended LAN design. For the **flat, untagged** example below, the bridge is named `bridge` and uses `vlan-filtering=no`. Preserve an existing VLAN-filtering configuration.
4. For the current pair only, remove its two individual bridge-port rows if present, after resolving dependent configuration. If membership comes from an interface list, adjust the list so the physical members cannot be added back dynamically. If the correct bond and bridge row already exist, inspect them and skip their `add` commands. Resolve conflicting membership before continuing.
5. Run the two lines for **one peer**, using its observed names. These bridge-port examples assume a flat LAN. On a VLAN-filtering bridge, apply the site's PVID, frame admission and ingress-filtering settings as the logical bond is added. Move explicit tagged or untagged VLAN membership to the logical bond, preserve unrelated members and the bridge CPU port's existing management policy, and stage membership before carrying traffic.

```routeros
/interface bonding add name=bond-router mode=802.3ad slaves=ether1,ether2
/interface bridge port add bridge=bridge interface=bond-router hw=yes
```

```routeros
/interface bonding add name=bond-host-a mode=802.3ad slaves=ether3,ether4
/interface bridge port add bridge=bridge interface=bond-host-a hw=yes
```

```routeros
/interface bonding add name=bond-host-b mode=802.3ad slaves=ether5,ether6
/interface bridge port add bridge=bridge interface=bond-host-b hw=yes
```

Bring up the second member and complete the checks below for that peer before releasing Safe Mode and moving to the next. If a check fails, keep the second link down during rollback, undo the switch changes with **Ctrl+D** in the owning Safe Mode session, and restore any peer-side changes separately. Verify the previous forwarding path and a new management login.

## Prove each pair works

Run the two monitor commands for each observed bond name. Read bridge offload and LACP state separately.

```routeros
/interface bridge port print
/interface bonding monitor bond-router once
/interface bonding monitor-slaves bond-router once
```

| Check | Acceptance evidence |
| --- | --- |
| Bridge and links | The current bond shows the **H** flag on the intended data bridge. Neither physical member appears as a separate bridge port. Both links negotiate 10G full duplex. At completion, all three bonds pass these checks on the same bridge, with MGMT absent from the data bridge and every bond. |
| Aggregation | Each bond has two active ports. Both members report the expected peer's system ID and the same partner key within the pair. Check synchronized, collecting and distributing (`S`, `C`, `D`) in local and partner flags. On a Linux peer using the bonding driver, inspect `/proc/net/bonding/<bond-name>` for the selected aggregator and both NICs. |
| Reachability | Verify a fresh management SSH login. From each machine, test its intended LAN gateway and internet path. Test machine-to-machine traffic over the intended VLAN policy. |
| Failover | When the link policy allows one surviving member, take down one member during the commissioning window. Verify forwarding after convergence, restore it and wait for both members to rejoin before testing the other. If either end requires two active members, a single failure can bring the bond down. |

**Throughput.** Two 10G full-duplex links provide up to 20 Gbit/s aggregate line rate in each direction per bond. A single ordinary TCP or UDP flow uses one member and tops out at that member's rate before overhead. Prestera hashes switch egress using L2, L3 and L4 fields where available. Changing RouterOS `transmit-hash-policy` has no effect on the hardware hash. The router and hosts each select their own transmit member. A peer hashing only MAC addresses can put every stream to one destination on one link.

Use two sufficiently fast endpoints on the same VLAN to measure switching alone. For example, run `iperf3 -s` on machine B and `iperf3 -c <machine-B-LAN-IP> -P 8` on A, then repeat with `-R`. Compare the physical members' TX/RX byte deltas on both sides in each direction. Hash collisions and unequal flow sizes can yield an uneven split. An internet test also measures the router, WAN and remote service. Report negotiated rates, active members, offload flags and measured goodput separately.

[MikroTik Prestera bonding and bridge examples](https://manual.mikrotik.com/docs/bridging-and-switching/marvell-prestera-switch-chip-features/) · [RouterOS bond monitoring and hash policy](https://help.mikrotik.com/docs/spaces/ROS/pages/8323193/Bonding) · [CRS312 block diagram](https://cdn.mikrotik.com/web-assets/product_files/CRS312-4C8XGr2_261038.png) · [CRS312 factory management address](https://cdn.mikrotik.com/web-assets/product_files/CRS312-4Cplus8XG-RM-qg_190711.pdf) · [Linux bonding driver](https://docs.kernel.org/networking/bonding.html)
