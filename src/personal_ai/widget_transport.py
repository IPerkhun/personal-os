"""One send attempt: confirmed rejection permits text fallback, timeout does not."""

import httpx
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramNetworkError,
    TelegramNotFound,
)


async def send_widget(bot, *, chat_id, html, caption, thread_id=None, reply_markup=None):
    body = dict(
        chat_id=chat_id,
        html=html,
        caption=caption,
        parse_mode="HTML",
        protect_content=True,
        allow_queries=False,
        is_shared=False,
    )
    if thread_id is not None:
        body["message_thread_id"] = thread_id
    if reply_markup is not None:
        body["reply_markup"] = reply_markup
    # This installation supports the SDK method. Older SDKs use the same HTTP API.
    if callable(getattr(bot, "send_widget", None)):
        try:
            sent = await bot.send_widget(**body, request_timeout=15)
            return "sent", sent
        except (TelegramBadRequest, TelegramNotFound, TelegramEntityTooLarge) as exc:
            unavailable = any(
                code in exc.message.upper()
                for code in (
                    "INPUT_MEDIA_WIDGET_NOT_ALLOWED",
                    "METHOD NOT FOUND",
                    "METHOD_NOT_AVAILABLE",
                )
            )
            return "unavailable" if unavailable else "rejected", None
        except (TelegramNetworkError, TelegramAPIError, TimeoutError):
            return "unknown", None
    if reply_markup is not None:
        body["reply_markup"] = reply_markup.model_dump(exclude_none=True)
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{bot.token}/sendWidget", json=body
            )
        data = response.json()
        if isinstance(data, dict) and data.get("ok") is True:
            from aiogram.types import Message

            return "sent", Message.model_validate(data["result"])
        if (
            isinstance(data, dict)
            and data.get("ok") is False
            and response.status_code in {400, 404, 413}
        ):
            unavailable = "INPUT_MEDIA_WIDGET_NOT_ALLOWED" in str(data.get("description", ""))
            return "unavailable" if unavailable else "rejected", None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    # Never log a token-bearing URL, payload, API exception or private response.
    return "unknown", None
