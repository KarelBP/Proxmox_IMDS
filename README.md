# Proxmox_IMDS
Instance Metadata Service for Proxmox VE

A guest requests `http://169.254.169.254/metadata` and gets its own metadata.
The guest can use any IP address, it does not have to belong to a subnet known
to the node. It only needs a route to `169.254.169.254` on its interface, for
example `default dev eth0`. The exception is an address which the node itself
uses, the node drops requests from it.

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

## Firewall

One rule is enough for all interfaces. In `/etc/pve/nodes/<node>/host.fw`:

```
[RULES]

IN ACCEPT -dest 169.254.169.254 -p tcp -dport 80
```

It needs no source or interface, because the server only listens on the
configured interfaces.

## Reverse path filter

Strict mode (`1`) drops requests from addresses the node has no route to. The
higher of the `all` and the interface value applies, it must be `0` or `2`.
With `2` the node also needs a default route.

```bash
sysctl net.ipv4.conf.all.rp_filter net.ipv4.conf.VLAN10.rp_filter
```
