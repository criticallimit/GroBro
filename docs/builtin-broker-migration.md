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


## Reversible broker selection and scoped cleanup

AUTO is an onboarding recommendation, not a permanent lock. Both broker choices
remain individually selectable after installation. Changing a device listener
does not by itself require changing the HA MQTT broker.

If other integrations still rely on the external broker, keep that broker
running. HA Core normally uses one MQTT broker connection. Moving HA Core to
the internal broker requires an explicitly verified migration or a separately
validated bridge for the other MQTT clients; do not silently switch Core while
these clients remain dependent on its old connection. No automatic wildcard
bridge is enabled. If other clients cannot be accounted for, leave the HA target
unchanged and offer the built-in Growatt listener with the existing HA broker.

Retained-message cleanup is a separate, reversible migration phase:

1. Inventory retained messages on the exact old endpoint with a read-only
   MQTT client; do not subscribe to or store unrelated payloads unnecessarily.
   Determine ownership from an exact Better GroBro publish manifest or verified
   discovery identifiers and origin, not merely a common discovery prefix.
2. Stage the new endpoint and preserve entity unique IDs. Verify the HA
   integration is actually using the new endpoint (or the chosen bridge
   arrangement), and verify telemetry and command acknowledgement. A local
   broker TCP connection alone is insufficient.
3. Ensure Better GroBro has stopped publishing to the old endpoint. Present
   a preview of the exact old retained topics eligible for deletion and a
   recoverable, access-restricted backup. Never include credentials in a report.
4. After explicit confirmation, delete only those verified old retained
   topics using zero-length retained MQTT publications with acknowledged QoS.
   Never send a wildcard deletion, clear the whole database, or delete Home
   Assistant registry entries. Do not send discovery tombstones to a broker
   still consumed by Core or bridged back into Core for those entities.
5. Verify the eligible topics are absent from the old broker, and unrelated
   clients and HA entities are still functional. If verification fails, stop
   and offer rollback; never continue deleting more topics.

The cleanup applies to the actual retired source or target endpoint, not
necessarily the Mosquitto add-on itself. Source protocol topics need a separate
ownership check and must not be replayed as control commands. In shared broker
mode, retained HA discovery and state topics in the active target broker must
remain untouched even when the Growatt source broker changes.

The release implements the backup, migration preparation, live checks and cleanup preview. Automatic retained-message deletion on unmanaged brokers is deliberately disabled because topic-specific bridge isolation and publisher quiescence cannot be verified through MQTT alone. No automatic bridge is configured.

## Experimental Growatt device migration

In the existing Growatt Cloud Ingress page, discover devices with your own Growatt account, select the exact logger serial, and save the original endpoint. The built-in device listener must be running with a mapped host port matching the original device port. For eligible new NOAH/NEXA loggers only, a separate explicit confirmation permits one R17 write. Do not use this function unless manual endpoint recovery is available. Verify the local R17/R18 readback after connection. The recovery button attempts one R17 write of the saved original address after local readback. Neither a cloud acknowledgement nor packet acceptance proves successful migration or recovery. A persistent attempt marker blocks automatic repeats, including after restarts. Firmware behavior and the real portal response still require hardware validation. No separate add-on is needed.
