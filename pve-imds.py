#!/usr/bin/env python3

import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from urllib.parse import urlsplit


LISTEN_ADDRESS = "169.254.169.254"
LISTEN_PORT = 80

# Interfaces to listen on, one name per line; also read by the shell scripts
INTERFACES_PATH = "/etc/pve-imds/interfaces"

# Cluster-wide view of pmxcfs; every node sees the configs of all guests
PVE_NODES_DIR = "/etc/pve/nodes"

# Config subdirectory under /etc/pve/nodes/<node> for each resource type
CONFIG_SUBDIRS = {
    "qemu": "qemu-server",
    "lxc": "lxc",
}

# How often the background thread rebuilds the guest index and warms the cache
REFRESH_INTERVAL_SECONDS = 15

# Minimum gap between on-demand rebuilds triggered by unknown MAC addresses
MIN_ON_DEMAND_REFRESH_SECONDS = 5

MAC_PATTERN = re.compile(
    r"(?i)\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b"
)

NET_KEY_PATTERN = re.compile(r"^net\d+$")

NEIGH_LLADDR_PATTERN = re.compile(
    r"\blladdr\s+([0-9a-f:]{17})",
    re.IGNORECASE
)

# MAC -> list of running guests using it; replaced as a whole on every rebuild
GUEST_INDEX = {}
GUEST_INDEX_LOCK = threading.Lock()

# Serializes index rebuilds; LAST_REFRESH_TIME is guarded by this lock
REFRESH_LOCK = threading.Lock()
LAST_REFRESH_TIME = 0.0

# Cache of pvesh config output, keyed by (type, vmid), validated by file hash
CONFIG_CACHE = {}
CONFIG_CACHE_LOCK = threading.Lock()


def load_interfaces(config_path):
    interfaces = []

    with open(config_path, encoding="utf-8") as config_file:
        for line in config_file:
            interface_name = line.strip()

            if interface_name:
                interfaces.append(interface_name)

    if not interfaces:
        raise ValueError(
            "No interfaces configured in {}".format(config_path)
        )

    return interfaces


def run_command(command):
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True
    )

    return result.stdout


def run_pvesh(path, *args):
    command = [
        "sudo",
        "-n",
        "/usr/bin/pvesh",
        "get",
        path
    ]

    command.extend(args)

    command.extend([
        "--output-format",
        "json"
    ])

    output = run_command(command)

    return json.loads(output)


def get_client_mac(client_ip, interface_name):
    # Different guests can use the same IP on different interfaces, so only the
    # interface which accepted the request is searched
    output = run_command([
        "ip",
        "neigh",
        "show",
        client_ip,
        "dev",
        interface_name
    ])

    match = NEIGH_LLADDR_PATTERN.search(output)

    if match is None:
        return None

    mac = match.group(1)

    return mac.lower()


def get_config_path(node, resource_type, vmid):
    subdir = CONFIG_SUBDIRS[resource_type]
    file_name = "{}.conf".format(vmid)
    config_path = os.path.join(PVE_NODES_DIR, node, subdir, file_name)

    return config_path


def get_raw_config_macs(raw_text):
    macs = []
    lines = raw_text.splitlines()

    for raw_line in lines:
        line = raw_line.strip()

        # Snapshot and [PENDING] sections follow the current config; stop there
        if line.startswith("["):
            break

        key, separator, value = line.partition(":")

        if not separator:
            continue

        clean_key = key.strip()

        if not NET_KEY_PATTERN.match(clean_key):
            continue

        found_macs = MAC_PATTERN.findall(value)

        for mac in found_macs:
            lower_mac = mac.lower()
            macs.append(lower_mac)

    return macs


def read_config_file(config_path):
    # Returns (macs, file_hash), or None when the file is gone (e.g. migrated)
    try:
        with open(config_path, "rb") as handle:
            raw_bytes = handle.read()
    except FileNotFoundError:
        return None

    raw_text = raw_bytes.decode("utf-8", errors="replace")
    macs = get_raw_config_macs(raw_text)

    # Hash of the raw file; changes whenever the config changes
    hasher = hashlib.sha1(raw_bytes)
    file_hash = hasher.hexdigest()

    return (macs, file_hash)


def get_resource_config(node, resource_type, vmid):
    path = "/nodes/{}/{}/{}/config".format(
        node,
        resource_type,
        vmid
    )

    return run_pvesh(path)


def get_cached_resource_config(node, resource_type, vmid, file_hash):
    cache_key = (resource_type, vmid)

    with CONFIG_CACHE_LOCK:
        cached_entry = CONFIG_CACHE.get(cache_key)

    if cached_entry is not None:
        if cached_entry["file_hash"] == file_hash:
            return cached_entry["config"]

    # Cache miss or config changed: ask pvesh once for this single guest
    config = get_resource_config(
        node,
        resource_type,
        vmid
    )

    new_entry = {
        "file_hash": file_hash,
        "config": config
    }

    with CONFIG_CACHE_LOCK:
        CONFIG_CACHE[cache_key] = new_entry

    return config


def build_guest_index():
    # Running state comes from the cluster; MACs come from the replicated configs
    resources = run_pvesh(
        "/cluster/resources",
        "--type",
        "vm"
    )

    index = {}

    for resource in resources:
        if resource.get("status") != "running":
            continue

        resource_type = resource.get("type")

        if resource_type not in CONFIG_SUBDIRS:
            continue

        node = resource.get("node")
        vmid = resource.get("vmid")

        config_path = get_config_path(node, resource_type, vmid)
        file_info = read_config_file(config_path)

        # Config moved between the two reads (migration in progress); skip it
        if file_info is None:
            continue

        macs, file_hash = file_info

        entry = {
            "node": node,
            "vmid": vmid,
            "type": resource_type,
            "file_hash": file_hash
        }

        for mac in macs:
            entries = index.get(mac)

            if entries is None:
                entries = []
                index[mac] = entries

            # One guest listing the same MAC on two NICs is still one guest
            if entry in entries:
                continue

            entries.append(entry)

    return index


def refresh_guest_index(on_demand):
    global GUEST_INDEX
    global LAST_REFRESH_TIME

    with REFRESH_LOCK:
        now = time.monotonic()
        elapsed = now - LAST_REFRESH_TIME

        # Unknown MACs (non-PVE hosts, scanners) must not trigger pvesh per request
        if on_demand and elapsed < MIN_ON_DEMAND_REFRESH_SECONDS:
            return

        new_index = build_guest_index()

        with GUEST_INDEX_LOCK:
            GUEST_INDEX = new_index

        LAST_REFRESH_TIME = time.monotonic()


def warm_config_cache():
    with GUEST_INDEX_LOCK:
        index = GUEST_INDEX

    live_keys = set()
    all_entry_lists = index.values()

    for entries in all_entry_lists:
        for entry in entries:
            cache_key = (entry["type"], entry["vmid"])

            if cache_key in live_keys:
                continue

            live_keys.add(cache_key)

            try:
                # Calls pvesh only for guests whose config hash is not cached yet
                get_cached_resource_config(
                    entry["node"],
                    entry["type"],
                    entry["vmid"],
                    entry["file_hash"]
                )
            except Exception:
                logging.exception(
                    "Cache warm-up failed for %s %s on %s",
                    entry["type"],
                    entry["vmid"],
                    entry["node"]
                )

    # Drop cache entries of guests that are no longer running anywhere
    with CONFIG_CACHE_LOCK:
        keys_view = CONFIG_CACHE.keys()

        # Copy the keys first; deleting while iterating a dict view is not allowed
        cached_keys = list(keys_view)

        for cache_key in cached_keys:
            if cache_key not in live_keys:
                del CONFIG_CACHE[cache_key]


def refresh_loop():
    while True:
        try:
            refresh_guest_index(on_demand=False)
            warm_config_cache()
        except Exception:
            logging.exception("Background refresh failed")

        time.sleep(REFRESH_INTERVAL_SECONDS)


def resolve_guest(client_mac):
    with GUEST_INDEX_LOCK:
        entries = GUEST_INDEX.get(client_mac)

    if entries is None:
        return None

    if len(entries) > 1:
        raise RuntimeError(
            "MAC address matches multiple Proxmox resources"
        )

    entry = entries[0]

    # The index may be up to one interval old; check the config file is still valid
    config_path = get_config_path(
        entry["node"],
        entry["type"],
        entry["vmid"]
    )

    file_info = read_config_file(config_path)

    if file_info is None:
        return None

    macs, file_hash = file_info

    if client_mac not in macs:
        return None

    guest = {
        "node": entry["node"],
        "vmid": entry["vmid"],
        "type": entry["type"],
        "file_hash": file_hash
    }

    return guest


def find_guest(client_mac):
    guest = resolve_guest(client_mac)

    if guest is not None:
        return guest

    # Index miss or stale entry (new guest, migration, MAC change): rebuild once
    refresh_guest_index(on_demand=True)

    guest = resolve_guest(client_mac)

    return guest


class DeviceBoundServer(ThreadingHTTPServer):

    def __init__(self, server_address, handler_class, interface_name):
        # Must be set before the parent constructor, which calls server_bind()
        self.interface_name = interface_name
        super().__init__(server_address, handler_class)

    def server_bind(self):
        # Replies leave through this interface whatever the client address is,
        # so no routes to the guest subnets are needed
        device_name = self.interface_name.encode("utf-8")
        self.socket.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_BINDTODEVICE,
            device_name
        )

        # HTTPServer.server_bind() would also do a reverse DNS lookup of the
        # address, which delays the start of every socket when DNS is down
        TCPServer.server_bind(self)
        self.server_name = self.server_address[0]
        self.server_port = self.server_address[1]


class MetadataHandler(BaseHTTPRequestHandler):

    def send_json(self, status, data):
        response_text = json.dumps(
            data,
            indent=2
        )

        response = response_text.encode("utf-8")
        content_length = str(len(response))

        self.send_response(status)
        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8"
        )
        self.send_header(
            "Content-Length",
            content_length
        )
        self.end_headers()

        self.wfile.write(response)

    def do_GET(self):

        parsed_url = urlsplit(self.path)
        path = parsed_url.path

        if path not in ("/metadata", "/metadata/"):
            self.send_json(404, {
                "error": "Endpoint not found"
            })
            return

        try:
            client_ip = self.client_address[0]

            # Rejects anything that is not a valid IP before it reaches a command
            ipaddress.ip_address(client_ip)

            client_mac = get_client_mac(
                client_ip,
                self.server.interface_name
            )

            if client_mac is None:
                self.send_json(404, {
                    "error": "Client MAC address not found",
                    "client_ip": client_ip
                })
                return

            guest = find_guest(client_mac)

            if not guest:
                self.send_json(404, {
                    "error": "No matching Proxmox guest found",
                    "client_ip": client_ip,
                    "client_mac": client_mac
                })
                return

            config = get_cached_resource_config(
                guest["node"],
                guest["type"],
                guest["vmid"],
                guest["file_hash"]
            )

            # QEMU stores the guest name as "name", LXC as "hostname"
            guest_name = config.get("name")

            if guest_name is None:
                guest_name = config.get("hostname")

            self.send_json(200, {
                "provider": "Proxmox",
                "node": guest["node"],
                "vmid": guest["vmid"],
                "type": guest["type"],
                "name": guest_name,
                "mac": client_mac,
                "config": config
            })

        except Exception:
            logging.exception("Metadata request failed")

            self.send_json(500, {
                "error": "Metadata lookup failed"
            })

    def log_message(self, format, *args):
        message = format % args

        logging.info(
            "%s %s - %s",
            self.server.interface_name,
            self.client_address[0],
            message
        )


def main():

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s"
    )

    interfaces = load_interfaces(INTERFACES_PATH)
    servers = []

    # Open all sockets first, so that a wrong interface name stops the service
    for interface_name in interfaces:
        server = DeviceBoundServer(
            (LISTEN_ADDRESS, LISTEN_PORT),
            MetadataHandler,
            interface_name
        )
        servers.append(server)

    # Daemon thread: keeps the guest index and the pvesh cache fresh
    refresh_thread = threading.Thread(
        target=refresh_loop,
        name="guest-index-refresh",
        daemon=True
    )
    refresh_thread.start()

    server_threads = []

    for server in servers:
        server_thread = threading.Thread(
            target=server.serve_forever,
            name="server-{}".format(server.interface_name),
            daemon=True
        )
        server_thread.start()
        server_threads.append(server_thread)

        logging.info(
            "Metadata server listening on %s:%s via %s",
            LISTEN_ADDRESS,
            LISTEN_PORT,
            server.interface_name
        )

    try:
        for server_thread in server_threads:
            server_thread.join()
    except KeyboardInterrupt:
        logging.info("Stopping metadata server")
    finally:
        for server in servers:
            server.server_close()


if __name__ == "__main__":
    main()
