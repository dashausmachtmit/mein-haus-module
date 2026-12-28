"""Add the modules to an existing house."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN, GRUND, NAME


class ModuleFlow(ConfigFlow, domain=DOMAIN):
    """Ask for a confirmation, the key is entered in the house view."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the entry."""

        if not self.hass.config_entries.async_entries(GRUND):
            return self.async_abort(reason="no_house")

        if user_input is None:
            return self.async_show_form(step_id="user")

        return self.async_create_entry(title=NAME, data={})
