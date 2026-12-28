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

systemctl disable --now pve-imds.service || true
systemctl disable --now metadata-arp.service || true
systemctl disable --now imds-network.service || true

# Remove nftables ARP isolation table.
echo "Removing nftables configuration..."

if nft list table bridge metadata_arp >/dev/null 2>&1; then
    nft delete table bridge metadata_arp
fi

# Remove IMDS IP addresses.
echo "Removing IMDS IP addresses..."

# Search all interfaces, the configuration may have changed since the last start.
$IP -o -4 addr show to 169.254.169.254/32 | while read -r _ INTERFACE _; do
    $IP addr del 169.254.169.254/32 dev "$INTERFACE" || true
done

# Remove the policy routing rule created by older versions.
$IP rule del priority 32765 from 169.254.169.254/32 table 100 2>/dev/null || true

# Remove installed files.
echo "Removing installed files..."

rm -f /etc/sudoers.d/pve-imds
rm -f /etc/systemd/system/imds-network.service
rm -f /etc/systemd/system/pve-imds.service
rm -f /etc/systemd/system/metadata-arp.service

rm -f /opt/pve-imds/configure-imds-network
rm -f /opt/pve-imds/configure-imds-arp
rm -f /opt/pve-imds/pve-imds.py
rm -f /opt/pve-imds/metadata-arp.nft

rm -f /etc/pve-imds/interfaces
rmdir /etc/pve-imds 2>/dev/null || true
rmdir /opt/pve-imds 2>/dev/null || true

# Remove service account.
echo "Removing service account..."

if id pve-imds >/dev/null 2>&1; then
    userdel pve-imds
fi

# Reload systemd configuration.
echo "Reloading systemd configuration..."

systemctl daemon-reload
systemctl reset-failed

echo
echo "Proxmox IMDS has been uninstalled."
