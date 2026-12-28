"""The things in Home Assistant that an asset can be made from."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

# The first kind that something has decides its type. These only fill in the form.
_TYPES = (
    ("climate", "Heating and cooling"),
    ("water_heater", "Heating and cooling"),
    ("lock", "Doors"),
    ("cover", "Blinds and curtains"),
    ("light", "Lights"),
    ("vacuum", "Appliances"),
    ("camera", "Cameras"),
    ("media_player", "TVs and speakers"),
    ("fan", "Heating and cooling"),
    ("switch", "Switches"),
    ("sensor", "Sensors"),
    ("binary_sensor", "Sensors"),
)


def _type_for(name: str, domains: set[str]) -> str:
    if "radiator" in name.casefold():
        return "Radiators"
    return next((kind for domain, kind in _TYPES if domain in domains), "")


@callback
def async_counters(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the sensors that count up, such as hours run or energy used."""
    entities = er.async_get(hass)
    found = [
        {
            "id": f"entity:{entry.id}",
            "name": state.name,
            "unit": state.attributes.get("unit_of_measurement") or "",
        }
        for state in hass.states.async_all("sensor")
        if state.attributes.get("state_class") in ("total", "total_increasing")
        and (entry := entities.async_get(state.entity_id))
    ]
    return sorted(found, key=lambda item: item["name"].casefold())


@callback
def async_objects(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the devices, and the entities that belong to no device."""
    entities = er.async_get(hass)
    found = []
    for device in dr.async_get(hass).devices.values():
        if device.disabled_by or device.entry_type is dr.DeviceEntryType.SERVICE:
            continue
        name = device.name_by_user or device.name
        if not name:
            continue
        domains = {entry.domain for entry in er.async_entries_for_device(entities, device.id)}
        made_by = " ".join(filter(None, (device.manufacturer, device.model)))
        found.append(
            {
                "id": f"device:{device.id}",
                "name": name,
                "area": device.area_id or "",
                "type": _type_for(name, domains),
                "about": made_by,
            }
        )
    kinds = {domain for domain, _ in _TYPES}
    for entry in entities.entities.values():
        if entry.device_id or entry.disabled_by or entry.hidden_by or entry.domain not in kinds:
            continue
        state = hass.states.get(entry.entity_id)
        name = entry.name or entry.original_name or (state.name if state else entry.entity_id)
        found.append(
            {
                "id": f"entity:{entry.id}",
                "name": name,
                "area": entry.area_id or "",
                "type": _type_for(name, {entry.domain}),
                "about": entry.entity_id,
            }
        )
    return sorted(found, key=lambda item: item["name"].casefold())
