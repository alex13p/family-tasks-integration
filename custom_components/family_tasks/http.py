"""Sending and opening photos."""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from aiohttp import web
from homeassistant.components.frontend import DOMAIN as FRONTEND
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import (
    KEY_HASS,
    KEY_HASS_USER,
    HomeAssistantView,
    StaticPathConfig,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.loader import async_get_integration

from .const import DOMAIN
from .household import NotRunning, async_actor, async_household
from .photos import MAX_UPLOAD, NotAPhoto, is_photo_id


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the photo address."""
    hass.http.register_view(PhotoView)


async def async_add_wall(hass: HomeAssistant) -> None:
    """Offer the card for wall screens to every dashboard."""
    if FRONTEND not in hass.config.components:
        return
    folder = str(Path(__file__).parent / "www")
    await hass.http.async_register_static_paths([StaticPathConfig(f"/{DOMAIN}", folder, True)])
    # Browsers keep the file, so a new version needs a new address.
    version = (await async_get_integration(hass, DOMAIN)).version
    add_extra_js_url(hass, f"/{DOMAIN}/wall.js?v={version}")


class PhotoView(HomeAssistantView):
    """One photo. The app chooses the ID, so sending it again after a lost reply is safe."""

    url = f"/api/{DOMAIN}/photos/{{photo_id}}"
    name = f"api:{DOMAIN}:photo"

    async def put(self, request: web.Request, photo_id: str) -> web.Response:
        """Keep a photo, ready to be added to a task."""
        hass = request.app[KEY_HASS]
        if not is_photo_id(photo_id):
            return self.json_message("The photo ID is not valid", HTTPStatus.BAD_REQUEST)
        try:
            household = async_household(hass)
        except NotRunning as err:
            return self.json_message(str(err), HTTPStatus.SERVICE_UNAVAILABLE)
        content = bytearray()
        async for chunk in request.content.iter_chunked(64 * 1024):
            content += chunk
            if len(content) > MAX_UPLOAD:
                return self.json_message(
                    "The photo is too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE
                )
        actor = async_actor(hass, request[KEY_HASS_USER], "app")
        if not await hass.async_add_executor_job(household.engine.add_photo, actor, photo_id):
            return self.json_message("That photo ID is already used", HTTPStatus.CONFLICT)
        try:
            await hass.async_add_executor_job(household.photos.save, photo_id, bytes(content))
        except NotAPhoto as err:
            return self.json_message(str(err), HTTPStatus.BAD_REQUEST)
        return self.json({"photo_id": photo_id})

    async def get(self, request: web.Request, photo_id: str) -> web.StreamResponse:
        """Open a photo. A hidden photo gets the same answer as a missing one."""
        hass = request.app[KEY_HASS]
        try:
            household = async_household(hass)
        except NotRunning as err:
            return self.json_message(str(err), HTTPStatus.SERVICE_UNAVAILABLE)
        actor = async_actor(hass, request[KEY_HASS_USER], "app")

        def find():
            if not household.engine.can_open_photo(actor, photo_id):
                return None
            path = household.photos.path(photo_id)
            return path if path.exists() else None

        if (path := await hass.async_add_executor_job(find)) is None:
            return self.json_message("Photo not found", HTTPStatus.NOT_FOUND)
        return web.FileResponse(
            path,
            headers={
                "Cache-Control": "private, no-cache",
                "Content-Type": "image/jpeg",
                "X-Content-Type-Options": "nosniff",
            },
        )
