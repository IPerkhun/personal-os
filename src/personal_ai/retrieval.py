"""FTS5 + sqlite-vec cosine search, fused by rank rather than raw scores."""

from __future__ import annotations

import asyncio
import math
import re
import struct
from dataclasses import dataclass

from .storage import Storage


@dataclass(frozen=True)
class SearchHit:
    note_id: int
    text: str
    created_at: str
    url: str | None
    score: float | None = None
    matched_by: tuple[str, ...] = ()
    chunk_id: int | None = None
    title: str | None = None
    bm25_rank: int | None = None
    vector_rank: int | None = None
    cosine_distance: float | None = None

    @property
    def rrf_score(self):
        return self.score


def vector_blob(vector: list[float]) -> bytes:
    if not vector or not all(math.isfinite(value) for value in vector):
        raise ValueError("Эмбеддер вернул пустой или нечисловой вектор")
    norm = math.sqrt(sum(value * value for value in vector))
    if not math.isfinite(norm) or norm == 0:
        raise ValueError("Эмбеддер вернул нулевой вектор")
    return struct.pack(f"{len(vector)}f", *(value / norm for value in vector))


class Retrieval:
    def __init__(self, storage: Storage, embedder):
        self.storage = storage
        self.embedder = embedder
        self.lock = asyncio.Lock()
        self._generation = 0
        self.query_timeout = 3.0
        self.last_search = {
            "mode": None,
            "candidate_count": 0,
            "result_count": 0,
            "candidates": [],
        }
        self._dimension = int(storage.get_meta("embedding_dimension") or 0)
        self.status = "pending"
        self.degraded_reason: str | None = (
            "Семантический индекс ещё готовится; доступен поиск по словам."
        )
        signature = storage.get_meta("embedding_signature")
        if signature is None:
            storage.set_meta("embedding_signature", embedder.signature)
        elif signature != embedder.signature:
            self._incompatible()
        elif self._dimension:
            pending = storage.conn.execute(
                "SELECT count(*) FROM chunks WHERE index_status!='indexed'"
            ).fetchone()[0]
            self.status = "pending" if pending else "ready"
            self.degraded_reason = (
                "Новые заметки ждут индексации; доступен поиск по словам." if pending else None
            )

    def _incompatible(self) -> None:
        self.status = "incompatible"
        self.degraded_reason = (
            "Эмбеддер или размерность изменились: доступен поиск по словам. "
            "Выполните personal-ai reindex."
        )

    def _create_vectors(self, dimension: int) -> None:
        if not 1 <= dimension <= 16384:
            raise ValueError("Неподдерживаемая размерность эмбеддинга")
        self.storage.conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS chunk_vectors USING vec0("
            f"embedding float[{dimension}] distance_metric=cosine)"
        )
        self.storage.set_meta("embedding_dimension", str(dimension))
        self._dimension = dimension

    async def index_pending(self) -> int:
        if self.status == "incompatible":
            return 0
        async with self.lock:
            rows = self.storage.conn.execute(
                "SELECT id,text,text_hash FROM chunks WHERE index_status!='indexed' "
                "OR indexed_hash IS NULL OR indexed_hash!=text_hash ORDER BY id LIMIT 8"
            ).fetchall()
            generation = self._generation
        if not rows:
            # An empty queue says nothing about an endpoint that just failed at query time.
            if self.status != "fts_only":
                self.status = "ready"
                self.degraded_reason = None
            return 0
        try:
            vectors = await self.embedder.embed([row["text"] for row in rows], query=False)
            if len(vectors) != len(rows):
                raise ValueError("Число эмбеддингов не совпало с числом фрагментов")
            dimension = len(vectors[0])
            if any(len(vector) != dimension for vector in vectors):
                raise ValueError("Эмбеддер вернул разные размерности")
            blobs = [vector_blob(vector) for vector in vectors]
            async with self.lock:
                if generation != self._generation or self.status == "incompatible":
                    return 0
                if self._dimension and dimension != self._dimension:
                    self._incompatible()
                    return 0
                if not self._dimension:
                    self._create_vectors(dimension)
                with self.storage.conn:
                    for row, blob in zip(rows, blobs, strict=True):
                        self.storage.conn.execute(
                            "DELETE FROM chunk_vectors WHERE rowid=?", (row["id"],)
                        )
                        self.storage.conn.execute(
                            "INSERT INTO chunk_vectors(rowid,embedding) VALUES(?,?)",
                            (row["id"], blob),
                        )
                        self.storage.conn.execute(
                            "UPDATE chunks SET index_status='indexed',indexed_hash=? WHERE id=?",
                            (row["text_hash"], row["id"]),
                        )
                pending = self.storage.conn.execute(
                    "SELECT count(*) FROM chunks WHERE index_status!='indexed'"
                ).fetchone()[0]
                self.status = "pending" if pending else "ready"
                self.degraded_reason = "Часть заметок ждёт индексации." if pending else None
            return len(rows)
        except Exception:
            if generation == self._generation and self.status != "incompatible":
                self.status = "fts_only"
                self.degraded_reason = (
                    "Эмбеддер недоступен или вернул неверный ответ. "
                    "Заметки сохранены; доступен поиск по словам, индексация повторится."
                )
                with self.storage.conn:
                    self.storage.conn.executemany(
                        "UPDATE chunks SET index_status='pending' WHERE id=?",
                        [(row["id"],) for row in rows],
                    )
            return 0

    async def search(self, query: str, limit: int = 5) -> list[SearchHit]:
        limit = max(1, min(limit, 10))
        pool = min(40, limit * 5)
        tokens = re.findall(r"\w+", query, re.UNICODE)[:24]
        ranks: dict[str, list[int]] = {"lexical": [], "semantic": []}
        distances = {}
        if tokens:
            match = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
            ranks["lexical"] = [
                row[0]
                for row in self.storage.conn.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                    "ORDER BY bm25(chunks_fts) LIMIT ?",
                    (match, pool),
                ).fetchall()
            ]
        generation = self._generation
        if self._dimension and self.status != "incompatible":
            try:
                async with asyncio.timeout(self.query_timeout):
                    vectors = await self.embedder.embed([query], query=True)
                    async with self.lock:
                        if generation == self._generation and self.status != "incompatible":
                            if len(vectors) != 1 or len(vectors[0]) != self._dimension:
                                self._incompatible()
                            else:
                                blob = vector_blob(vectors[0])
                                rows = self.storage.conn.execute(
                                    "SELECT rowid,distance FROM chunk_vectors "
                                    "WHERE embedding MATCH ? AND k=? ORDER BY distance",
                                    (blob, pool),
                                ).fetchall()
                                ranks["semantic"] = [row[0] for row in rows]
                                distances = {row[0]: row[1] for row in rows}
                                pending = self.storage.conn.execute(
                                    "SELECT count(*) FROM chunks WHERE index_status!='indexed'"
                                ).fetchone()[0]
                                self.status = "pending" if pending else "ready"
                                self.degraded_reason = (
                                    "Часть заметок ждёт индексации." if pending else None
                                )
            except Exception:
                if generation == self._generation and self.status != "incompatible":
                    self.status = "fts_only"
                    self.degraded_reason = "Эмбеддер недоступен; выполнен только поиск по словам."
        scores: dict[int, float] = {}
        sources: dict[int, list[str]] = {}
        for source, ids in ranks.items():
            for rank, chunk_id in enumerate(ids, start=1):
                scores[chunk_id] = scores.get(chunk_id, 0) + 1 / (60 + rank)
                sources.setdefault(chunk_id, []).append(source)
        hits = []
        seen = set()
        lexical_ranks = {chunk: rank for rank, chunk in enumerate(ranks["lexical"], 1)}
        vector_ranks = {chunk: rank for rank, chunk in enumerate(ranks["semantic"], 1)}
        self.last_search = {
            "mode": "hybrid" if ranks["semantic"] else "fts",
            "candidate_count": len(scores),
            "result_count": 0,
            "candidates": [
                {
                    "chunk_id": chunk_id,
                    "bm25_rank": lexical_ranks.get(chunk_id),
                    "vector_rank": vector_ranks.get(chunk_id),
                    "cosine_distance": distances.get(chunk_id),
                    "rrf_score": scores[chunk_id],
                    "matched_by": sources[chunk_id],
                }
                for chunk_id in sorted(scores, key=lambda key: (-scores[key], key))
            ],
        }
        for chunk_id in sorted(scores, key=lambda key: (-scores[key], key)):
            row = self.storage.conn.execute(
                "SELECT c.note_id,c.text,n.created_at,n.url,n.text AS note_text "
                "FROM chunks c JOIN notes n ON n.id=c.note_id WHERE c.id=?",
                (chunk_id,),
            ).fetchone()
            if not row or row["note_id"] in seen:
                continue
            seen.add(row["note_id"])
            hits.append(
                SearchHit(
                    row["note_id"],
                    row["text"],
                    row["created_at"],
                    row["url"],
                    scores[chunk_id],
                    tuple(sources[chunk_id]),
                    chunk_id,
                    row["note_text"].splitlines()[0][:120] or f"Заметка {row['note_id']}",
                    lexical_ranks.get(chunk_id),
                    vector_ranks.get(chunk_id),
                    distances.get(chunk_id),
                )
            )
            if len(hits) >= limit:
                break
        self.last_search["result_count"] = len(hits)
        return hits

    async def reindex(self) -> int:
        async with self.lock:
            self._generation += 1
            with self.storage.conn:
                self.storage.conn.execute("DROP TABLE IF EXISTS chunk_vectors")
                self.storage.conn.execute(
                    "UPDATE chunks SET index_status='pending',indexed_hash=NULL"
                )
            self.storage.set_meta("embedding_signature", self.embedder.signature)
            self.storage.set_meta("embedding_dimension", "0")
            self._dimension = 0
            self.status = "pending"
            self.degraded_reason = "Индекс перестраивается; доступен поиск по словам."
        total = 0
        while count := await self.index_pending():
            total += count
        return total

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.index_pending()
            delay = 30 if self.status == "fts_only" else 2
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
