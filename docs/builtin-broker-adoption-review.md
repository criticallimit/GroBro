# Built-in device broker: adoption review

Status: deferred, not enabled. Existing source/target/forward MQTT settings and
release metadata are unchanged.

## Upstream evidence

- Robert Zaage GroBro v3.6.2: https://github.com/robertzaage/GroBro/tree/v3.6.2/grobro/broker
- Implementation: https://github.com/robertzaage/GroBro/commit/74b914a559943039b160b65083f8caff982ce27b
- Design, tests and NEO 800 field report: https://github.com/robertzaage/GroBro/pull/272

## Benefit and limitations

The optional source-side MQTT 3.1/3.1.1 listener tolerates malformed datalogger
topics and repeated CONNECT packets that some standard brokers reject. It
can simplify new device installations and provides direct session visibility.
Home Assistant still requires a separate target MQTT broker. There is no
demonstrated performance or reliability improvement for an already-working
NOAH/NEO external-broker installation. The reported field test is not a
long-term test of all device families.

## Blockers to direct adoption

1. Upstream BuiltinTransport.publish returns (0, 0) even if no device is
   connected and DeviceBroker.publish returns false. Better GroBro uses
   publish_succeeded to decide whether to enqueue readback and cache state.
   A disconnected destination or rejected enqueue must report failure.
2. Upstream BuiltinTransport.subscribe is a no-op; source readiness needs
   an explicit listener-ready transition equivalent to acknowledged c/#.
3. Upstream login uses the claimed client ID (or username) and an optional
   serial allowlist, not proof of device identity. A serial allowlist alone
   is not authentication. Never expose this listener to the Internet; TLS
   encrypts transport but does not authenticate clients by default.
4. Broker callbacks originate in an asyncio thread. Preserve existing
   runtime locks, forwarding behavior, bounded queues and shutdown ordering.
5. The existing external listener may already own port 7006. Do not silently
   bind, switch endpoints, change certificates or migrate devices.

## Acceptance criteria before enabling

- Explicit opt-in; external remains default, no listener port exposed by
  default. Validated TLS certificate paths and private-key permissions.
- Network isolation and documented identity limitations; mandatory explicit
  device allowlist, with authenticated mode where firmware permits.
- Failed write delivery/queueing must not be reported as locally accepted.
  Device acceptance still requires protocol confirmation/readback.
- Source readiness, disconnect/reconnect, duplicate connections, malformed
  packets, packet size, idle timeout, queue capacity and shutdown tested.
- Existing NEO/NOAH/NEXA commands, cloud forwarding in both directions,
  diagnostic redaction, gateway routing and deduplication pass full CI.
- Real-device testing of problematic dataloggers before claiming compatibility.

Do not deploy the upstream broker merely to replace a working external MQTT
setup. Reconsider as an optional compatibility feature when needed.
