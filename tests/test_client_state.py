import pytest
from cradlewise_client.state import (
    CradlewiseStateStore,
    cradle_is_active,
    normalize_device_state,
)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, None),
        ({"state": {"state": True}}, None),
        ({"state": {"state": 0}}, False),
        ({"state": {"state": 2}}, False),
        ({"state": {"state": 1, "info": {"opMode": 2}}}, False),
        (
            {
                "state": {
                    "state": 1,
                    "info": {"opMode": 1, "status": {"cradle": {"state": 1}}},
                }
            },
            False,
        ),
        ({"is_cradle_alive": True, "is_cradle_service_alive": False}, False),
        ({"is_cradle_alive": True}, None),
    ],
)
def test_operational_status_distinguishes_unknown_offline_and_recovery(
    payload, expected
):
    assert cradle_is_active(payload) is expected


def test_cloud_command_eligibility_expires_even_with_connected_mqtt():
    store = CradlewiseStateStore("crib", cloud_stale_after=90)
    store.set_connected("cloud", True)
    store.update_cradle_state(
        {"is_cradle_alive": True, "is_cradle_service_alive": True},
        "cloud",
        updated_at=1000,
    )
    assert (
        store.command_available("cloud", now=1089),
        store.command_available("cloud", now=1091),
    ) == (True, False)


def _local_state(**overrides):
    state = {
        "babyPresent": False,
        "babySleepPhaseV2": {"eventValue": 4},
        "babySleepState": 5,
        "actuator": {
            "on": True,
            "amplitude": 24,
            "duration": 15,
            "durationLimit": 30,
            "timeRemaining": 4,
        },
        "bounceLevel": 3,
        "bounceMode": 1,
        "soundSynth": {
            "play": True,
            "volume": 25,
            "trackName": "Calming Rain",
            "ambience": 0,
            "color": 1,
            "heartbeatVolume": 100,
            "breathVolume": 0,
        },
        "musicLevel": 2,
        "musicMode": 0,
        "musicDuration": 60,
        "musicTimeRemaining": 8,
        "light": {"lightOn": True},
        "deviceStatus": {"ambientTemp": 22350},
        "babyMonitor": {"breath": {"rate": 25}},
        "control": {"adaptiveSoothingEnabled": True},
        "maxBounceLimit": 80,
        "maxVolumeLimit": 70,
    }
    state.update(overrides)
    return {"state": {"reported": state}}


def test_normalizer_maps_public_state_surface():
    state = normalize_device_state(_local_state())

    assert (
        state["sleep_phase"],
        state["sleep_state"],
        state["ambient_temperature"],
        state["breath_rate"],
    ) == ("sleep", "Deep sleep", 22.35, 25)


def test_normalizer_rejects_boolean_as_number():
    state = normalize_device_state(_local_state(bounceLevel=True))

    assert state["bounce_level"] is None


def test_store_merges_partial_local_shadow_updates():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("local", True)
    store.update_device_state(_local_state(), "local", updated_at=1_000)
    store.update_device_state(
        {"state": {"reported": {"actuator": {"amplitude": 42}}}},
        "local",
        updated_at=1_001,
    )

    state = store.snapshot(now=1_002)["device_state"]

    assert (state["bounce_duration"], state["bounce_amplitude"]) == (15, 42)


def test_store_prefers_fresh_local_values_over_cloud():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("cloud", True)
    store.set_connected("local", True)
    store.update_device_state({"babyPresent": True}, "cloud", updated_at=1_000)
    store.update_device_state({"babyPresent": False}, "local", updated_at=1_001)

    state = store.snapshot(now=1_002)["device_state"]

    assert (state["baby_present"], state["source"]) == (False, "local")


def test_store_falls_back_after_local_state_becomes_stale():
    store = CradlewiseStateStore("cradle-1", local_stale_after=30, cloud_stale_after=90)
    store.set_connected("cloud", True)
    store.update_device_state({"babyPresent": True}, "cloud", updated_at=1_000)
    store.update_device_state({"babyPresent": False}, "local", updated_at=1_001)

    state = store.snapshot(now=1_032)["device_state"]

    assert (state["baby_present"], state["source"]) == (True, "cloud")


def test_connected_cloud_broker_does_not_keep_old_shadow_available():
    store = CradlewiseStateStore("cradle-1", cloud_stale_after=90)
    store.set_connected("cloud", True)
    store.update_device_state({"babyPresent": True}, "cloud", updated_at=1_000)

    state = store.snapshot(now=2_000)["device_state"]

    assert (state["available"], state["baby_present"]) == (False, True)


def _active_cradle():
    return {
        "state": {"state": 1, "info": {"opMode": 1, "status": {"cradle": {"state": 0}}}}
    }


def test_recent_cloud_liveness_keeps_an_idle_shadow_available():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("cloud", True)
    store.update_device_state(_local_state(), "cloud", updated_at=1000)
    store.update_cradle_state(_active_cradle(), "cloud", updated_at=1999)

    assert store.snapshot(now=2000)["device_state"]["available"] is True


@pytest.mark.parametrize("source", ["local", "cloud"])
def test_explicit_offline_status_invalidates_recent_shadow(source):
    store = CradlewiseStateStore("cradle-1")
    store.set_connected(source, True)
    store.update_device_state(_local_state(), source, updated_at=1000)
    store.update_cradle_state({"state": {"state": 0}}, source, updated_at=1001)

    assert store.snapshot(now=1002)["device_state"]["available"] is False


def test_cloud_liveness_expires_while_broker_stays_connected():
    store = CradlewiseStateStore("cradle-1", cloud_stale_after=90)
    store.set_connected("cloud", True)
    store.update_device_state(_local_state(), "cloud", updated_at=1000)
    store.update_cradle_state(_active_cradle(), "cloud", updated_at=1000)
    store.mark_error("cloud", "Synthetic request failure")

    assert store.snapshot(now=1091)["device_state"]["available"] is False


def test_online_status_restores_cloud_state_after_offline_message():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("cloud", True)
    store.update_device_state(_local_state(), "cloud", updated_at=1000)
    store.update_cradle_state({"state": {"state": 0}}, "cloud", updated_at=1001)
    store.update_cradle_state(_active_cradle(), "cloud", updated_at=1002)

    assert store.snapshot(now=1003)["device_state"]["available"] is True


def test_store_accepts_normalized_media_companion_state():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("local", True)
    store.update_normalized_device_state(
        {"baby_present": False, "sleep_phase": "away"},
        "local",
        updated_at=1_000,
    )

    state = store.snapshot(now=1_001)["device_state"]

    assert (state["baby_present"], state["sleep_phase"]) == (False, "away")


def test_store_never_overwrites_fresh_local_fields_with_cloud():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("cloud", True)
    store.set_connected("local", True)
    store.update_device_state(
        {"babyPresent": True, "musicDuration": 120},
        "cloud",
        updated_at=1_001,
    )
    store.update_device_state({"babyPresent": False}, "local", updated_at=1_000)

    state = store.snapshot(now=1_002)["device_state"]

    assert (state["baby_present"], state["music_duration"]) == (False, 120)


def test_store_exposes_source_error_without_losing_last_value():
    store = CradlewiseStateStore("cradle-1")
    store.set_connected("cloud", True)
    store.update_device_state({"babyPresent": True}, "cloud", updated_at=1_000)
    store.mark_error("cloud", "request timed out")

    state = store.snapshot(now=1_001)["device_state"]

    assert (state["baby_present"], state["sources"]["cloud"]["error"]) == (
        True,
        "request timed out",
    )


def test_reconnect_waits_for_new_local_data_before_overriding_cloud():
    store = CradlewiseStateStore("crib")
    store.set_connected("local", True)
    store.update_device_state(_local_state(babyPresent=True), "local", updated_at=1)
    store.set_connected("local", False)
    store.update_device_state(
        {"babyPresent": False, "maxBounceLimit": 20}, "cloud", updated_at=1000
    )
    store.set_connected("local", True)
    after_connect = store.snapshot(now=1002)["device_state"]
    store.update_device_state({"bounceLevel": 4}, "local", updated_at=1003)
    after_patch = store.snapshot(now=1004)["device_state"]

    assert (
        after_connect["source"],
        after_connect["baby_present"],
        after_patch["max_bounce_limit"],
        after_patch["bounce_level"],
    ) == ("cloud", False, 20, 4)


def test_duplicate_connected_callback_preserves_idle_session():
    store = CradlewiseStateStore("crib")
    store.set_connected("local", True)
    store.update_device_state(_local_state(), "local", updated_at=1)
    store.set_connected("local", True)

    assert store.snapshot(now=1000)["device_state"]["available"] is True
