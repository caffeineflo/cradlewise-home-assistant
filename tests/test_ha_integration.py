from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from cradlewise_client.cloud import CLIENT_SECRET, CloudAuthenticationError

try:
    from homeassistant import config_entries, data_entry_flow
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.const import CONF_EMAIL, CONF_NAME, CONF_PASSWORD, Platform
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import issue_registry as ir
    from pytest_homeassistant_custom_component.common import MockConfigEntry
except ModuleNotFoundError:
    pytest.skip(
        "Home Assistant runtime tests require the isolated .ha-test environment",
        allow_module_level=True,
    )

from cradlewise_client.certificates import (
    BrokerCertificateError,
    BrokerUnreachableError,
)
from cradlewise_client.cloud import CradleAccount, ProvisionedCredentials, UserDevice

from custom_components.cradlewise import BASE_PLATFORMS, async_setup_entry
from custom_components.cradlewise.camera import CradlewiseBridgeCamera
from custom_components.cradlewise.config_flow import (
    CradlewiseConfigFlow,
    CradlewiseOptionsFlow,
    RegistrationNotFoundError,
)
from custom_components.cradlewise.const import (
    CONF_ALLOW_INSECURE_HTTP,
    CONF_BABY_ID,
    CONF_BEARER_TOKEN,
    CONF_BRIDGE_API_VERSION,
    CONF_BRIDGE_STATUS_URL,
    CONF_BRIDGE_VERSION,
    CONF_CLIENT_CERTIFICATE,
    CONF_CLIENT_PRIVATE_KEY,
    CONF_CONFIRM_REGISTRATION_REMOVAL,
    CONF_CONNECTION_MODE,
    CONF_CRADLE_ID,
    CONF_DEVICE_ID,
    CONF_GROUP_CA_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_SERVER_CA_CERTIFICATE,
    CONF_SNAPSHOT_URL,
    CONF_STREAM_URL,
    CONNECTION_MODE_AUTOMATIC,
    CONNECTION_MODE_CLOUD,
    CONNECTION_MODE_LOCAL,
    DOMAIN,
)
from custom_components.cradlewise.coordinator import CradlewiseCoordinator
from custom_components.cradlewise.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.cradlewise.repairs import (
    ClientCertificateRepairFlow,
    async_schedule_client_certificate_issue_updates,
    async_update_client_certificate_issue,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enable_custom_integrations"),
]

CRADLE_ID = "00000000-0000-4000-8000-000000000001"
DEVICE_ID = "00000000-0000-4000-8000-000000000002"
BRIDGE_URL = "http://bridge.test:8088"
STATE_URL = f"{BRIDGE_URL}/state"
INFO_URL = f"{BRIDGE_URL}/info"
STREAM_URL = "rtsp://bridge.test:8560/cradlewise"
TOKEN = "test-bearer-token"


def _credentials() -> ProvisionedCredentials:
    return ProvisionedCredentials(
        device_id=DEVICE_ID,
        client_certificate="client certificate",
        client_private_key="client private key",
        group_ca_certificate="group CA",
    )


def _account() -> CradleAccount:
    return CradleAccount(baby_id=42, cradle_id=CRADLE_ID, name="Nursery Crib")


def time_to_datetime(offset_seconds: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)


def _base_entry_data() -> dict[str, Any]:
    credentials = _credentials()
    return {
        CONF_NAME: "Nursery Crib",
        CONF_CONNECTION_MODE: CONNECTION_MODE_LOCAL,
        CONF_BABY_ID: 42,
        CONF_CRADLE_ID: CRADLE_ID,
        CONF_LOCAL_HOST: "192.0.2.10",
        CONF_DEVICE_ID: credentials.device_id,
        CONF_CLIENT_CERTIFICATE: credentials.client_certificate,
        CONF_CLIENT_PRIVATE_KEY: credentials.client_private_key,
        CONF_GROUP_CA_CERTIFICATE: credentials.group_ca_certificate,
        CONF_SERVER_CA_CERTIFICATE: "server CA",
    }


def _bridge_info(cradle_id: str = CRADLE_ID) -> dict[str, Any]:
    return {
        "api_version": 1,
        "bridge_version": "0.1.0",
        "device": {"id": cradle_id},
        "capabilities": {"camera": True},
        "endpoints": {"state": "/state", "snapshot": "/snapshot.jpg"},
        "stream": {"url": STREAM_URL},
    }


def _bridge_payload() -> dict[str, Any]:
    timestamp = time.time()
    return {
        "bridge": {"cradle_id": CRADLE_ID, "healthy": True},
        "mqtt": {"connected": True},
        "webrtc": {
            "connection_state": "connected",
            "ice_connection_state": "connected",
        },
        "media": {"video_track": True, "audio_track": True},
        "cradle_state": {
            "updated_at": timestamp,
            "wifi_strength": -45,
            "wifi_ssid": "crib-test",
        },
        "device_state": {
            "updated_at": timestamp,
            "baby_present": False,
            "baby_needs_attention": False,
            "baby_needs_help": False,
            "crib_helping": False,
            "light_on": False,
            "loud_sound_detected": False,
            "rocking_not_effective": False,
            "obstruction_detected": False,
            "lower_breath_rate_alert": False,
            "sleep_phase": "away",
            "sleep_state": "Baby not present",
            "bouncing": False,
            "bounce_mode": 0,
            "bounce_level": 0,
            "bounce_amplitude": 20,
            "bounce_duration": 10,
            "bounce_duration_limit": 30,
            "bounce_time_remaining": 0,
            "music_playing": False,
            "music_mode": 0,
            "music_level": 0,
            "music_volume": 25,
            "music_mood": "calm",
            "music_duration": 60,
            "music_time_remaining": 0,
            "adaptive_soothing_enabled": True,
            "max_bounce_limit": 60,
            "max_volume_limit": 80,
            "software_version": "0.2.72",
        },
    }


def _bridge_entry_data() -> dict[str, Any]:
    return {
        **_base_entry_data(),
        CONF_BRIDGE_STATUS_URL: BRIDGE_URL,
        CONF_BEARER_TOKEN: TOKEN,
        CONF_STREAM_URL: STREAM_URL,
        CONF_SNAPSHOT_URL: f"{BRIDGE_URL}/snapshot.jpg",
        CONF_BRIDGE_API_VERSION: 1,
        CONF_BRIDGE_VERSION: "0.1.0",
    }


def _mock_cloud_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.authenticate",
        lambda self: None,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.list_accounts",
        lambda self: [_account()],
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.provision_credentials",
        lambda self, account, **kwargs: _credentials(),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.get_cradle_ip",
        lambda self, cradle_id: "192.0.2.10",
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow._pin_credentials",
        lambda credentials, host: "server CA",
    )


async def _start_account_flow(
    hass: HomeAssistant,
    mode: str,
) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={CONF_CONNECTION_MODE: mode},
    )
    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == f"account_{mode}"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_EMAIL: "parent@example.com", CONF_PASSWORD: "secret"},
    )


async def test_automatic_setup_retains_cloud_credentials_and_provisions_local(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)

    result = await _start_account_flow(hass, CONNECTION_MODE_AUTOMATIC)

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["title"] == "Nursery Crib"
    assert result["data"][CONF_CONNECTION_MODE] == CONNECTION_MODE_AUTOMATIC
    assert result["data"][CONF_EMAIL] == "parent@example.com"
    assert result["data"][CONF_PASSWORD] == "secret"
    assert result["data"][CONF_LOCAL_HOST] == "192.0.2.10"
    assert result["data"][CONF_SERVER_CA_CERTIFICATE] == "server CA"


async def test_local_only_setup_discards_account_credentials(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)

    result = await _start_account_flow(hass, CONNECTION_MODE_LOCAL)

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert CONF_EMAIL not in result["data"]
    assert CONF_PASSWORD not in result["data"]


async def test_cloud_only_setup_does_not_require_local_discovery(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)

    def fail_local_discovery(self: object, cradle_id: str) -> str:
        raise AssertionError("cloud-only setup must not discover the local broker")

    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.get_cradle_ip",
        fail_local_discovery,
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_CLOUD)

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CONNECTION_MODE] == CONNECTION_MODE_CLOUD
    assert CONF_LOCAL_HOST not in result["data"]
    assert CONF_SERVER_CA_CERTIFICATE not in result["data"]


async def test_automatic_setup_continues_when_the_local_broker_is_offline(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)

    def fail_pin(credentials: ProvisionedCredentials, host: str) -> str:
        raise OSError("local broker unavailable")

    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow._pin_credentials",
        fail_pin,
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_AUTOMATIC)

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_EMAIL] == "parent@example.com"
    assert CONF_LOCAL_HOST not in result["data"]
    assert CONF_SERVER_CA_CERTIFICATE not in result["data"]


async def test_automatic_setup_continues_when_local_discovery_fails(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)

    def fail_local_discovery(self: object, cradle_id: str) -> None:
        raise OSError("local discovery unavailable")

    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.get_cradle_ip",
        fail_local_discovery,
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_AUTOMATIC)

    assert (
        result["type"],
        result["data"][CONF_CONNECTION_MODE],
        result["data"][CONF_EMAIL],
        CONF_LOCAL_HOST in result["data"],
    ) == (
        data_entry_flow.FlowResultType.CREATE_ENTRY,
        CONNECTION_MODE_AUTOMATIC,
        "parent@example.com",
        False,
    )


async def test_local_only_setup_removes_registration_when_discovery_fails(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    removed: list[list[str]] = []
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.get_cradle_ip",
        lambda self, cradle_id: None,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.remove_user_devices",
        lambda self, account, device_ids: removed.append(device_ids) or device_ids,
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_LOCAL)

    assert (result["type"], result["reason"], removed) == (
        data_entry_flow.FlowResultType.ABORT,
        "cannot_find_device",
        [[DEVICE_ID]],
    )


async def test_local_only_setup_reports_registration_cleanup_failure(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.get_cradle_ip",
        lambda self, cradle_id: None,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.remove_user_devices",
        lambda self, account, device_ids: [],
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_LOCAL)

    assert (result["type"], result["reason"]) == (
        data_entry_flow.FlowResultType.ABORT,
        "registration_cleanup_failed",
    )


async def test_local_only_setup_removes_registration_when_broker_pin_fails(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    removed: list[list[str]] = []
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow._pin_credentials",
        Mock(side_effect=BrokerCertificateError("broker unavailable")),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.remove_user_devices",
        lambda self, account, device_ids: removed.append(device_ids) or device_ids,
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_LOCAL)

    assert (result["type"], result["reason"], removed) == (
        data_entry_flow.FlowResultType.ABORT,
        "cannot_connect_local",
        [[DEVICE_ID]],
    )


async def test_automatic_setup_reports_cloud_provisioning_io_failure(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)

    def fail_provisioning(self: object, account: CradleAccount, **kwargs: Any) -> None:
        raise OSError("certificate service unavailable")

    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.provision_credentials",
        fail_provisioning,
    )

    result = await _start_account_flow(hass, CONNECTION_MODE_AUTOMATIC)

    assert (result["type"], result["reason"]) == (
        data_entry_flow.FlowResultType.ABORT,
        "cannot_connect",
    )


async def test_reconfigure_switches_to_local_only_without_replacing_identity(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow._pin_credentials",
        lambda credentials, host: "refreshed server CA",
    )
    schedule_reload = Mock()
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        schedule_reload,
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_base_entry_data(),
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "old-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_CONNECTION_MODE: CONNECTION_MODE_LOCAL,
            CONF_EMAIL: "",
            CONF_PASSWORD: "",
            CONF_LOCAL_HOST: "192.0.2.10",
        },
    )

    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == CRADLE_ID
    assert entry.data[CONF_CONNECTION_MODE] == CONNECTION_MODE_LOCAL
    assert entry.data[CONF_SERVER_CA_CERTIFICATE] == "refreshed server CA"
    assert CONF_EMAIL not in entry.data
    assert CONF_PASSWORD not in entry.data
    assert schedule_reload.call_count == 0


async def test_reconfigure_repins_a_changed_local_broker_address(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    pin_calls: list[str] = []

    def pin_changed_host(credentials: ProvisionedCredentials, host: str) -> str:
        pin_calls.append(host)
        return "new server CA"

    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow._pin_credentials",
        pin_changed_host,
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_base_entry_data(),
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "old-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "",
            CONF_LOCAL_HOST: "192.0.2.11",
        },
    )

    assert result["reason"] == "reconfigure_successful"
    assert pin_calls == ["192.0.2.11"]
    assert entry.data[CONF_LOCAL_HOST] == "192.0.2.11"
    assert entry.data[CONF_SERVER_CA_CERTIFICATE] == "new server CA"


async def test_reconfigure_repins_an_automatic_entry_at_the_same_address(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow._pin_credentials",
        lambda credentials, host: "rotated server CA",
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_base_entry_data(),
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "old-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "",
            CONF_LOCAL_HOST: "192.0.2.10",
        },
    )

    assert (
        result["reason"],
        entry.data[CONF_SERVER_CA_CERTIFICATE],
    ) == ("reconfigure_successful", "rotated server CA")


async def test_reconfigure_cloud_only_to_automatic_discovers_local_address(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            key: value
            for key, value in _base_entry_data().items()
            if key not in {CONF_LOCAL_HOST, CONF_SERVER_CA_CERTIFICATE}
        }
        | {
            CONF_CONNECTION_MODE: CONNECTION_MODE_CLOUD,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "old-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "",
            CONF_LOCAL_HOST: "",
        },
    )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_LOCAL_HOST] == "192.0.2.10"
    assert entry.data[CONF_SERVER_CA_CERTIFICATE] == "server CA"


async def test_reauth_updates_credentials_for_the_existing_cradle(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_cloud_setup(monkeypatch)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_base_entry_data(),
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "old-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": entry.entry_id,
        },
        data=dict(entry.data),
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_EMAIL: "new-parent@example.com",
            CONF_PASSWORD: "new-secret",
        },
    )

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_EMAIL] == "new-parent@example.com"
    assert entry.data[CONF_PASSWORD] == "new-secret"


async def test_media_options_validate_identity_and_derive_endpoints(
    hass: HomeAssistant,
    aioclient_mock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.http_url_resolves_to_private_network",
        lambda url: True,
    )
    aioclient_mock.get(INFO_URL, json=_bridge_info())

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"next_step_id": "media"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_BRIDGE_STATUS_URL: BRIDGE_URL,
            CONF_BEARER_TOKEN: TOKEN,
            CONF_ALLOW_INSECURE_HTTP: True,
        },
    )

    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_STREAM_URL] == STREAM_URL
    assert result["data"][CONF_SNAPSHOT_URL] == f"{BRIDGE_URL}/snapshot.jpg"
    assert result["data"][CONF_ALLOW_INSECURE_HTTP] is True


@pytest.mark.parametrize(
    "bridge_url",
    ["http://bridge.test:notaport", "http://bridge.test:99999"],
)
async def test_media_options_reject_malformed_ports_without_crashing(
    hass: HomeAssistant,
    bridge_url: str,
) -> None:
    flow = CradlewiseOptionsFlow(
        MockConfigEntry(
            domain=DOMAIN,
            title="Nursery Crib",
            unique_id=CRADLE_ID,
            data=_base_entry_data(),
            version=1,
        )
    )
    flow.hass = hass

    result = await flow.async_step_media(
        {
            CONF_BRIDGE_STATUS_URL: bridge_url,
            CONF_BEARER_TOKEN: TOKEN,
            CONF_ALLOW_INSECURE_HTTP: True,
        }
    )

    assert result["errors"] == {"base": "invalid_bridge_status_url"}


async def test_media_options_reject_a_different_cradle(
    hass: HomeAssistant,
    aioclient_mock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.http_url_resolves_to_private_network",
        lambda url: True,
    )
    aioclient_mock.get(
        INFO_URL,
        json=_bridge_info("00000000-0000-4000-8000-000000000099"),
    )

    result = await flow.async_step_media(
        {
            CONF_BRIDGE_STATUS_URL: BRIDGE_URL,
            CONF_BEARER_TOKEN: TOKEN,
            CONF_ALLOW_INSECURE_HTTP: True,
        }
    )

    assert result["errors"] == {"base": "wrong_cradle"}


async def test_media_options_require_confirmation_for_private_http(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.http_url_resolves_to_private_network",
        lambda url: True,
    )

    result = await flow.async_step_media(
        {CONF_BRIDGE_STATUS_URL: BRIDGE_URL, CONF_BEARER_TOKEN: TOKEN}
    )

    assert result["errors"] == {"base": "insecure_http_requires_confirmation"}


async def test_media_options_reject_public_http_before_sending_token(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.http_url_resolves_to_private_network",
        lambda url: False,
    )

    result = await flow.async_step_media(
        {
            CONF_BRIDGE_STATUS_URL: BRIDGE_URL,
            CONF_BEARER_TOKEN: TOKEN,
            CONF_ALLOW_INSECURE_HTTP: True,
        }
    )

    assert result["errors"] == {"base": "insecure_public_http"}


async def test_registration_cleanup_removes_only_current_device_and_entry(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_base_entry_data(),
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "stored-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)
    removed: list[list[str]] = []
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.authenticate",
        lambda self: None,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.list_accounts",
        lambda self: [_account()],
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.list_user_devices",
        lambda self, account: [UserDevice(DEVICE_ID, "Pixel", "android", None)],
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.remove_user_devices",
        lambda self, account, device_ids: removed.append(device_ids) or device_ids,
    )

    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    result = await flow.async_step_remove_registration(
        {
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "",
            CONF_CONFIRM_REGISTRATION_REMOVAL: True,
        }
    )

    assert (
        result["reason"],
        removed,
        hass.config_entries.async_get_entry(entry.entry_id),
    ) == (
        "registration_removed",
        [[DEVICE_ID]],
        None,
    )


async def test_registration_cleanup_refuses_an_unknown_device(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.authenticate",
        lambda self: None,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.list_accounts",
        lambda self: [_account()],
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.CloudAccountClient.list_user_devices",
        lambda self, account: [],
    )

    with pytest.raises(RegistrationNotFoundError):
        flow._remove_registration("parent@example.com", "secret")


async def test_registration_cleanup_requires_explicit_confirmation(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    remove_registration = Mock()
    monkeypatch.setattr(flow, "_remove_registration", remove_registration)

    result = await flow.async_step_remove_registration(
        {
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "secret",
            CONF_CONFIRM_REGISTRATION_REMOVAL: False,
        }
    )

    assert (result["errors"], remove_registration.call_count) == (
        {"base": "registration_removal_not_confirmed"},
        0,
    )


async def test_invalid_client_certificate_creates_fixable_repair(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)

    async_update_client_certificate_issue(hass, entry)

    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"client_certificate_{entry.entry_id}"
    )
    assert (issue.translation_key, issue.is_fixable, issue.severity) == (
        "client_certificate_invalid",
        True,
        ir.IssueSeverity.ERROR,
    )


@pytest.mark.parametrize(
    ("expires_in", "translation_key", "severity"),
    [
        (timedelta(minutes=-1), "client_certificate_expired", ir.IssueSeverity.ERROR),
        (timedelta(days=10), "client_certificate_expiring", ir.IssueSeverity.WARNING),
    ],
)
async def test_client_certificate_date_issues_are_classified(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    expires_in: timedelta,
    translation_key: str,
    severity: ir.IssueSeverity,
) -> None:
    current = datetime(2026, 9, 3, tzinfo=timezone.utc)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (current - timedelta(days=1), current + expires_in),
    )

    async_update_client_certificate_issue(hass, entry, now=current)

    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"client_certificate_{entry.entry_id}"
    )
    assert (issue.translation_key, issue.severity) == (translation_key, severity)


async def test_healthy_client_certificate_clears_existing_repair(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = datetime(2026, 9, 3, tzinfo=timezone.utc)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)
    async_update_client_certificate_issue(hass, entry, now=current)
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (current - timedelta(days=1), current + timedelta(days=365)),
    )

    next_update = async_update_client_certificate_issue(hass, entry, now=current)

    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"client_certificate_{entry.entry_id}"
        ),
        next_update,
    ) == (
        None,
        current + timedelta(days=335),
    )


async def test_certificate_repair_boundary_timer_is_cancelable(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    next_update = datetime(2026, 10, 1, tzinfo=timezone.utc)
    cancel_timer = Mock()
    tracked_updates: list[datetime] = []
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.async_update_client_certificate_issue",
        lambda hass, entry, now=None: next_update,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.async_track_point_in_utc_time",
        lambda hass, action, point: tracked_updates.append(point) or cancel_timer,
    )

    cancel_updates = async_schedule_client_certificate_issue_updates(hass, entry)
    cancel_updates()

    assert (tracked_updates, cancel_timer.call_count) == ([next_update], 1)


async def test_certificate_repair_preserves_identity_and_previous_registration(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_base_entry_data(),
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "old-secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)
    old_entry_id = entry.entry_id
    replacement = ProvisionedCredentials(
        device_id="replacement-device",
        client_certificate="replacement certificate",
        client_private_key="replacement private key",
        group_ca_certificate="replacement group CA",
    )
    removed: list[list[str]] = []
    _mock_cloud_setup(monkeypatch)
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.provision_credentials",
        lambda self, account, **kwargs: replacement,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.list_user_devices",
        lambda self, account: [UserDevice(DEVICE_ID, "Pixel", "android", None)],
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.remove_user_devices",
        lambda self, account, device_ids: removed.append(device_ids) or device_ids,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (time_to_datetime(-60), time_to_datetime(3600)),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs._pin_credentials",
        lambda credentials, host: "server CA",
    )
    schedule_reload = Mock()
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", schedule_reload)
    flow = ClientCertificateRepairFlow(entry)
    flow.hass = hass

    result = await flow.async_step_reprovision(
        {
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "new-secret",
        }
    )

    assert (
        result["type"],
        entry.entry_id,
        entry.unique_id,
        entry.data[CONF_DEVICE_ID],
        removed,
    ) == (
        data_entry_flow.FlowResultType.CREATE_ENTRY,
        old_entry_id,
        CRADLE_ID,
        "replacement-device",
        [],
    )
    assert schedule_reload.call_count == 0


async def test_certificate_repair_rolls_back_registration_when_local_pin_fails(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    replacement = ProvisionedCredentials(
        device_id="replacement-device",
        client_certificate="replacement certificate",
        client_private_key="replacement private key",
        group_ca_certificate="replacement group CA",
    )
    removed: list[list[str]] = []
    _mock_cloud_setup(monkeypatch)
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.provision_credentials",
        lambda self, account, **kwargs: replacement,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.remove_user_devices",
        lambda self, account, device_ids: removed.append(device_ids) or device_ids,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (time_to_datetime(-60), time_to_datetime(3600)),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs._pin_credentials",
        Mock(side_effect=BrokerCertificateError("offline")),
    )
    flow = ClientCertificateRepairFlow(entry)
    flow.hass = hass

    result = await flow.async_step_reprovision(
        {
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "secret",
        }
    )

    assert (result["errors"], removed, entry.data[CONF_DEVICE_ID]) == (
        {"base": "cannot_connect_local"},
        [["replacement-device"]],
        DEVICE_ID,
    )


@pytest.mark.parametrize("kind", ["setup", "repair"])
async def test_cancelled_provisioning_removes_only_new_registration(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    account = CradleAccount(42, CRADLE_ID, "Synthetic crib")
    credentials = ProvisionedCredentials("new-device", "cert", "key", "CA")
    started = threading.Event()
    finish = threading.Event()
    cloud = Mock()
    cloud.list_accounts.return_value = [account]
    cloud.remove_user_devices.side_effect = lambda account, ids: ids

    def provision(*args, **kwargs):
        started.set()
        if not finish.wait(5):
            raise RuntimeError("test did not release provisioner")
        return credentials

    cloud.provision_credentials.side_effect = provision
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            **_base_entry_data(),
            CONF_CONNECTION_MODE: CONNECTION_MODE_CLOUD,
        },
    )
    entry.add_to_hass(hass)
    if kind == "setup":
        flow = CradlewiseConfigFlow()
        flow.context = {"source": "user"}
        flow.hass = hass
        flow._cloud = cloud
        flow._mode = CONNECTION_MODE_CLOUD
        operation = flow._async_create_account_entry(account)
    else:
        monkeypatch.setattr(
            "custom_components.cradlewise.repairs.CloudAccountClient",
            Mock(return_value=cloud),
        )
        monkeypatch.setattr(
            "custom_components.cradlewise.repairs.client_certificate_validity",
            lambda pem: (time_to_datetime(-60), time_to_datetime(3600)),
        )
        flow = ClientCertificateRepairFlow(entry)
        flow.hass = hass
        operation = flow.async_step_reprovision(
            {CONF_EMAIL: "parent@example.com", CONF_PASSWORD: "secret"}
        )
    task = asyncio.create_task(operation)
    try:
        did_start = await asyncio.to_thread(started.wait, 2)
        if task.done():
            await task
        assert did_start
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (
        cloud.remove_user_devices.call_args.args[1],
        entry.data[CONF_DEVICE_ID],
    ) == (["new-device"], DEVICE_ID)


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_repair_rolls_back_authentication_failure_after_provisioning(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, cleanup_fails: bool
) -> None:
    cloud = Mock()
    account = CradleAccount(42, CRADLE_ID, "Synthetic crib")
    cloud.list_accounts.return_value = [account]
    cloud.provision_credentials.return_value = ProvisionedCredentials(
        "new-device", "cert", "key", "CA"
    )
    cloud.remove_user_devices.return_value = ["new-device"]
    if cleanup_fails:
        cloud.remove_user_devices.side_effect = CloudAuthenticationError(
            "cleanup rejected"
        )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient",
        Mock(return_value=cloud),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (time_to_datetime(-60), time_to_datetime(3600)),
    )
    flow = ClientCertificateRepairFlow(
        MockConfigEntry(domain=DOMAIN, data=_base_entry_data())
    )
    flow.hass = hass
    monkeypatch.setattr(
        flow,
        "_pin_local_credentials",
        Mock(side_effect=CloudAuthenticationError("expired session")),
    )
    result = await flow.async_step_reprovision(
        {CONF_EMAIL: "parent@example.com", CONF_PASSWORD: "secret"}
    )
    assert (result["errors"], cloud.remove_user_devices.call_args.args[1]) == (
        {"base": "registration_cleanup_failed" if cleanup_fails else "invalid_auth"},
        ["new-device"],
    )


async def test_native_recording_caps_lookback_to_available_segment_durations(
    hass: HomeAssistant,
) -> None:
    from collections import deque

    from homeassistant.components.stream import Stream
    from homeassistant.components.stream.const import MAX_SEGMENTS
    from homeassistant.components.stream.recorder import RecorderOutput

    segments = deque(
        (SimpleNamespace(duration=6.0) for _ in range(20)), maxlen=MAX_SEGMENTS
    )
    hls = SimpleNamespace(
        target_duration=6.0, recv=AsyncMock(), get_segments=lambda: segments
    )
    recorder = Mock(spec=RecorderOutput)
    recorder.async_record = AsyncMock()
    stream = SimpleNamespace(
        hass=hass,
        outputs=lambda: {"hls": hls},
        add_provider=Mock(return_value=recorder),
        start=AsyncMock(),
        _logger=Mock(),
    )
    hass.config.allowlist_external_dirs.add("/media")
    await Stream.async_record(stream, "/media/test.mp4", duration=15, lookback=120)
    actual_lookback = sum(
        segment.duration for segment in recorder.prepend.call_args.args[0]
    )
    assert actual_lookback == (MAX_SEGMENTS - 1) * 6.0 < 120


async def test_setup_with_media_creates_only_focused_entity_surface(
    hass: HomeAssistant,
    aioclient_mock: Any,
) -> None:
    aioclient_mock.get(STATE_URL, json=_bridge_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_bridge_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entries = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    enabled = sum(item.disabled_by is None for item in entries)
    disabled = sum(
        item.disabled_by is er.RegistryEntryDisabler.INTEGRATION for item in entries
    )
    assert entry.state is ConfigEntryState.LOADED
    assert (enabled, disabled, len(entries)) == (29, 2, 31)
    assert any(item.domain == "camera" for item in entries)


async def test_setup_without_media_creates_no_camera(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_start(self: CradlewiseCoordinator) -> None:
        return None

    async def direct_snapshot(self: CradlewiseCoordinator) -> dict[str, Any]:
        self._ingest_bridge(_bridge_payload())
        return self._snapshot()

    monkeypatch.setattr(CradlewiseCoordinator, "async_start", no_start)
    monkeypatch.setattr(CradlewiseCoordinator, "_async_update_data", direct_snapshot)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entries = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entries) == 30
    assert all(item.domain != "camera" for item in entries)
    assert entry.runtime_data.platforms == BASE_PLATFORMS
    assert Platform.CAMERA not in entry.runtime_data.platforms


async def test_connectivity_reports_off_during_failure_and_on_after_recovery(
    hass: HomeAssistant,
    aioclient_mock: Any,
) -> None:
    aioclient_mock.get(STATE_URL, json=_bridge_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_bridge_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    connectivity = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{CRADLE_ID}_bridge_healthy"
    )
    occupancy = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{CRADLE_ID}_baby_present"
    )
    coordinator = entry.runtime_data.coordinator
    assert hass.states.get(connectivity).state == "on"

    coordinator.async_set_update_error(ConnectionError("companion disconnected"))
    await hass.async_block_till_done()
    assert (
        hass.states.get(connectivity).state,
        hass.states.get(occupancy).state,
    ) == ("off", "unavailable")

    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()
    assert (
        hass.states.get(connectivity).state,
        hass.states.get(occupancy).state,
    ) == ("on", "off")


async def test_camera_quotes_rtsp_url_for_ffmpeg(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_bridge_entry_data(),
            CONF_STREAM_URL: "rtsp://reader:p@ss@bridge.test:8560/cradlewise?x=one&y=two",
        },
        version=1,
    )
    camera = CradlewiseBridgeCamera(entry, CradlewiseCoordinator(hass, entry))

    assert camera._ffmpeg_input() == (
        "-rtsp_transport tcp -i "
        "'rtsp://reader:p@ss@bridge.test:8560/cradlewise?x=one&y=two'"
    )


async def test_diagnostics_redact_all_credentials(
    hass: HomeAssistant,
    aioclient_mock: Any,
) -> None:
    aioclient_mock.get(STATE_URL, json=_bridge_payload())
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data={
            **_bridge_entry_data(),
            CONF_EMAIL: "parent@example.com",
            CONF_PASSWORD: "secret",
        },
        version=1,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    serialized = str(diagnostics)
    assert "secret" not in serialized
    assert CLIENT_SECRET not in serialized
    assert "parent@example.com" not in serialized
    assert "client private key" not in serialized
    assert "192.0.2.10" not in serialized
    assert CONF_BABY_ID not in diagnostics["config_entry"]
    assert diagnostics["coordinator"]["active_provider"] == "local"
    assert "error" not in diagnostics["coordinator"]["providers"]["local"]


async def test_diagnostics_report_an_unloaded_entry(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_base_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["coordinator"] == {
        "loaded": False,
        "last_update_success": False,
        "command_available": False,
        "active_provider": None,
        "providers": {},
    }


async def test_unload_stops_provider_clients(
    hass: HomeAssistant,
    aioclient_mock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aioclient_mock.get(STATE_URL, json=_bridge_payload())
    stop = AsyncMock()
    monkeypatch.setattr(CradlewiseCoordinator, "async_stop", stop)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Nursery Crib",
        unique_id=CRADLE_ID,
        data=_bridge_entry_data(),
        version=1,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert stop.await_count == 1


async def test_diagnostics_export_only_operational_configuration(hass):
    sensitive = "PRIVATE_CHILD_CRIB_AND_ACCOUNT_SENTINEL"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=sensitive,
        unique_id=sensitive,
        data={
            **dict.fromkeys(_base_entry_data(), sensitive),
            CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC,
            "future_profile_field": {"child": sensitive},
        },
        options={CONF_BRIDGE_STATUS_URL: sensitive, "future_option": sensitive},
    )
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["config_entry"] == {
        CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC
    }
    assert sensitive not in str(diagnostics)


async def test_diagnostics_do_not_copy_unexpected_text_or_provider_keys(hass):
    sensitive = "PRIVATE_CHILD_CRIB_SENTINEL"
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_BRIDGE_VERSION: sensitive})
    metadata = dict.fromkeys(
        ("connected", "updated_at", "age_seconds", "stale", "error"), sensitive
    )
    entry.runtime_data = SimpleNamespace(
        coordinator=SimpleNamespace(
            last_update_success=True,
            command_available=False,
            data={
                "providers": {
                    "active": sensitive,
                    "sources": {sensitive: metadata, "local": metadata},
                },
                "bridge": dict.fromkeys(
                    ("healthy", "uptime_seconds", "reconnect_attempts"), sensitive
                ),
                "device_state": dict.fromkeys(
                    ("source", "updated_at", "age_seconds", "software_version"),
                    sensitive,
                ),
                "webrtc": {
                    "connection_state": sensitive,
                    "ice_connection_state": sensitive,
                },
            },
        )
    )

    assert sensitive not in str(await async_get_config_entry_diagnostics(hass, entry))


@pytest.mark.parametrize(
    "origin,expected_token",
    [
        ("https://old-bridge.example/state", TOKEN),
        ("https://old-bridge.example:443/info", TOKEN),
        ("https://new-bridge.example", ""),
        ("https://old-bridge.example:8443", ""),
        ("http://old-bridge.example", ""),
    ],
)
async def test_media_options_reuse_a_blank_token_only_on_the_same_origin(
    hass, monkeypatch, origin, expected_token
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_CRADLE_ID: CRADLE_ID},
        options={
            CONF_BRIDGE_STATUS_URL: "https://old-bridge.example",
            CONF_BEARER_TOKEN: TOKEN,
        },
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    fetch = AsyncMock(return_value=(None, "cannot_connect"))
    monkeypatch.setattr(flow, "_async_media_data", fetch)
    monkeypatch.setattr(
        "custom_components.cradlewise.config_flow.http_url_resolves_to_private_network",
        lambda url: True,
    )

    await flow.async_step_media(
        {CONF_BRIDGE_STATUS_URL: origin, CONF_ALLOW_INSECURE_HTTP: True}
    )

    assert fetch.await_args.args[1] == expected_token


async def test_media_options_use_an_explicit_token_for_a_new_origin(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_CRADLE_ID: CRADLE_ID},
        options={
            CONF_BRIDGE_STATUS_URL: "https://old-bridge.example",
            CONF_BEARER_TOKEN: TOKEN,
        },
    )
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    fetch = AsyncMock(return_value=(None, "cannot_connect"))
    monkeypatch.setattr(flow, "_async_media_data", fetch)

    await flow.async_step_media(
        {
            CONF_BRIDGE_STATUS_URL: "https://new-bridge.example",
            CONF_BEARER_TOKEN: "new-token",
        }
    )

    assert fetch.await_args.args[1] == "new-token"


@pytest.mark.parametrize(
    "step", ["account_automatic", "account_local", "account_cloud"]
)
@pytest.mark.parametrize(
    "credentials",
    [
        {CONF_EMAIL: "   ", CONF_PASSWORD: "test"},
        {CONF_EMAIL: "parent@example.com", CONF_PASSWORD: ""},
    ],
)
async def test_account_flow_validates_blank_credentials(hass, step, credentials):
    flow = CradlewiseConfigFlow()
    flow.hass = hass

    result = await getattr(flow, f"async_step_{step}")(credentials)

    assert result["errors"] == {"base": "invalid_auth"}


async def test_existing_account_validation_handles_blank_credentials(hass):
    flow = CradlewiseConfigFlow()
    flow.hass = hass

    assert await flow._async_validate_existing_account(" ", "test", CRADLE_ID) == (
        None,
        "invalid_auth",
    )


@pytest.mark.parametrize(
    "failure", [RuntimeError("forwarding failed"), asyncio.CancelledError()]
)
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_failed_platform_setup_always_stops_providers_and_preserves_cause(
    hass, monkeypatch, failure, cleanup_fails
):
    entry = MockConfigEntry(domain=DOMAIN, data=_base_entry_data(), version=1)
    entry.add_to_hass(hass)
    stop = AsyncMock(side_effect=RuntimeError("stop failed") if cleanup_fails else None)
    unload = AsyncMock(
        side_effect=RuntimeError("unload failed") if cleanup_fails else None
    )
    monkeypatch.setattr(CradlewiseCoordinator, "async_start", AsyncMock())
    monkeypatch.setattr(
        CradlewiseCoordinator, "async_config_entry_first_refresh", AsyncMock()
    )
    monkeypatch.setattr(CradlewiseCoordinator, "async_stop", stop)
    monkeypatch.setattr(
        hass.config_entries,
        "async_forward_entry_setups",
        AsyncMock(side_effect=failure),
    )
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload)

    with pytest.raises(type(failure)) as raised:
        await async_setup_entry(hass, entry)

    assert raised.value is failure
    assert stop.await_count == unload.await_count == 1


@pytest.mark.parametrize(
    "failure", [RuntimeError("forwarding failed"), asyncio.CancelledError()]
)
@pytest.mark.parametrize("provider_stop_fails", [False, True])
async def test_failed_platform_setup_removes_real_runtime_credentials(
    hass, monkeypatch, failure, provider_stop_fails
):
    entry = MockConfigEntry(domain=DOMAIN, data=_base_entry_data(), version=1)
    entry.add_to_hass(hass)
    provider = SimpleNamespace(
        async_start=AsyncMock(),
        async_stop=AsyncMock(
            side_effect=RuntimeError("disconnect failed")
            if provider_stop_fails
            else None
        ),
    )
    credential_files = []

    def create_client(self, host, credentials):
        credential_files.append(credentials.client_key_path)
        assert credentials.client_key_path.is_file()
        return provider

    monkeypatch.setattr(CradlewiseCoordinator, "_create_local_client", create_client)
    monkeypatch.setattr(
        CradlewiseCoordinator, "async_config_entry_first_refresh", AsyncMock()
    )
    monkeypatch.setattr(
        hass.config_entries,
        "async_forward_entry_setups",
        AsyncMock(side_effect=failure),
    )
    monkeypatch.setattr(
        hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)
    )

    with pytest.raises(type(failure)) as raised:
        await async_setup_entry(hass, entry)

    assert raised.value is failure
    assert provider.async_start.await_count == provider.async_stop.await_count == 1
    assert len(credential_files) == 1 and not credential_files[0].parent.exists()


async def test_repair_rejects_a_changed_server_ca_and_rolls_back(hass, monkeypatch):
    entry = MockConfigEntry(domain=DOMAIN, title="Nursery", data=_base_entry_data())
    entry.add_to_hass(hass)
    _mock_cloud_setup(monkeypatch)
    replacement = ProvisionedCredentials("new-device", "cert", "key", "group")
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.provision_credentials",
        Mock(return_value=replacement),
    )
    removed = Mock(return_value=["new-device"])
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient.remove_user_devices",
        removed,
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (time_to_datetime(-60), time_to_datetime(3600)),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs._pin_credentials",
        lambda credentials, host: "different CA",
    )
    flow = ClientCertificateRepairFlow(entry)
    flow.hass = hass
    result = await flow.async_step_reprovision(
        {CONF_EMAIL: "parent@example.com", CONF_PASSWORD: "secret"}
    )
    assert (
        result["errors"],
        entry.data[CONF_SERVER_CA_CERTIFICATE],
        removed.call_args.args[-1],
    ) == ({"base": "broker_ca_changed"}, "server CA", ["new-device"])


@pytest.mark.parametrize("reachable", [True, False])
@pytest.mark.parametrize("has_host", [True, False])
async def test_automatic_repair_without_lan_checks_new_cloud_identity(
    hass, monkeypatch, reachable, has_host
):
    data = {**_base_entry_data(), CONF_CONNECTION_MODE: CONNECTION_MODE_AUTOMATIC}
    if has_host:
        monkeypatch.setattr(
            "custom_components.cradlewise.repairs._pin_credentials",
            Mock(side_effect=BrokerUnreachableError("offline")),
        )
    else:
        del data[CONF_LOCAL_HOST]
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    cloud = Mock()
    cloud.list_accounts.return_value = [_account()]
    cloud.provision_credentials.return_value = ProvisionedCredentials(
        "new-device", "cert", "key", "group"
    )
    cloud.remove_user_devices.return_value = ["new-device"]
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.CloudAccountClient",
        Mock(return_value=cloud),
    )
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.client_certificate_validity",
        lambda pem: (time_to_datetime(-60), time_to_datetime(3600)),
    )
    remote = Mock()
    remote.async_start = AsyncMock(side_effect=None if reachable else TimeoutError())
    remote.async_stop = AsyncMock()
    factory = Mock(return_value=remote)
    monkeypatch.setattr(
        "custom_components.cradlewise.repairs.RemoteCradleClient", factory
    )
    flow = ClientCertificateRepairFlow(entry)
    flow.hass = hass
    result = await flow.async_step_reprovision(
        {CONF_EMAIL: "parent@example.com", CONF_PASSWORD: "secret"}
    )

    assert factory.call_args.kwargs["credentials"].device_id == "new-device"
    remote.async_start.assert_awaited_once()
    remote.async_stop.assert_awaited_once()
    assert entry.data[CONF_SERVER_CA_CERTIFICATE] == "server CA"
    if reachable:
        assert entry.data[CONF_DEVICE_ID] == "new-device"
        cloud.remove_user_devices.assert_not_called()
    else:
        assert result["errors"] == {"base": "cannot_connect"}
        assert entry.data[CONF_DEVICE_ID] == DEVICE_ID
        cloud.remove_user_devices.assert_called_once_with(_account(), ["new-device"])


@pytest.mark.parametrize(("token", "controls"), [("", True), (TOKEN, False)])
async def test_read_only_companion_does_not_offer_controls(
    hass, aioclient_mock, token, controls
):
    entry = MockConfigEntry(domain=DOMAIN, data=_base_entry_data())
    info = _bridge_info()
    info["capabilities"]["controls"] = controls
    aioclient_mock.get(INFO_URL, json=info)
    flow = CradlewiseOptionsFlow(entry)
    flow.hass = hass
    options, error = await flow._async_media_data(BRIDGE_URL, token)
    assert error is None
    configured = MockConfigEntry(
        domain=DOMAIN, data=_base_entry_data(), options=options
    )
    coordinator = CradlewiseCoordinator(hass, configured)
    coordinator._ingest_bridge(_bridge_payload())
    assert not coordinator.command_available
