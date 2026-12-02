# Migrating to Better GroBro's optional built-in brokers

The existing external MQTT configuration remains the default. The integrated Growatt TLS listener and the integrated HA MQTT broker can be enabled separately. The HA broker uses the bundled Eclipse Mosquitto engine; the standalone Mosquitto add-on is not required in the fully internal mode.

## Before changing anything

1. Create a Home Assistant backup including the MQTT broker and Better GroBro. Keep the existing MQTT integration, its configuration entry, device registry and entity registry. Do not delete and re-add the integration.
2. Record the current host ports, source and target connection settings and MQTT discovery prefix (HA_BASE_TOPIC). Keep the prefix and device serial assignments unchanged.
3. Inventory other MQTT clients, including Smart Meter, Zigbee2MQTT and other integrations. They may also rely on Mosquitto. Do not stop or remove the external broker until all those clients have been accounted for.
4. The new broker starts with its own empty retained-message database. Better GroBro republishes discovery and states through its existing reconnect and fresh telemetry paths; sleeping devices may need to report again. Unrelated MQTT topics, retained messages, ACLs, credentials and persistent sessions are not automatically copied. Do not copy an active Mosquitto database.

## Phase 1: Growatt only

- Leave HA_BROKER external. Set DEVICE_BROKER builtin. Prefer a serial allowlist.
- In the add-on Network configuration, map container 7006/tcp to a free host port (for example 17006 if 7006 is occupied). Set the Growatt dataloggers to the HA host IP and that port. The self-signed certificate is intended for devices using an IP address, not a DNS hostname.
- Check the live broker status and actual device count. Verify NOAH, NEO, NEXA where available, including Read All, command acknowledgement, Smart Meter and optional cloud forwarding. Keep the external broker running.

## Phase 2: HA MQTT broker

- Choose a strong internal MQTT username and password. Set HA_BROKER builtin. Map container 1883/tcp to a free host port such as 11883. Do not expose it to the internet; this listener uses plain MQTT.
- In Settings > Devices & services > MQTT, reconfigure the existing MQTT integration to connect to the HA host IP, the mapped port and the new credentials. Do not remove the integration. If the existing installation cannot be reconfigured without deleting the entry, stop and retain the external broker.
- Keep the same discovery prefix. Verify existing entity IDs, device identifiers, automations, dashboard controls and new telemetry. A green HA broker indicator only proves Better GroBro is connected to its MQTT broker, not that HA Core or other clients are connected.
- Reconfigure any remaining MQTT clients individually. If other clients need their old retained data or ACLs, keep the external broker until an appropriate migration is planned.

## Rollback

Keep the original broker installed and its data intact throughout verification. To roll back, restore the original MQTT integration endpoint and credentials, set HA_BROKER and DEVICE_BROKER back to external as appropriate, restore each device's original endpoint, and restart Better GroBro. Remove any conflicting host port mappings. Verify fresh telemetry and commands. Do not delete entity registry entries or stored battery mappings.

## Final removal

Only after a successful verification and backup should the separate Mosquitto add-on be stopped. Check all MQTT-dependent services again before uninstalling it. No automatic uninstall or registry migration is performed by Better GroBro.
