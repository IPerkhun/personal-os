"""Executed results and immutable evidence shared by agent and Telegram renderer."""

import secrets
from dataclasses import asdict, dataclass, field


@dataclass
class Source:
    id: str
    kind: str
    title: str
    text: str
    date: str = ""
    url: str | None = None
    note_id: int | None = None
    chunk_id: int | None = None
    fact_id: int | None = None
    source_message_id: int | None = None
    bm25_rank: int | None = None
    vector_rank: int | None = None
    cosine_distance: float | None = None
    rrf: float | None = None
    matched_by: tuple[str, ...] = ()
    fact_key: str | None = None
    evidence: str = "Найденный контекст; подтверждение утверждения не установлено."


@dataclass
class Result:
    text: str
    kind: str = "answer"
    executed_actions: list[dict] = field(default_factory=list)
    sources: list[Source] = field(default_factory=list)
    trace_id: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    debug: dict = field(default_factory=dict)
    title: str = ""
    subtitle: str = ""
    components: list[dict] = field(default_factory=list)

    def snapshot(self):
        return asdict(self)


def note_source(hit):
    chunk_id = getattr(hit, "chunk_id", None)
    return Source(
        id=f"N{chunk_id if chunk_id is not None else hit.note_id}",
        kind="Личная заметка",
        title=getattr(hit, "title", None) or f"Запись {hit.note_id}",
        text=hit.text,
        date=hit.created_at,
        url=hit.url,
        note_id=hit.note_id,
        chunk_id=chunk_id,
        bm25_rank=getattr(hit, "bm25_rank", None),
        vector_rank=getattr(hit, "vector_rank", None),
        cosine_distance=getattr(hit, "cosine_distance", None),
        rrf=hit.score,
        matched_by=hit.matched_by,
    )
