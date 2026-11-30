"""Render the existing trusted UI templates as local, private PNG snapshots."""

import asyncio
import math
import os
import shutil
import struct
from contextlib import suppress
from pathlib import Path

from personal_ai.widgets import CSS, render, validate_component

CARD_WIDTH = 420
DEVICE_SCALE = 2
COMPOSITE_HEIGHT = 1600
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_PHOTO_DIMENSIONS = 10000
RENDER_TIMEOUT = 18

THEME = """<style>
:root{
  color-scheme:light;
  --tg-theme-text-color:#19232f;
  --tg-theme-hint-color:#687789;
  --tg-theme-bg-color:#ffffff;
  --tg-theme-secondary-bg-color:#f1f4f7;
  --tg-theme-button-color:#299bd8;
  --tg-theme-button-text-color:#ffffff;
  --tg-theme-link-color:#237db5;
  --tg-theme-section-separator-color:#dce3e9;
}
html,body{margin:0;padding:0;width:420px;background:#ffffff;line-height:1.45}
*{box-sizing:border-box}
#card{width:420px;display:flow-root;background:#ffffff}
.row>span{min-width:0}
th,td{vertical-align:top;overflow-wrap:anywhere}
</style>"""


class CardImageUnavailable(RuntimeError):
    """The caller should preserve the complete answer through text fallback."""


def _executables():
    configured = os.getenv("UI_BROWSER_PATH")
    candidates = [Path(configured).expanduser()] if configured else []
    candidates.extend(
        [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
    )
    for name in ("google-chrome", "chromium", "chromium-browser"):
        installed = shutil.which(name)
        if installed:
            candidates.append(Path(installed))
    return list(dict.fromkeys(p for p in candidates if p.is_file() and os.access(p, os.X_OK)))


def _document(components):
    fragments = '<div class="sep"></div>'.join(render(c) for c in components)
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">"
        + CSS
        + THEME
        + '</head><body><div id="card"><div class="w">'
        + fragments
        + "</div></div></body></html>"
    )


def _fits_photo(width, height):
    return (
        width > 0
        and height > 0
        and width + height <= MAX_PHOTO_DIMENSIONS
        and max(width / height, height / width) <= 20
    )


async def _render(page, components, *, combined=False):
    await page.set_content(_document(components), wait_until="load")
    card = page.locator("#card")
    bounds = await card.bounding_box()
    if not bounds:
        raise CardImageUnavailable("Не удалось определить размер карточки.")
    width = math.ceil(bounds["width"] * DEVICE_SCALE)
    height = math.ceil(bounds["height"] * DEVICE_SCALE)
    if combined and bounds["height"] > COMPOSITE_HEIGHT:
        return None
    if not _fits_photo(width, height):
        if combined:
            return None
        raise CardImageUnavailable("Карточка превышает размер фотографии Telegram.")
    # Do not silently crop overflowing data: the caller can send complete text.
    overflow = await card.evaluate("e => e.scrollWidth > e.clientWidth + 1")
    if overflow:
        raise CardImageUnavailable("Данные не помещаются по ширине карточки.")
    png = await card.screenshot(type="png", animations="disabled", caret="hide", scale="device")
    if len(png) >= MAX_PHOTO_BYTES or png[:8] != b"\x89PNG\r\n\x1a\n":
        raise CardImageUnavailable("Не удалось подготовить фотографию допустимого размера.")
    width, height = struct.unpack(">II", png[16:24])
    if not _fits_photo(width, height):
        raise CardImageUnavailable("Изображение превышает ограничения фотографии Telegram.")
    return png


async def render_card_images(components) -> list[bytes]:
    """Render 1–3 components into one PNG, or one PNG each for a tall composition.

    Uses a fresh temporary browser profile, never the owner's existing Chrome
    session. There is no runtime browser download, network, LLM or persistent app.
    """
    if not isinstance(components, list) or not 1 <= len(components) <= 3:
        raise CardImageUnavailable("Для изображения нужны от одной до трёх карточек.")
    try:
        components = [validate_component(c) for c in components]
        from playwright.async_api import Error, async_playwright
    except (ImportError, ValueError, TypeError, OverflowError):
        raise CardImageUnavailable("Локальный рендерер карточек недоступен.") from None

    try:
        async with asyncio.timeout(RENDER_TIMEOUT), async_playwright() as playwright:
            browser = None
            candidates = await asyncio.to_thread(_executables)
            bundled = Path(playwright.chromium.executable_path)
            if await asyncio.to_thread(bundled.is_file) and bundled not in candidates:
                candidates.append(bundled)
            for executable in candidates:
                try:
                    browser = await playwright.chromium.launch(
                        executable_path=str(executable),
                        headless=True,
                        chromium_sandbox=True,
                        timeout=5000,
                    )
                    break
                except Error:
                    continue
            if browser is None:
                raise CardImageUnavailable("Не найден доступный Chrome или Chromium.")
            try:
                context = await browser.new_context(
                    viewport={"width": CARD_WIDTH, "height": 800},
                    device_scale_factor=DEVICE_SCALE,
                    color_scheme="light",
                    java_script_enabled=False,
                    offline=True,
                    service_workers="block",
                )
                await context.route("**/*", lambda route: route.abort())
                page = await context.new_page()
                page.set_default_timeout(5000)
                if len(components) > 1:
                    combined = await _render(page, components, combined=True)
                    if combined is not None:
                        return [combined]
                return [await _render(page, [component]) for component in components]
            finally:
                with suppress(Error, TimeoutError):
                    await asyncio.wait_for(browser.close(), timeout=2)
    except CardImageUnavailable:
        raise
    except (Error, TimeoutError, ValueError, TypeError, OverflowError, OSError):
        # Browser errors can include command paths, arguments and HTML. Keep the
        # caller's diagnostic generic and preserve answer text through fallback.
        raise CardImageUnavailable("Не удалось отрисовать карточку локально.") from None
