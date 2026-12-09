"""Config flow for ELWA myPV integration."""

from collections.abc import Mapping
import logging
from typing import Any, NamedTuple

import probatio

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .connection import MyPVAuthenticationError, MyPVConnectionError, create_connection
from .const import CONF_HOSTS, CONF_SERIALS, DEV_IP, DOMAIN
from .discovery import async_discover_mypv_devices

_LOGGER = logging.getLogger(__name__)


@callback
def mypv_entries(hass: HomeAssistant) -> list[str]:
    """Return the hosts of all entries of the domain."""
    return [
        host
        for entry in hass.config_entries.async_entries(DOMAIN)
        for host in entry.data.get(CONF_HOSTS, [])
    ]


@callback
def known_host(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, serial: str
) -> str | None:
    """Return the host the entry stores for this serial number, if it has it."""
    if (host := entry.data.get(CONF_SERIALS, {}).get(serial)) is not None:
        return str(host)
    hosts: list[str] = entry.data.get(CONF_HOSTS, [])
    if not hosts:
        return None
    if entry.unique_id == serial:
        return hosts[0]
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, serial)})
    if device is not None and entry.entry_id in device.config_entries:
        # Without a stored map only a single-host entry tells which host it was.
        return hosts[0] if len(hosts) == 1 else None
    return None


def moved_data(
    data: Mapping[str, Any], serial: str, old: str, new: str
) -> dict[str, Any]:
    """Return entry data with the device ``serial`` moved from ``old`` to ``new``."""
    hosts = [new if host == old else host for host in data.get(CONF_HOSTS, [])]
    return {
        **data,
        DEV_IP: new if data.get(DEV_IP) == old else data.get(DEV_IP),
        CONF_HOSTS: hosts,
        CONF_SERIALS: {**data.get(CONF_SERIALS, {}), serial: new},
    }


class _Probe(NamedTuple):
    """Result of probing a host."""

    reachable: bool
    hosts: list[str]
    name: str
    auth_required: bool
    serial: str | None


class MpvConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """ELWA myPV config flow."""

    VERSION = 1
    # 1.2: the unique id is the serial number of the first host.
    MINOR_VERSION = 2
    CONNECTION_CLASS = config_entries.CONN_CLASS_LOCAL_POLL

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._errors: dict[str, str] = {}
        self._discovered_devices: dict[str, str] = {}
        self._discovery_ip: str | None = None
        self._discovery_name: str | None = None
        # State carried into the password step when the device needs auth.
        self._pending_ip: str | None = None
        self._pending_hosts: list[str] = []
        self._pending_title: str = ""
        self._pending_name: str | None = None
        self._pending_serial: str | None = None

    def _all_hosts_in_configuration_exist(self, ip_list: list[str]) -> bool:
        """Return True if all hosts found already exist in configuration."""
        return all(ip in mypv_entries(self.hass) for ip in ip_list)

    async def _check_host(self, dev_ip: str) -> _Probe:
        """Check a myPV device and detect its transport.

        HTTPS is tried first. A working HTTPS connection means new firmware, and
        new firmware always has a login password (it cannot be removed, only
        changed): the integration's initial login opens the device's grace
        window so reads and writes work afterwards, so a password is always
        required (``auth_required`` True). Plain HTTP means old firmware without
        authentication (no password). ``sec_level`` is not needed here -- it is
        read at runtime, after the login, from ``setup.jsn``.
        """
        https = create_connection(dev_ip, None, use_https=True)
        if await self._try_open(https):
            probe = _Probe(
                True, [dev_ip], self._device_name(https), True, self._serial(https)
            )
            await https.close()
            return probe
        await https.close()

        # No HTTPS server: old firmware. Use plain HTTP for the whole exchange.
        http = create_connection(dev_ip, None)
        if await self._try_open(http):
            probe = _Probe(
                True, [dev_ip], self._device_name(http), False, self._serial(http)
            )
            await http.close()
            return probe
        await http.close()

        return _Probe(False, [], "myPV", False, None)

    @staticmethod
    async def _try_open(connection: Any) -> bool:
        """Open a probe connection, treating any failure as unreachable."""
        try:
            return await connection.open()
        except MyPVAuthenticationError, MyPVConnectionError:
            return False

    @staticmethod
    def _device_name(connection: Any) -> str:
        """Return the device name from a probed connection."""
        dev = connection.mypv_dev
        return str(dev.get("device", "myPV")) if dev else "myPV"

    @staticmethod
    def _serial(connection: Any) -> str | None:
        """Return the serial number from a probed connection."""
        dev = connection.mypv_dev
        return str(dev["sn"]) if dev and dev.get("sn") else None

    async def _verify_password(self, dev_ip: str, password: str) -> tuple[bool, str]:
        """Verify a password against the device. Returns ``(ok, device_name)``."""
        connection = create_connection(dev_ip, password)
        try:
            opened = await connection.open()
        except MyPVAuthenticationError:
            await connection.close()
            return False, "myPV"
        device_name = "myPV"
        if opened and connection.mypv_dev:
            device_name = str(connection.mypv_dev.get("device", "myPV"))
        await connection.close()
        return opened, device_name

    def _entry_data(self, password: str | None = None) -> dict[str, Any]:
        """Build the config entry data for the pending device."""
        data: dict[str, Any] = {
            DEV_IP: self._pending_ip,
            CONF_HOSTS: self._pending_hosts,
        }
        if self._pending_serial:
            data[CONF_SERIALS] = {self._pending_serial: self._pending_ip}
        if password:
            data[CONF_PASSWORD] = password
        return data

    async def _create_or_auth(
        self,
        dev_ip: str,
        hosts: list[str],
        title: str,
        name: str,
        auth_required: bool,
        serial: str | None,
    ) -> config_entries.ConfigFlowResult:
        """Create the entry, or route to the password step if auth is needed."""
        self._pending_serial = serial
        self._pending_ip = dev_ip
        self._pending_hosts = hosts
        self._pending_title = title
        self._pending_name = name
        if auth_required:
            return await self.async_step_password()
        return self.async_create_entry(title=title, data=self._entry_data())

    @callback
    def _abort_if_known(self, serial: str | None, dev_ip: str) -> None:
        """Abort for a configured device, storing its new address if it moved."""
        for entry in self._async_current_entries(include_ignore=False):
            old = known_host(self.hass, entry, serial) if serial else None
            if serial and old is not None and old != dev_ip:
                _LOGGER.info("myPV %s moved from %s to %s", serial, old, dev_ip)
                self.hass.config_entries.async_update_entry(
                    entry, data=moved_data(entry.data, serial, old, dev_ip)
                )
                if entry.state in (
                    config_entries.ConfigEntryState.LOADED,
                    config_entries.ConfigEntryState.SETUP_RETRY,
                ):
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
            if old is not None or dev_ip in entry.data.get(CONF_HOSTS, []):
                raise AbortFlow("already_configured")
        # Catches an ignored device.
        self._abort_if_unique_id_configured()

    async def _async_step_discovered(
        self, dev_ip: str, display_name: str | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle a device found by DHCP, zeroconf or the UDP scan."""
        probe = await self._check_host(dev_ip)
        if not probe.reachable:
            return self.async_abort(reason="cannot_connect")

        if probe.serial is not None:
            await self.async_set_unique_id(probe.serial)
        self._abort_if_known(probe.serial, dev_ip)

        name = display_name or probe.name
        self._discovery_ip = dev_ip
        self._discovery_name = name
        self._pending_serial = probe.serial
        self.context["title_placeholders"] = {"name": f"{name} ({dev_ip})"}

        return await self.async_step_confirm()

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> config_entries.ConfigFlowResult:
        """Handle discovery via dhcp."""
        return await self._async_step_discovered(discovery_info.ip)

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> config_entries.ConfigFlowResult:
        """Handle discovery via zeroconf."""
        return await self._async_step_discovered(str(discovery_info.ip_address))

    async def async_step_discovery(
        self, discovery_info: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Handle discovery triggered by background scanner."""
        dev_host = discovery_info.get("host", "myPV")
        return await self._async_step_discovered(
            discovery_info["ip"], dev_host if dev_host != "myPV" else None
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm setup of a discovered device (no input needed)."""

        if user_input is not None:
            assert self._discovery_ip is not None

            probe = await self._check_host(self._discovery_ip)
            if not probe.reachable:
                return self.async_abort(reason="cannot_connect")
            if probe.serial != self._pending_serial and probe.serial is not None:
                # Another device took over the address since the discovery.
                await self.async_set_unique_id(probe.serial, raise_on_progress=False)
                self._abort_if_known(probe.serial, self._discovery_ip)

            final_title = (
                f"{self._discovery_name} ({self._discovery_ip})"
                if self._discovery_name != "myPV"
                else f"myPV ({self._discovery_ip})"
            )
            return await self._create_or_auth(
                self._discovery_ip,
                probe.hosts,
                final_title,
                self._discovery_name or "myPV",
                probe.auth_required,
                probe.serial,
            )

        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "name": self._discovery_name or "",
                "ip": self._discovery_ip or "",
            },
            errors=self._errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the manual addition step (with IP dropdown)."""

        if not self._discovered_devices and user_input is None:
            # Perform network scan if no devices are known yet
            devices = await async_discover_mypv_devices()
            for device in devices:
                if device["ip"] not in self._discovered_devices:
                    self._discovered_devices[device["ip"]] = device.get("host", "myPV")

        if user_input is not None:
            dev_ip = user_input[DEV_IP]
            probe = await self._check_host(dev_ip)
            ips_found, fetched_name = probe.hosts, probe.name

            if probe.reachable:
                if self._all_hosts_in_configuration_exist(ips_found):
                    self._errors[DEV_IP] = "host_exists"
                else:
                    if probe.serial is not None:
                        await self.async_set_unique_id(
                            probe.serial, raise_on_progress=False
                        )
                        self._abort_if_known(probe.serial, dev_ip)
                    if fetched_name and fetched_name != "myPV":
                        display_name = fetched_name
                    else:
                        display_name = self._discovered_devices.get(dev_ip, "myPV")
                    final_title = (
                        f"{display_name} ({dev_ip})"
                        if display_name != "myPV"
                        else f"myPV ({dev_ip})"
                    )
                    return await self._create_or_auth(
                        dev_ip,
                        ips_found,
                        final_title,
                        display_name,
                        probe.auth_required,
                        probe.serial,
                    )
            else:
                self._errors[DEV_IP] = "could_not_connect"

        available_ips = [
            ip
            for ip in self._discovered_devices
            if not self._all_hosts_in_configuration_exist([ip])
        ]
        if available_ips:
            ip_field: Any = probatio.In(available_ips)
            default_ip = available_ips[0]
        else:
            ip_field = str
            default_ip = user_input.get(DEV_IP, "") if user_input else ""

        setup_schema = probatio.Schema(
            {probatio.Required(DEV_IP, default=default_ip): ip_field}
        )

        return self.async_show_form(
            step_id="user", data_schema=setup_schema, errors=self._errors
        )

    async def async_step_password(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Ask for the device password (newer firmware requires authentication)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            assert self._pending_ip is not None
            password = user_input[CONF_PASSWORD]
            ok, _name = await self._verify_password(self._pending_ip, password)
            if ok:
                return self.async_create_entry(
                    title=self._pending_title,
                    data=self._entry_data(password),
                )
            errors["base"] = "invalid_auth"

        return self.async_show_form(
            step_id="password",
            data_schema=probatio.Schema({probatio.Required(CONF_PASSWORD): str}),
            errors=errors,
            description_placeholders={
                "name": self._pending_name or "myPV",
                "ip": self._pending_ip or "",
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Handle re-authentication when the stored password stops working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm re-authentication with a new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            dev_ip = entry.data[DEV_IP]
            ok, _name = await self._verify_password(dev_ip, user_input[CONF_PASSWORD])
            if ok:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
            errors["base"] = "invalid_auth"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema({probatio.Required(CONF_PASSWORD): str}),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Change the host(s) and the password of an entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            hosts = list(
                dict.fromkeys(
                    host.strip()
                    for host in user_input[CONF_HOSTS].split(",")
                    if host.strip()
                )
            )
            password = user_input.get(CONF_PASSWORD) or entry.data.get(CONF_PASSWORD)
            serials: dict[str, str] = {}
            needs_password = False
            for host in hosts:
                probe = await self._check_host(host)
                if not probe.reachable or probe.serial is None:
                    errors[CONF_HOSTS] = "could_not_connect"
                    break
                if probe.auth_required:
                    needs_password = True
                    if (
                        not password
                        or not (await self._verify_password(host, password))[0]
                    ):
                        errors["base"] = "invalid_auth"
                        break
                serials[probe.serial] = host
            if not hosts:
                errors[CONF_HOSTS] = "could_not_connect"
            if not errors:
                # Only the entry's own devices: no silent switch to another one.
                if any(known_host(self.hass, entry, s) is None for s in serials):
                    return self.async_abort(reason="unique_id_mismatch")
                data = {
                    **entry.data,
                    DEV_IP: hosts[0],
                    CONF_HOSTS: hosts,
                    CONF_SERIALS: serials,
                }
                data.pop(CONF_PASSWORD, None)
                if needs_password:
                    data[CONF_PASSWORD] = password
                return self.async_update_reload_and_abort(
                    entry, unique_id=next(iter(serials)), data=data
                )

        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_HOSTS, default=", ".join(entry.data.get(CONF_HOSTS, []))
                ): str,
                probatio.Optional(CONF_PASSWORD): str,
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={"name": entry.title},
        )
