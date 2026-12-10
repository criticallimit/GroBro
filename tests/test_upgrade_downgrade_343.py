"""File-level upgrade/downgrade verification against the immutable 3.4.3 tag."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASE = os.getenv("GROBRO_COMPAT_BASE")
DEVICE = "0PVP0000TEST0001"
PACK = "0PVP000PACKA001"
NEW_PACK = "0PVP000PACKB002"


def _run(source, working, code):
    env = dict(os.environ, PYTHONPATH=str(source),
               BETTER_GROBRO_STATE_DIR=str(working / "state_cache"))
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=working, env=env,
        capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.skipif(not BASE, reason="Pinned 3.4.3 source checkout provided in CI")
def test_legacy_persistence_upgrade_and_downgrade(tmp_path):
    setup = f"""
import json
from types import SimpleNamespace
from grobro.ha import battery_position as bp, sensor_cache as sc, supervisor_config as cfg
from grobro.model.growatt_registers import KNOWN_NOAH_REGISTERS
device = {DEVICE!r}
pack = {PACK!r}
bp.save_manual_assignments(device, {{"2": pack}})
bp._save_all_positions({{device: {{pack: 2}}}})
bp.observe_battery_serials(SimpleNamespace(), device, {{"bat2_ser_part_1": pack}})
client = SimpleNamespace()
sc.merge_state(client, device, {{"bat_2_soc_pct": 57}}, KNOWN_NOAH_REGISTERS,
               detected_bat_count=2, max_bat=2)
sc.flush(client, force=True)
options = dict(cfg._DEFAULTS)
options.update(SOURCE_MQTT_HOST="legacy-source.local", TARGET_MQTT_HOST="legacy-ha.local",
               GROWATT_CLOUD=True, KEEP_BATTERY_POSITION=True)
with open("options.json", "w") as f:
    json.dump(options, f)
print(json.dumps(bp.load_battery_ui_state()))
"""
    before = _run(BASE, tmp_path, setup)
    assert before["devices"][0]["manual"]["2"] == PACK
    inspect = f"""
import json
from types import SimpleNamespace
from grobro.ha import battery_position as bp, sensor_cache as sc, supervisor_config as cfg
device = {DEVICE!r}
with open("options.json") as f:
    options = json.load(f)
print(json.dumps({{"positions": bp.load_battery_ui_state()["devices"],
                   "cache": sc._load(device),
                   "options": cfg.normalize_options(options),
                   "defaults": cfg._DEFAULTS}}))
"""
    upgraded = _run(ROOT, tmp_path, inspect)
    assert upgraded["positions"] == before["devices"]
    assert upgraded["cache"]["values"]["bat_2_soc_pct"]["value"] == 57
    assert upgraded["cache"]["max_bat"] == 2
    assert upgraded["options"]["SOURCE_MQTT_HOST"] == "legacy-source.local"
    assert upgraded["options"]["TARGET_MQTT_HOST"] == "legacy-ha.local"
    assert upgraded["options"]["GROWATT_CLOUD"] is True
    assert upgraded["defaults"]["NEXA_WEEKDAY_CONTROLS"] is False
    update = f"""
import json
from types import SimpleNamespace
from grobro.ha import battery_position as bp, sensor_cache as sc
from grobro.model.growatt_registers import KNOWN_NOAH_REGISTERS
device = {DEVICE!r}
bp.save_manual_assignments(device, {{"2": {PACK!r}, "3": {NEW_PACK!r}}})
bp._save_all_positions({{device: {{{PACK!r}: 2, {NEW_PACK!r}: 3}}}})
client = SimpleNamespace()
sc.merge_state(client, device, {{"bat_2_soc_pct": 59}}, KNOWN_NOAH_REGISTERS,
               detected_bat_count=2, max_bat=3)
sc.flush(client, force=True)
print(json.dumps(bp.load_battery_ui_state()))
"""
    _run(ROOT, tmp_path, update)
    downgraded = _run(BASE, tmp_path, inspect)
    assert downgraded["positions"][0]["manual"]["3"] == NEW_PACK
    assert downgraded["positions"][0]["automatic"]["3"] == NEW_PACK
    assert downgraded["cache"]["values"]["bat_2_soc_pct"]["value"] == 59
    assert downgraded["cache"]["max_bat"] == 3
    assert downgraded["options"] == upgraded["options"]
