import asyncio
import hashlib
import json
import math

import httpx

from personal_ai.config import Settings


class ModelUnavailable(RuntimeError):
    pass


class CompatibleClient:
    """Один транспорт для локального и облачного OpenAI-compatible API."""

    def __init__(self, base_url, api_key="", timeout=90, transport=None):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout,
            transport=transport,
        )

    async def post(self, endpoint, payload):
        try:
            response = await self.client.post(endpoint, json=payload)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            # URL, заголовки и тело ответа провайдера могут содержать секреты.
            raise ModelUnavailable("Модель недоступна или вернула ошибку API") from exc

    async def close(self):
        await self.client.aclose()


class ChatModel:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.transport = CompatibleClient(
            settings.chat_base_url,
            settings.chat_api_key.get_secret_value(),
            settings.chat_timeout,
            transport,
        )
        self.lock = asyncio.Lock()
        self.reasoning_effort = settings.chat_reasoning_effort
        if (
            self.reasoning_effort is None
            and settings.chat_mode == "local"
            and settings.chat_model == "qwen/qwen3.8-27b"
            and settings.chat_base_url.rstrip("/")
            in {
                "http://127.0.0.1:1234/v1",
                "http://localhost:1234/v1",
            }
        ):
            # Verified on this MVP's LM Studio/Qwen endpoint; other providers stay unchanged.
            self.reasoning_effort = "low"

    async def complete(self, messages):
        if not self.settings.chat_model:
            raise ModelUnavailable("Не задан CHAT_MODEL")
        payload = {"model": self.settings.chat_model, "messages": messages}
        if self.settings.chat_max_tokens:
            payload["max_tokens"] = self.settings.chat_max_tokens
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        async with self.lock:
            result = await self.transport.post("chat/completions", payload)
        try:
            content = result["choices"][0]["message"]["content"]
            if not isinstance(content, str) or len(content) > 30000:
                raise ValueError
            return content
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelUnavailable("Пустой или некорректный ответ модели") from exc

    async def close(self):
        await self.transport.close()


class Embedder:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        identity = {
            "backend": settings.embedding_backend,
            "model": settings.embedding_model,
            "revision": settings.embedding_revision,
            "endpoint": settings.embedding_base_url
            if settings.embedding_backend == "openai_compatible"
            else "local",
            "preparation": "qwen-instruct-query+l2-v1",
            "instruction": settings.embedding_query_instruction,
        }
        self.signature = json.dumps(identity, sort_keys=True)
        self.transport = CompatibleClient(
            settings.embedding_base_url,
            settings.embedding_api_key.get_secret_value(),
            settings.embedding_timeout,
            transport,
        )
        self.local_model = None
        self.lock = asyncio.Lock()

    def _local_encode(self, texts):
        try:
            if self.local_model is None:
                from sentence_transformers import SentenceTransformer

                device = self.settings.embedding_device
                if device == "auto":
                    import torch

                    device = "mps" if torch.backends.mps.is_available() else "cpu"
                kwargs = {"device": device}
                if self.settings.embedding_revision:
                    kwargs["revision"] = self.settings.embedding_revision
                self.local_model = SentenceTransformer(self.settings.embedding_model, **kwargs)
                self.local_model.max_seq_length = 2048
            return self.local_model.encode(
                texts,
                normalize_embeddings=True,
                show_progress_bar=False,
            ).tolist()
        except Exception as exc:
            raise ModelUnavailable(
                "Локальный эмбеддер недоступен: проверьте extra local и кеш весов"
            ) from exc

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        instruction = self.settings.embedding_query_instruction
        prepared = (
            [f"Instruct: {instruction}\nQuery: {t}" for t in texts]
            if query and instruction
            else texts
        )
        async with self.lock:
            if self.settings.embedding_backend == "local":
                vectors = await asyncio.to_thread(self._local_encode, prepared)
            else:
                result = await self.transport.post(
                    "embeddings",
                    {
                        "model": self.settings.embedding_model,
                        "input": prepared,
                    },
                )
                try:
                    data = sorted(result["data"], key=lambda item: item["index"])
                    if [item["index"] for item in data] != list(range(len(texts))):
                        raise ValueError
                    vectors = [item["embedding"] for item in data]
                except (KeyError, ValueError, TypeError) as exc:
                    raise ModelUnavailable("Некорректный ответ эмбеддера") from exc
        normalized = []
        try:
            if len(vectors) != len(texts):
                raise ValueError
            for vector in vectors:
                length = math.sqrt(sum(float(x) ** 2 for x in vector))
                if not length or not math.isfinite(length):
                    raise ValueError
                normalized.append([float(x) / length for x in vector])
            if len({len(v) for v in normalized}) > 1:
                raise ValueError
        except (ValueError, TypeError, OverflowError) as exc:
            raise ModelUnavailable("Некорректные векторы эмбеддера") from exc
        return normalized

    @property
    def fingerprint(self):
        return hashlib.sha256(self.signature.encode()).hexdigest()[:12]

    async def close(self):
        await self.transport.close()
