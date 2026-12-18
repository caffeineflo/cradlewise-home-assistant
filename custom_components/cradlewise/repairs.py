"""Repairs for Cradlewise client certificate problems."""

from __future__ import annotations

import asyncio
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import voluptuous as vol
from cradlewise_client.certificates import (
    BrokerCertificateError,
    BrokerUnreachableError,
    ClientCertificateError,
    client_certificate_validity,
    materialize_credentials,
)
from cradlewise_client.cloud import (
    CloudAccountClient,
    CloudApiError,
    CloudAuthenticationError,
    CradleAccount,
    ProvisionedCredentials,
)
from cradlewise_client.local import LocalConnectionError
from cradlewise_client.remote import REMOTE_MQTT_ENDPOINT, RemoteCradleClient
from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import selector
from homeassistant.helpers.event import async_track_point_in_utc_time

from .config_flow import _credential_data, _pin_credentials
from .const import (
    CLIENT_CERTIFICATE_ISSUE_PREFIX,
    CLIENT_CERTIFICATE_WARNING_DAYS,
    CONF_CLIENT_CERTIFICATE,
    CONF_CONNECTION_MODE,
    CONF_CRADLE_ID,
    CONF_DEVICE_ID,
    CONF_LOCAL_HOST,
    CONF_SERVER_CA_CERTIFICATE,
    CONNECTION_MODE_AUTOMATIC,
    CONNECTION_MODE_CLOUD,
    CONNECTION_MODE_LOCAL,
    DOMAIN,
)
from .provisioning import async_registration_job


def _issue_id(entry: ConfigEntry) -> str:
    return f"{CLIENT_CERTIFICATE_ISSUE_PREFIX}_{entry.entry_id}"


def async_update_client_certificate_issue(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    now: datetime | None = None,
) -> datetime | None:
    """Create, update, or clear the client certificate repair issue."""
    current = now or datetime.now(timezone.utc)
    certificate_pem = entry.data.get(CONF_CLIENT_CERTIFICATE)
    translation_key: str | None = None
    placeholders: dict[str, str] | None = None
    next_update: datetime | None = None
    try:
        if not isinstance(certificate_pem, str):
            raise ClientCertificateError("client certificate is missing")
        not_before, not_after = client_certificate_validity(certificate_pem)
    except ClientCertificateError:
        translation_key = "client_certificate_invalid"
    else:
        placeholders = {"expires_at": not_after.isoformat()}
        if current < not_before:
            translation_key = "client_certificate_invalid"
            placeholders = None
            next_update = not_before
        elif current >= not_after:
            translation_key = "client_certificate_expired"
        elif current >= not_after - timedelta(days=CLIENT_CERTIFICATE_WARNING_DAYS):
            translation_key = "client_certificate_expiring"
            next_update = not_after
        else:
            next_update = not_after - timedelta(days=CLIENT_CERTIFICATE_WARNING_DAYS)

    issue_id = _issue_id(entry)
    if translation_key is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    else:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            data={"entry_id": entry.entry_id},
            is_fixable=True,
            severity=(
                ir.IssueSeverity.WARNING
                if translation_key == "client_certificate_expiring"
                else ir.IssueSeverity.ERROR
            ),
            translation_key=translation_key,
            translation_placeholders=placeholders,
        )
    return next_update


def async_schedule_client_certificate_issue_updates(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> CALLBACK_TYPE:
    """Update certificate repairs at each validity boundary."""
    cancel_scheduled_update: CALLBACK_TYPE | None = None

    @callback
    def update_issue(now: datetime | None = None) -> None:
        nonlocal cancel_scheduled_update
        next_update = async_update_client_certificate_issue(hass, entry, now=now)
        cancel_scheduled_update = (
            async_track_point_in_utc_time(hass, update_issue, next_update)
            if next_update is not None
            else None
        )

    @callback
    def cancel_updates() -> None:
        nonlocal cancel_scheduled_update
        if cancel_scheduled_update is not None:
            cancel_scheduled_update()
            cancel_scheduled_update = None

    update_issue()
    return cancel_updates


def _repair_schema(email: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_EMAIL, default=email): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
            ),
            vol.Optional(CONF_PASSWORD): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
        }
    )


class ClientCertificateRepairFlow(RepairsFlow):
    """Reprovision certificate material without replacing HA device identity."""

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> RepairsFlowResult:
        """Start certificate reprovisioning."""
        return await self.async_step_reprovision()

    async def async_step_reprovision(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> RepairsFlowResult:
        """Validate replacement credentials and retain the previous registration."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input.get(CONF_EMAIL, "")).strip()
            password = str(user_input.get(CONF_PASSWORD, ""))
            if not password:
                password = str(self._entry.data.get(CONF_PASSWORD, ""))
            if not email or not password:
                errors["base"] = "invalid_auth"
            else:
                try:
                    credentials, server_ca = await async_registration_job(
                        self.hass,
                        self.hass.async_add_executor_job(
                            self._reprovision, email, password
                        ),
                        lambda result: self._rollback_cancelled_repair(
                            email, password, result[0]
                        ),
                    )
                except RegistrationCleanupError:
                    errors["base"] = "registration_cleanup_failed"
                except CloudAuthenticationError:
                    errors["base"] = "invalid_auth"
                except WrongCradleError:
                    errors["base"] = "wrong_cradle"
                except BrokerCAChangedError:
                    errors["base"] = "broker_ca_changed"
                except BrokerCertificateError:
                    errors["base"] = "cannot_connect_local"
                except ClientCertificateError:
                    errors["base"] = "invalid_certificate"
                except CloudApiError:
                    errors["base"] = "cannot_connect"
                else:
                    data = {**self._entry.data, **_credential_data(credentials)}
                    if server_ca is not None:
                        data[CONF_SERVER_CA_CERTIFICATE] = server_ca
                    if data[CONF_CONNECTION_MODE] == CONNECTION_MODE_LOCAL:
                        data.pop(CONF_EMAIL, None)
                        data.pop(CONF_PASSWORD, None)
                    else:
                        data[CONF_EMAIL] = email
                        data[CONF_PASSWORD] = password
                    self.hass.config_entries.async_update_entry(
                        self._entry,
                        data=data,
                    )
                    ir.async_delete_issue(
                        self.hass,
                        DOMAIN,
                        _issue_id(self._entry),
                    )
                    return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="reprovision",
            data_schema=self.add_suggested_values_to_schema(
                _repair_schema(str(self._entry.data.get(CONF_EMAIL, ""))),
                {CONF_EMAIL: self._entry.data.get(CONF_EMAIL, "")},
            ),
            errors=errors,
        )

    def _reprovision(
        self,
        email: str,
        password: str,
    ) -> tuple[ProvisionedCredentials, str | None]:
        cloud = CloudAccountClient(email=email, password=password)
        cloud.authenticate()
        accounts = cloud.list_accounts()
        account = next(
            (
                account
                for account in accounts
                if account.cradle_id == self._entry.data[CONF_CRADLE_ID]
            ),
            None,
        )
        if account is None:
            raise WrongCradleError("account does not contain this crib")

        credentials = cloud.provision_credentials(
            account,
            timezone=self.hass.config.time_zone,
            country=self.hass.config.country or "US",
        )
        if credentials.device_id == self._entry.data.get(CONF_DEVICE_ID):
            raise CloudApiError("repair did not return a new device identity")
        try:
            not_before, not_after = client_certificate_validity(
                credentials.client_certificate
            )
            current = datetime.now(timezone.utc)
            if not not_before <= current < not_after:
                raise ClientCertificateError(
                    "new client certificate is not currently valid"
                )
            try:
                server_ca = self._pin_local_credentials(credentials)
            except BrokerUnreachableError:
                if self._entry.data[CONF_CONNECTION_MODE] != CONNECTION_MODE_AUTOMATIC:
                    raise
                self._verify_cloud_credentials(credentials)
                server_ca = None
        except Exception as exc:
            self._rollback_registration(cloud, account, credentials.device_id, exc)
            raise
        return credentials, server_ca

    def _pin_local_credentials(
        self,
        credentials: ProvisionedCredentials,
    ) -> str | None:
        if self._entry.data[CONF_CONNECTION_MODE] == CONNECTION_MODE_CLOUD:
            return None
        host = str(self._entry.data.get(CONF_LOCAL_HOST, "")).strip()
        if not host:
            raise BrokerUnreachableError("local crib address is missing")
        server_ca = _pin_credentials(credentials, host)
        pinned = self._entry.data.get(CONF_SERVER_CA_CERTIFICATE)
        if pinned and pinned != server_ca:
            raise BrokerCAChangedError("local broker CA changed during repair")
        return server_ca

    def _verify_cloud_credentials(self, credentials: ProvisionedCredentials) -> None:
        """Verify the replacement registration in the repair executor."""

        async def check(client: RemoteCradleClient) -> None:
            try:
                await client.async_start()
            finally:
                await client.async_stop()

        with tempfile.TemporaryDirectory(prefix="cradlewise-repair-") as directory:
            client = RemoteCradleClient(
                host=REMOTE_MQTT_ENDPOINT,
                cradle_id=self._entry.data[CONF_CRADLE_ID],
                credentials=materialize_credentials(Path(directory), credentials),
                update_callback=lambda update: None,
                connection_callback=lambda connected: None,
            )
            try:
                asyncio.run(check(client))
            except (LocalConnectionError, OSError) as exc:
                raise CloudApiError("replacement cloud MQTT validation failed") from exc

    def _rollback_cancelled_repair(
        self,
        email: str,
        password: str,
        credentials: ProvisionedCredentials,
    ) -> None:
        cloud = CloudAccountClient(email=email, password=password)
        account = next(
            account
            for account in cloud.list_accounts()
            if account.cradle_id == self._entry.data[CONF_CRADLE_ID]
        )
        self._rollback_registration(
            cloud,
            account,
            credentials.device_id,
            RuntimeError("certificate repair was cancelled"),
        )

    @staticmethod
    def _rollback_registration(
        cloud: CloudAccountClient,
        account: CradleAccount,
        device_id: str,
        original_error: Exception,
    ) -> None:
        try:
            removed = cloud.remove_user_devices(account, [device_id])
        except (CloudApiError, CloudAuthenticationError, OSError) as exc:
            raise RegistrationCleanupError(
                "certificate repair failed and its new registration "
                "could not be removed"
            ) from exc
        if removed != [device_id]:
            raise RegistrationCleanupError(
                "certificate repair failed and its new registration could not be "
                "removed"
            ) from original_error


class BrokerCAChangedError(BrokerCertificateError):
    """Repair cannot grant trust to a different broker CA."""


class RegistrationCleanupError(CloudApiError):
    """The replacement failed and its cloud registration still needs cleanup."""


class WrongCradleError(CloudApiError):
    """Raised when repair credentials do not contain the configured crib."""


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create a client certificate repair flow."""
    if (
        issue_id.startswith(f"{CLIENT_CERTIFICATE_ISSUE_PREFIX}_")
        and data is not None
        and isinstance(entry_id := data.get("entry_id"), str)
        and (entry := hass.config_entries.async_get_entry(entry_id)) is not None
    ):
        return ClientCertificateRepairFlow(entry)
    return ConfirmRepairFlow()
