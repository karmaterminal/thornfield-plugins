# First RouterOS SSH connection

1. On an isolated management link, identify the device by its label, DHCP lease or existing inventory. The CRS312 hardware guide gives 192.168.88.1 as the factory management address and RouterOS as the factory boot OS. Check the actual address and credentials supplied with the unit. The MGMT/BOOT Ethernet jack and the RJ45 serial console are different connectors.
2. From an established administrative session, check the running version with `/system resource print` and the SSH service with `/ip service print detail where name=ssh`. Use the configured port and permitted management source. Resolve provisioning or service restrictions from that session.
3. For diagnostics, provision a RouterOS user in a custom group with policies `ssh,read`. RouterOS's built-in group named `read` has additional policies. Use a separate account with `ssh,read,write` for the port changes in this skill. For multiple agents, use individually attributable users/keys. Import **only the client's public key** for its user. For example, after uploading the public key file to RouterOS, an administrator can run `/user ssh-keys import public-key-file=switch-observer.pub user=switch-observer`.
4. Add an OpenSSH host entry on the machine that runs the agent. Example values below use a documentation address. Verify the server host-key fingerprint against trusted provisioning information or from a directly connected, physically identified setup link. Enroll the verified key in that machine's known-hosts file for the address and port OpenSSH uses. A changed key needs reconciliation with the device's identity.

```sshconfig
Host crs312-read
    HostName 192.0.2.12
    User switch-observer
    IdentityFile ~/.ssh/switch-observer
    IdentitiesOnly yes
    StrictHostKeyChecking yes
    ForwardAgent no
```

For a write session, use a second alias such as `crs312-change` pointing to the same device with its change user's key. Test from the actual agent host. The helper uses batch authentication, so a passphrase-protected key needs an available local SSH agent with the key loaded.

```sh
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes crs312-read '/system resource print'
```

For a dedicated management network, keep MGMT/BOOT outside the data bridge and bonds. The factory address may be on the bridge. Verify a fresh login to the standalone management address before starting the LACP cutover.

A RouterOS reply includes the board name and running version. On a timeout, check the management route, service port and access restrictions. On a key or authentication error, resolve the named SSH error locally. If the SwOS System page is visible, follow the SwOS recipe. A reboot into a different OS interrupts forwarding and may change the management address and configuration.

[MikroTik hardware guide](https://help.mikrotik.com/docs/spaces/UM/pages/17956990/CRS312-4C%208XG-RM) · [RouterOS users and SSH keys](https://help.mikrotik.com/docs/spaces/ROS/pages/8978504/User) · [RouterOS SSH](https://help.mikrotik.com/docs/spaces/ROS/pages/132350014/SSH)
