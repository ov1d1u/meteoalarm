"""Binary Sensor for MeteoAlarm.eu."""

from __future__ import annotations

from datetime import timedelta
import logging

import voluptuous as vol

from homeassistant.components.binary_sensor import (
    PLATFORM_SCHEMA as BINARY_SENSOR_PLATFORM_SCHEMA,
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from .meteoalertapi import Meteoalert

_LOGGER = logging.getLogger(__name__)

ATTRIBUTION = "Information provided by MeteoAlarm"

CONF_COUNTRY = "country"
CONF_LANGUAGE = "language"
CONF_PROVINCE = "province"

DEFAULT_NAME = "meteoalarm"

SCAN_INTERVAL = timedelta(minutes=5)

PLATFORM_SCHEMA = BINARY_SENSOR_PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_COUNTRY): cv.string,
        vol.Required(CONF_PROVINCE): cv.string,
        vol.Optional(CONF_LANGUAGE, default="en"): cv.string,
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
    }
)


def _parse_utc(value):
    """Parse an ISO timestamp to UTC, or return None if it can't be parsed."""
    if not isinstance(value, str):
        return None
    parsed = dt_util.parse_datetime(value.strip())
    return dt_util.as_utc(parsed) if parsed is not None else None


def _alert_key(alert: dict) -> tuple:
    """Build the identity key of an alert.

    Two alerts are the same warning when they share onset, expires,
    awareness_type and awareness_level. Times are compared as instants
    so differing UTC offsets don't defeat the match.
    """
    key = []
    for field in ("onset", "expires"):
        raw = alert.get(field)
        key.append(_parse_utc(raw) or (raw.strip() if isinstance(raw, str) else raw))
    for field in ("awareness_type", "awareness_level"):
        raw = alert.get(field)
        key.append(raw.strip() if isinstance(raw, str) else raw)
    return tuple(key)


def _deduplicate_alerts(alerts: list[dict]) -> list[dict]:
    """Drop alerts that repeat the same warning.

    Of each group of duplicates, keep the one with the latest `effective`
    (the most recent reissue); on a tie keep the first one seen. Kept alerts
    stay in the position where their key first appeared.
    """
    kept: dict[tuple, dict] = {}
    for alert in alerts:
        key = _alert_key(alert)
        current = kept.get(key)
        if current is None:
            kept[key] = alert
            continue
        new_effective = _parse_utc(alert.get("effective"))
        old_effective = _parse_utc(current.get("effective"))
        if new_effective is not None and (
            old_effective is None or new_effective > old_effective
        ):
            # Replacing the value keeps the key's original insertion order.
            kept[key] = alert

    dropped = len(alerts) - len(kept)
    if dropped:
        _LOGGER.debug("Dropped %d duplicate MeteoAlarm alert(s)", dropped)
    return list(kept.values())


def setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the MeteoAlarm binary sensor platform."""

    country = config[CONF_COUNTRY]
    province = config[CONF_PROVINCE]
    language = config[CONF_LANGUAGE]
    name = config[CONF_NAME]

    try:
        api = Meteoalert(country, province, language)
    except KeyError:
        _LOGGER.error("Wrong country digits or province name")
        return

    add_entities([MeteoAlertBinarySensor(api, name)], True)


class MeteoAlertBinarySensor(BinarySensorEntity):
    """Representation of a MeteoAlert binary sensor."""

    _attr_attribution = ATTRIBUTION
    _attr_device_class = BinarySensorDeviceClass.SAFETY

    def __init__(self, api, name):
        """Initialize the MeteoAlert binary sensor."""
        self._attr_name = name
        self._api = api

    def update(self) -> None:
        """Update device state."""
        self._attr_extra_state_attributes = {}
        self._attr_is_on = False

        if alerts := self._api.get_alerts():
            current_alerts = []
            for alert in alerts:
                expiration_date = dt_util.parse_datetime(alert["expires"])

                if expiration_date is not None and expiration_date > dt_util.utcnow():
                    current_alerts.append(alert)

            current_alerts = _deduplicate_alerts(current_alerts)

            if current_alerts:
                self._attr_extra_state_attributes = {
                    "alerts": current_alerts,
                    "last_update": dt_util.utcnow().isoformat(),
                }
                self._attr_is_on = True
