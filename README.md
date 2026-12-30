# Proxmox_IMDS
Instance Metadata Service for Proxmox VE

This is a naïve implementation, intended for lab use. A guest requests
`http://169.254.169.254/metadata` and gets its own metadata. The request travels
all the way to the bridge and only then the node asks who sent it: it looks up the
IP address in its ARP table and the MAC address in the guest configs. In other
words, it believes what the guest says about itself. The guest can use any IP
address, it does not have to belong to a subnet known to the node. The exception
is an address which the node itself uses, the node drops requests from it.

The guest needs no special route to `169.254.169.254`, its default route is
enough. The node takes over the packets even if they are sent to the MAC address
of the default gateway. A guest without a gateway can use `default dev eth0`.

## Installation

Run on every node, with the bridges the guests are connected to (for example
SDN VNets) as arguments:

```bash
bash install.sh VLAN10 VLAN20
```

The program is installed in `/opt/pve-imds`, its configuration in `/etc/pve-imds`.
The interfaces are stored in `/etc/pve-imds/interfaces`, one per line.
Running `install.sh` again without arguments keeps the list.

## Adding an interface

Add a line to `/etc/pve-imds/interfaces` and restart the services:

```bash
systemctl restart imds-network.service metadata-arp.service pve-imds.service
```

## Isolation and migration

Every node answers only its own guests. The nftables table `metadata_arp` drops
all ARP and IP traffic of `169.254.169.254` on the uplinks of the bridges, in
both directions.

After a live migration the guest still has the MAC address of the old node in
its ARP cache. The new node takes over packets for `169.254.169.254` whatever
MAC address they are sent to, so the guest does not have to notice anything.

The rules contain the MAC address of the bridge and the names of its uplinks. If
the MAC address changes or you add an uplink, restart `metadata-arp.service`.

## Firewall

If the Proxmox VE firewall is enabled, it has to accept the requests. Add one
rule per interface at the datacenter level, so it applies to all nodes. In
`/etc/pve/firewall/cluster.fw`:

```
[RULES]

IN ACCEPT -i VLAN10 -dest 169.254.169.254 -p tcp -dport 80
IN ACCEPT -i VLAN20 -dest 169.254.169.254 -p tcp -dport 80
```

Use the bridges from `/etc/pve-imds/interfaces`, not their uplinks such as
`vmbr1.10`.

## Reverse path filter

Strict mode (`1`) drops requests from addresses the node has no route to. The
higher of the `all` and the interface value applies, it should be `2`. The node
also needs a default route then. With `0`, guests with the firewall enabled on
their network device do not get an answer.

```bash
sysctl net.ipv4.conf.all.rp_filter net.ipv4.conf.VLAN10.rp_filter
```
## Articles
[True Crime](https://www.linkedin.com/pulse/true-crime-karel-bene%C5%A1-bmg2f/) - Implementing IMDS on Proxmox VE
