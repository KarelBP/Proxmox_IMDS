#!/bin/bash

set -e

# Installer configuration.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR=/opt/pve-imds
CONFIG_DIR=/etc/pve-imds
CONFIG="$CONFIG_DIR/interfaces"

# Check root privileges.
if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: This installer must run as root."
    exit 1
fi

# Check required commands.
for COMMAND in ip nft useradd usermod id install visudo systemctl; do
    if ! command -v "$COMMAND" >/dev/null 2>&1; then
        echo "ERROR: Required command not found: $COMMAND"
        exit 1
    fi
done

# Check required source files.
for FILE in \
    pve-imds \
    configure-imds-network \
    configure-imds-arp \
    imds-network.service \
    pve-imds.py \
    pve-imds.service \
    metadata-arp.nft \
    metadata-arp.service
do
    if [ ! -f "$SCRIPT_DIR/$FILE" ]; then
        echo "ERROR: Missing installer file: $FILE"
        exit 1
    fi
done

# Interfaces come from the arguments, or from the configuration already installed.
if [ "$#" -eq 0 ] && [ ! -s "$CONFIG" ]; then
    echo "ERROR: No interfaces given and $CONFIG does not exist."
    echo "Usage: $0 INTERFACE..."
    echo "Example: $0 VLAN10 VLAN20"
    exit 1
fi

for INTERFACE in "$@"; do
    if ! ip link show dev "$INTERFACE" >/dev/null 2>&1; then
        echo "ERROR: Interface does not exist: $INTERFACE"
        exit 1
    fi
done

# Check required group.
if ! getent group www-data >/dev/null 2>&1; then
    echo "ERROR: Required group www-data does not exist."
    exit 1
fi

# Create service account.
if ! id pve-imds >/dev/null 2>&1; then
    echo "Creating pve-imds service account..."
    useradd --system --no-create-home --shell /usr/sbin/nologin pve-imds
fi

# Add service account to www-data group.
usermod -aG www-data pve-imds

# Validate sudoers configuration.
echo "Validating sudoers configuration..."
visudo -cf "$SCRIPT_DIR/pve-imds"

# Install sudoers permissions.
install -o root -g root -m 0440 \
    "$SCRIPT_DIR/pve-imds" \
    /etc/sudoers.d/pve-imds

# Install the interface list; without arguments the existing one is kept.
if [ "$#" -gt 0 ]; then
    install -d -o root -g root -m 0755 "$CONFIG_DIR"
    printf '%s\n' "$@" > "$CONFIG"
    chmod 0644 "$CONFIG"
fi

# Create the application directory.
install -d -o root -g root -m 0755 "$APP_DIR"

# Install network configuration script.
install -o root -g root -m 0755 \
    "$SCRIPT_DIR/configure-imds-network" \
    "$APP_DIR"/configure-imds-network

# Install ARP isolation script.
install -o root -g root -m 0755 \
    "$SCRIPT_DIR/configure-imds-arp" \
    "$APP_DIR"/configure-imds-arp

# Install IMDS server.
install -o root -g root -m 0755 \
    "$SCRIPT_DIR/pve-imds.py" \
    "$APP_DIR"/pve-imds.py

# Install systemd service files.
install -o root -g root -m 0644 \
    "$SCRIPT_DIR/imds-network.service" \
    /etc/systemd/system/imds-network.service

install -o root -g root -m 0644 \
    "$SCRIPT_DIR/pve-imds.service" \
    /etc/systemd/system/pve-imds.service

install -o root -g root -m 0644 \
    "$SCRIPT_DIR/metadata-arp.service" \
    /etc/systemd/system/metadata-arp.service

# Install nftables configuration.
install -o root -g root -m 0644 \
    "$SCRIPT_DIR/metadata-arp.nft" \
    "$APP_DIR"/metadata-arp.nft

# Reload systemd configuration.
systemctl daemon-reload

# Enable automatic startup.
systemctl enable \
    imds-network.service \
    metadata-arp.service \
    pve-imds.service

# Remove the policy routing rule created by older versions.
ip rule del priority 32765 from 169.254.169.254/32 table 100 2>/dev/null || true

# Start services in the required order.
echo "Starting IMDS network configuration..."
systemctl restart imds-network.service

echo "Starting ARP isolation..."
systemctl restart metadata-arp.service

echo "Starting IMDS service..."
systemctl restart pve-imds.service

echo
echo "Proxmox IMDS installation completed."
echo

# Display service status.
systemctl --no-pager --full status \
    imds-network.service \
    metadata-arp.service \
    pve-imds.service
