#!/bin/bash

set -e

IP=/usr/sbin/ip
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Check root privileges.
if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: This uninstaller must run as root."
    exit 1
fi

# Check required commands.
for COMMAND in systemctl nft userdel; do
    if ! command -v "$COMMAND" >/dev/null 2>&1; then
        echo "ERROR: Required command not found: $COMMAND"
        exit 1
    fi
done

# Stop and disable services.
echo "Stopping and disabling services..."

systemctl disable --now proxmox-imds.service || true
systemctl disable --now metadata-arp.service || true
systemctl disable --now imds-network.service || true

# Remove nftables ARP isolation table.
echo "Removing nftables configuration..."

if nft list table bridge metadata_arp >/dev/null 2>&1; then
    nft delete table bridge metadata_arp
fi

# Remove IMDS IP addresses.
echo "Removing IMDS IP addresses..."

$IP addr del 169.254.169.254/32 dev VLAN10 2>/dev/null || true
$IP addr del 169.254.169.254/32 dev VLAN20 2>/dev/null || true

# Remove routing table entries.
echo "Removing IMDS routes..."

$IP route del 10.0.10.0/24 dev VLAN10 table 100 2>/dev/null || true
$IP route del 10.0.20.0/24 dev VLAN20 table 100 2>/dev/null || true

# Remove policy routing rule.
$IP rule del priority 32765 from 169.254.169.254/32 table 100 2>/dev/null || true

# Remove installed files.
echo "Removing installed files..."

rm -f /etc/sudoers.d/proxmox-imds
rm -f /etc/systemd/system/imds-network.service
rm -f /etc/systemd/system/proxmox-imds.service
rm -f /etc/systemd/system/metadata-arp.service

rm -f /usr/local/sbin/configure-imds-network
rm -f /usr/local/sbin/proxmox-imds.py
rm -f /etc/nftables.d/metadata-arp.nft

# Remove service account.
echo "Removing service account..."

if id proxmox-imds >/dev/null 2>&1; then
    userdel proxmox-imds
fi

# Reload systemd configuration.
echo "Reloading systemd configuration..."

systemctl daemon-reload
systemctl reset-failed

echo
echo "Proxmox IMDS has been uninstalled."
