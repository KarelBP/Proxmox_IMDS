#!/bin/bash

set -e

# Installer configuration.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Check root privileges.
if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: This installer must run as root."
    exit 1
fi

# Check required commands.
for COMMAND in useradd usermod id install visudo systemctl; do
    if ! command -v "$COMMAND" >/dev/null 2>&1; then
        echo "ERROR: Required command not found: $COMMAND"
        exit 1
    fi
done

# Check required source files.
for FILE in \
    proxmox-imds \
    configure-imds-network \
    imds-network.service \
    proxmox-imds.py \
    proxmox-imds.service \
    metadata-arp.nft \
    metadata-arp.service
do
    if [ ! -f "$SCRIPT_DIR/$FILE" ]; then
        echo "ERROR: Missing installer file: $FILE"
        exit 1
    fi
done

# Check required group.
if ! getent group www-data >/dev/null 2>&1; then
    echo "ERROR: Required group www-data does not exist."
    exit 1
fi

# Create service account.
if ! id proxmox-imds >/dev/null 2>&1; then
    echo "Creating proxmox-imds service account..."
    useradd --system --no-create-home --shell /usr/sbin/nologin proxmox-imds
fi

# Add service account to www-data group.
usermod -aG www-data proxmox-imds

# Validate sudoers configuration.
echo "Validating sudoers configuration..."
visudo -cf "$SCRIPT_DIR/proxmox-imds"

# Install sudoers permissions.
install -o root -g root -m 0440 \
    "$SCRIPT_DIR/proxmox-imds" \
    /etc/sudoers.d/proxmox-imds

# Install network configuration script.
install -o root -g root -m 0755 \
    "$SCRIPT_DIR/configure-imds-network" \
    /usr/local/sbin/configure-imds-network

# Install IMDS server.
install -o root -g root -m 0755 \
    "$SCRIPT_DIR/proxmox-imds.py" \
    /usr/local/sbin/proxmox-imds.py

# Install systemd service files.
install -o root -g root -m 0644 \
    "$SCRIPT_DIR/imds-network.service" \
    /etc/systemd/system/imds-network.service

install -o root -g root -m 0644 \
    "$SCRIPT_DIR/proxmox-imds.service" \
    /etc/systemd/system/proxmox-imds.service

install -o root -g root -m 0644 \
    "$SCRIPT_DIR/metadata-arp.service" \
    /etc/systemd/system/metadata-arp.service

# Install nftables configuration.
install -d -o root -g root -m 0755 /etc/nftables.d

install -o root -g root -m 0644 \
    "$SCRIPT_DIR/metadata-arp.nft" \
    /etc/nftables.d/metadata-arp.nft

# Reload systemd configuration.
systemctl daemon-reload

# Enable automatic startup.
systemctl enable \
    imds-network.service \
    metadata-arp.service \
    proxmox-imds.service

# Start services in the required order.
echo "Starting IMDS network configuration..."
systemctl restart imds-network.service

echo "Starting ARP isolation..."
systemctl restart metadata-arp.service

echo "Starting IMDS service..."
systemctl restart proxmox-imds.service

echo
echo "Proxmox IMDS installation completed."
echo

# Display service status.
systemctl --no-pager --full status \
    imds-network.service \
    metadata-arp.service \
    proxmox-imds.service
