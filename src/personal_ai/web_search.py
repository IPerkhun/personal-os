import asyncio
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class WebSearchUnavailable(RuntimeError):
    pass


class WebQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1, max_length=400)


@dataclass(frozen=True)
class WebHit:
    title: str
    url: str
    snippet: str


def safe_url(value: str) -> str | None:
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme not in {"https", "http"} or not host or parts.username or parts.password:
            return None
        if host.lower() == "localhost" or host.lower().endswith((".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        if any(c.isspace() or ord(c) < 32 for c in value):
            return None
        return value[:1200] if len(value) <= 1200 else None
    except (ValueError, TypeError):
        return None


def contains_secret(question: str) -> bool:
    return bool(
        re.search(
            r"\b\d{6,}:[A-Za-z0-9_-]{25,}\b"
            r"|\b(?:sk-(?:proj-|ant-)?|gh[pousr]_)[A-Za-z0-9_-]{16,}"
            r"|\b(?:api[_ -]?key|token|password|пароль|токен)\s*[:=]\s*\S+",
            question,
            re.IGNORECASE,
        )
    )


def private_question(question: str) -> bool:
    """Не превращать личные вопросы и явные секреты в автоматический web-запрос."""
    return contains_secret(question) or bool(
        re.search(
            r"\b(?:мой|моя|моё|мое|мои|моего|моей|мне|меня|мною|мою|наш\w*|мы|я)\b"
            r"|мои[хм]?\s|в\s+(?:памяти|заметках)|из\s+заметок"
            r"|(?:api[_ -]?key|токен|пароль|секрет|бронирован|резерваци)"
            r"|\b(?:my|mine|our|ours|me|password|account|secret|token)\b",
            question,
            re.IGNORECASE,
        )
    )


def needs_fresh_web(question: str) -> bool:
    return not private_question(question) and bool(
        re.search(
            r"сейчас|сегодня|актуальн|последн\w*\s+верси|новост|курс\s+"
            r"|\bцен[аыу]\b|сколько\s+стоит|расписани|погод"
            r"|кто\s+(?:президент|премьер|директор|глава)"
            r"|current|latest|today|\b20\d{2}\b",
            question,
            re.IGNORECASE,
        )
    )


class WebSearch:
    def __init__(self, enabled=True, timeout=8, transport=None, query_model=None):
        self.enabled, self.timeout = enabled, timeout
        self.transport = transport
        self.query_model = query_model
        self.lock = asyncio.Lock()

    async def prepare_query(self, question):
        if self.query_model is None:
            return question[:500]
        # Отдельный stateless-вызов видит только текущий вопрос, без истории и заметок.
        raw = await self.query_model.complete(
            [
                {
                    "role": "system",
                    "content": (
                        "Ты преобразователь вопросов в поисковые запросы. "
                        "Не отвечай на вопрос, не обсуждай актуальность и не называй версии. "
                        "Сформулируй 3-8 ключевых слов на английском, сохраняя имена и даты. "
                        'Верни только JSON: {"query":"search keywords"}. /no_think'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Вопрос для поиска: {question[:500]}\n"
                        'Преобразуй его. Ответ только {"query":"..."}, без объяснений.'
                    ),
                },
            ]
        )
        raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
        try:
            query = WebQuery.model_validate_json(raw).query.strip()
        except ValidationError:
            # Даже модель с ошибкой формата не лишает владельца самого веб-поиска.
            return question[:500]
        if not query or contains_secret(query):
            raise ValueError("Недопустимый поисковый запрос")
        return query

    async def _search(self, query):
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            response = await client.get(
                "https://www.bing.com/search",
                params={"q": query, "format": "rss"},
            )
            response.raise_for_status()
            if len(response.content) > 1_000_000:
                raise ValueError("Слишком большой ответ поиска")
            root = ElementTree.fromstring(response.content)
            return [
                {
                    "title": item.findtext("title", ""),
                    "href": item.findtext("link", ""),
                    "body": item.findtext("description", ""),
                }
                for item in root.findall("./channel/item")[:10]
            ]

    async def search(self, question: str) -> list[WebHit]:
        if not self.enabled:
            raise WebSearchUnavailable("Интернет-поиск выключен")
        query = question.strip()[:500]
        if contains_secret(question):
            raise WebSearchUnavailable("Запрос похож на содержащий секрет; уберите ключ или пароль")
        if not query:
            raise WebSearchUnavailable("Пустой поисковый запрос")
        async with self.lock:
            try:
                query = await self.prepare_query(query)
                # Общий deadline ограничивает весь запрос, помимо сетевых таймаутов httpx.
                rows = await asyncio.wait_for(
                    self._search(query),
                    timeout=self.timeout + 2,
                )
                hits = []
                seen = set()
                for row in rows:
                    url = safe_url(row.get("href", ""))
                    if url and url not in seen:
                        seen.add(url)
                        hits.append(
                            WebHit(
                                str(row.get("title", ""))[:180],
                                url,
                                str(row.get("body", ""))[:700],
                            )
                        )
                    if len(hits) == 4:
                        break
                if not hits:
                    raise ValueError
                return hits
            except Exception:
                # Исключение провайдера может содержать исходный вопрос или URL.
                raise WebSearchUnavailable(
                    "Интернет-поиск недоступен или не дал результатов",
                ) from None
