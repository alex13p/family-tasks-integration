"""Setup screen for Family Tasks."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class FamilyTasksConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add Family Tasks. There is nothing to configure."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for confirmation, then add it."""
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="Family Tasks", data={})
