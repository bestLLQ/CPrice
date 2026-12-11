"""Adaptive runtime telemetry must never re-roll a device's running state."""
from __future__ import annotations

import json

from backend import identity


def _fresh_profile() -> dict:
    prof = identity.new_profile()
    prof["sk"] = "Q" * 92
    prof["sk_source"] = "mint"
    return prof


def test_new_profile_has_consistent_runtime_telemetry():
    prof = _fresh_profile()

    assert 0 <= prof["battery_level"] <= 100
    assert prof["is_charging"] in (0, 1)
    assert prof["battery_drain_per_hour"] > 0
    assert prof["battery_charge_per_hour"] > prof["battery_drain_per_hour"]
    assert prof["telemetry_cpu_busy"] in (0, 1, 2, 3)
    assert 1 <= prof["mem_free_mb"] <= prof["ram_gb"] * 1024
    assert prof["telemetry_version"] == identity.TELEMETRY_VERSION
    assert identity.profile_problems(prof) == []


def test_battery_decreases_slowly_and_cpu_memory_move_one_bounded_step():
    prof = _fresh_profile()
    now = prof["battery_updated_at"]
    prof.update({
        "battery_level": 100.0,
        "is_charging": 0,
        "battery_state_changed_at": now,
    })
    old_cpu = prof["telemetry_cpu_busy"]
    old_mem = prof["mem_free_mb"]

    changed = identity.evolve_runtime_telemetry(prof, now + 30 * 60 * 1000)
    level = prof["battery_level"]
    max_mem_step = max(16, int(prof["ram_gb"] * 1024 * 0.378 * 0.015))

    assert changed is True
    # 30 minutes at the real-device 3-6%/h rate; never 100 -> 30.
    assert 94.5 <= level < 100.0
    assert 0 <= prof["telemetry_cpu_busy"] <= 3
    assert abs(prof["telemetry_cpu_busy"] - old_cpu) <= 1
    assert abs(prof["mem_free_mb"] - old_mem) <= max_mem_step
    assert prof["battery_updated_at"] == now + 30 * 60 * 1000


def test_battery_charges_slowly_and_stays_on_charger_until_full():
    prof = _fresh_profile()
    now = prof["battery_updated_at"]
    prof.update({
        "battery_level": 10.0,
        "is_charging": 1,
        "battery_state_changed_at": now,
    })

    identity.evolve_runtime_telemetry(prof, now + 60 * 60 * 1000)

    assert 26.0 <= prof["battery_level"] <= 40.0
    assert prof["is_charging"] == 1


def test_short_interval_does_not_change_any_runtime_value():
    prof = _fresh_profile()
    before = {
        "battery": prof["battery_level"],
        "cpu": prof["telemetry_cpu_busy"],
        "mem": prof["mem_free_mb"],
    }

    identity.evolve_runtime_telemetry(prof, prof["battery_updated_at"] + 2_000)

    assert prof["battery_level"] == before["battery"]
    assert prof["telemetry_cpu_busy"] == before["cpu"]
    assert prof["mem_free_mb"] == before["mem"]


def test_charging_turns_off_after_full_and_state_changes_are_not_frequent():
    prof = _fresh_profile()
    now = prof["battery_updated_at"]
    prof.update({
        "battery_level": 99.9,
        "is_charging": 1,
        "battery_state_changed_at": now - 20 * 60 * 1000,
    })

    identity.evolve_runtime_telemetry(prof, now)

    assert prof["battery_level"] == 100.0
    assert prof["is_charging"] == 0
    assert prof["battery_state_changed_at"] == now


def test_clock_rollback_does_not_rewind_battery():
    prof = _fresh_profile()
    now = prof["battery_updated_at"]
    prof["battery_level"] = 72.0

    identity.evolve_runtime_telemetry(prof, now - 60_000)

    assert prof["battery_level"] == 72.0
    assert prof["battery_updated_at"] == now


def test_legacy_profile_backfills_runtime_fields_without_rotation(tmp_path, monkeypatch):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend.paths import profile_file

    old = {
        "uuid": "0123456789abcdef",
        "oaid": "A" * 64,
        "shumeiid_fingerprint": "B" * 48,
        "shumeiid_ts": "20240101000000",
        "shumeiid": "20240101000000" + "B" * 48,
        "sk": "8" * 92,
        "sk_source": "existing",
        "device_trait": "KB2000",
        "device_brand": "OnePlus",
        "android_version": "14",
        "build_id": "UKQ1.230924.001",
        "identity_version": 1,
        "first_install_time": 1700000000000,
        "battery_level": 80.0,
        "is_charging": 0,
    }
    profile_file().write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: (_ for _ in ()).throw(
        AssertionError("runtime backfill must not rotate identity")))

    prof = identity.ensure_profile()
    saved = json.loads(profile_file().read_text(encoding="utf-8"))

    assert prof["uuid"] == old["uuid"]
    assert prof["sk"] == old["sk"]
    assert prof["telemetry_cpu_busy"] in (0, 1, 2, 3)
    assert prof["mem_free_mb"] > 0
    assert saved == prof
    assert identity.profile_problems(saved) == []


def test_runtime_fields_serialise_for_telemetry_payload():
    prof = _fresh_profile()
    fields = identity.runtime_telemetry_fields(prof)
    stat = json.loads(fields["batteryStat"])

    assert fields["cpuBusy"] in {"0", "1", "2", "3"}
    assert int(fields["memFree"]) == prof["mem_free_mb"]
    assert stat["batteryLevel"] == f"{prof['battery_level']:.1f}"
    assert stat["isCharging"] == str(prof["is_charging"])
    assert stat["isPowerSaveMode"] == ("1" if prof["battery_level"] <= 20 else "0")
