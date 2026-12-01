"""Read-only proposal of a LAN endpoint for the built-in device broker."""
import ipaddress
import os

from grobro.broker.status import snapshot
from grobro.ha.supervisor_config import _supervisor_request, _addon_info, SupervisorConfigError

LAN_NETWORKS = tuple(ipaddress.ip_network(net) for net in
                     ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lan_addresses(network):
    if not isinstance(network, dict):
        return []
    docker = network.get("docker") or {}
    try:
        docker_net = ipaddress.ip_network(docker.get("address", ""), strict=False)
    except (ValueError, TypeError):
        docker_net = None
    addresses = {}
    for interface in network.get("interfaces", []):
        if not isinstance(interface, dict):
            continue
        name = str(interface.get("interface", ""))
        if name.startswith(("docker", "veth", "hassio", "br-", "tun", "tap", "wg", "tailscale")):
            continue
        ipv4 = interface.get("ipv4") or {}
        if ipv4.get("ready") is not True:
            continue
        for address in ipv4.get("address", []):
            try:
                ip = ipaddress.IPv4Interface(address).ip
            except (TypeError, ValueError):
                continue
            if not any(ip in net for net in LAN_NETWORKS):
                continue
            if docker_net is not None and ip in docker_net:
                continue
            key = str(ip)
            addresses[key] = addresses.get(key, False) or interface.get("primary") is True
    return [{"host": host, "primary": primary} for host, primary in
            sorted(addresses.items(), key=lambda item: (not item[1], item[0]))]


def propose_endpoint(network, addon, broker, internal_port=7006):
    result = {"host": None, "port": None, "addresses": lan_addresses(network),
              "ready": False, "device_reachability_verified": False}
    if broker.get("source_mode") != "builtin":
        return {**result, "reason": "external_broker"}
    if not broker.get("source_connected"):
        return {**result, "reason": "broker_not_ready"}
    # Supervisor exposes the actual host mapping; never use the container port
    # as a guess if the port has not been published.
    mappings = addon.get("network") if isinstance(addon, dict) else None
    if not isinstance(mappings, dict):
        return {**result, "reason": "port_mapping_unknown"}
    port = mappings.get(f"{internal_port}/tcp")
    if type(port) is not int or not 1 <= port <= 65535:
        return {**result, "reason": "port_not_published"}
    result["port"] = port
    addresses = result["addresses"]
    primary = [item["host"] for item in addresses if item["primary"]]
    if len(primary) == 1:
        result["host"] = primary[0]
    elif len(addresses) == 1:
        result["host"] = addresses[0]["host"]
    else:
        return {**result, "reason": "address_selection_required" if addresses else "no_lan_address"}
    # This is a proposal, not proof that a remote battery can reach the host.
    return {**result, "ready": True, "reason": "confirmation_required"}


def discover_broker_endpoint():
    try:
        network = _supervisor_request("GET", "/network/info")
        addon = _addon_info()
        port = int(os.getenv("DEVICE_BROKER_PORT", "7006"))
        return propose_endpoint(network, addon, snapshot(), port)
    except (SupervisorConfigError, ValueError, TypeError):
        return {"host": None, "port": None, "addresses": [], "ready": False,
                "device_reachability_verified": False, "reason": "supervisor_unavailable"}
