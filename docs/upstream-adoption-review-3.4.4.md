# Selective upstream adoption: 3.4.4 development review

Date: 2026-12-10. Development only, not a release.
Base: Better GroBro 3.4.3, `5863af1663a139f25ebe1fadab7888d0c64c334a`.
Comparison source: Robert Zaage [GroBro v3.6.2](https://github.com/robertzaage/GroBro/tree/v3.6.2).
Review baseline: `e6be747e3b0408bd43a6d13eade149e310fc2e74`.

## Adopted and adapted

- Clock synchronization: reachable devices only at scheduled synchronization;
  NEO wake detection from existing telemetry, retry on locally rejected send.
- Configuration reads: stop an interrupted sequence when a device is no
  longer active, preserve optional R76 handling.
- NEO start delay/runtime and NOAH heater register corrections.
- Passive fault diagnostics: SPF verified code texts, other supported device
  families raw codes when the register mapping is not documented. Log only
  changes; missing fields do not clear a fault.
- NEXA energy counters use both 16-bit words; electrical scaling corrections.
  Keep existing names and IDs. NEXA heater, raw battery alarm/protection
  words, and serial numbers are added. Temperature placeholders for absent
  batteries are suppressed; unverified pack 3/4 temperature registers omitted.
- NEXA stable/manual expansion-battery mapping: full serials, persistent
  reservations, count-change transition guard, explicit unknown readings for
  unidentified logical slots, no cached readings resurrected in those slots.
  Duplicate serials and unreadable assignment files do not silently create
  new assignments. Replacement packs require a free or explicitly selected slot.
  Main battery remains slot 1. Existing NOAH UI and assignment workflow reused.
- NEXA weekday controls: full confirmed register words, preservation of other
  bits, zero mask means every day, forbid disabling the last day. Queue explicit
  edits until readback matches; expire stale state, discard pending commands
  on reconnect. Startup reads bounded to two attempts per configured slot.
  Publish only changed confirmed states; retry locally rejected state publishes.
- Smart meter: explicit unavailable marker becomes null instead of leaving
  the previous measurement displayed; real zero remains zero.
- Target MQTT discovery: opt-in via `TARGET_MQTT_HOST=auto`, uses Supervisor
  service credentials in memory, does not overwrite existing configuration,
  fails explicitly instead of falling back to the device broker.

## Prepared but not activated

- External smart-meter command construction (NOAH R310–312, NEXA R309–312).
  No MQTT control, automation or scheduled write is enabled. Upstream
  [issue #258](https://github.com/robertzaage/GroBro/issues/258) documents
  NEXA Smart Mode refusal even with the meter connected. No compatibility
  claim until a complete command path and real-device validation are available.

## Deferred / deliberately not copied

- Built-in device broker: see [adoption review](builtin-broker-adoption-review.md).
  External device broker stays default. No listener or port added.
- Experimental per-pack fault bit interpretation and unverified NEXA pack
  3/4 temperature addresses (see [#240](https://github.com/robertzaage/GroBro/issues/240)).
- Unverified fault texts, blanket timeout/refresh changes, wholesale upstream
  refactor and unproven write controls. Do not replace Better GroBro's working
  firmware composition, cloud forwarding, cell-voltage precision or UI.

## Verification and release boundary

CI 1207: Python 3.11/3.12/3.13 successful, 1,447 tests on Python 3.11.
https://github.com/criticallimit/GroBro/actions/runs/48503314126
The subsequent logical-slot cache change has its own regression test;
CI 1209 is the verification run for the review baseline:
https://github.com/criticallimit/GroBro/actions/runs/48503548527

CI validates software behavior with fixtures and mocked/real local MQTT
tests; it does not demonstrate compatibility with every Growatt firmware.
In particular, new NEXA write controls have not been tested on physical hardware.
Real device acceptance, MQTT packet acknowledgment, and local MQTT acceptance
are distinct. Never claim real device confirmation merely from a successful
broker publish.

No change to version 3.4.3, no release, no tag, no merge to main.
A release requires the owner's express approval.
