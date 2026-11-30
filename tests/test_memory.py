import asyncio

from personal_ai.retrieval import Retrieval
from personal_ai.storage import Storage


class Embeddings:
    signature = "fake/qwen-test/revision-1/query-prompt-v1/normalized"

    async def embed(self, texts, query=False):
        return [
            [1.0, 0.1] if any(word in text.lower() for word in ("пёс", "собак")) else [0.1, 1.0]
            for text in texts
        ]


def test_notes_persist_deduplicate_link_reply_and_chunk(tmp_path):
    path = tmp_path / "memory.sqlite3"
    db = Storage(path)
    original, created = db.save_note(1, 10, "Переслано: проект https://example.org", forwarded=True)
    assert created
    assert db.save_note(1, 10, "дубль") == (original, False)
    reply, _ = db.save_note(1, 11, "Пометка " + "важная деталь " * 300, 10)
    count = db.conn.execute("SELECT count(*) FROM chunks WHERE note_id=?", (reply,)).fetchone()[0]
    assert count > 1
    db.close()
    db = Storage(path)
    notes = db.history()
    assert len(notes) == 2
    assert notes[0]["forwarded"] == 1
    assert notes[1]["reply_to_note_id"] == original
    assert notes[0]["url"] == "https://example.org"
    db.close()


def test_hybrid_search_uses_real_fts_vec_and_rrf(tmp_path):
    async def run():
        db = Storage(tmp_path / "memory.sqlite3")
        dog, _ = db.save_note(1, 1, "Собака любит гулять у реки")
        db.save_note(1, 2, "Кофе утром и важная встреча")
        retrieval = Retrieval(db, Embeddings())
        assert await retrieval.index_pending() == 2
        lexical = await retrieval.search("собака")
        assert lexical[0].note_id == dog
        assert lexical[0].matched_by == ("lexical", "semantic")
        semantic = await retrieval.search("пёс")
        assert semantic[0].note_id == dog
        assert semantic[0].matched_by == ("semantic",)
        assert db.conn.execute("SELECT vec_version()").fetchone()[0]
        db.close()

    asyncio.run(run())


def test_failed_embedder_preserves_notes_and_fts(tmp_path):
    class Broken(Embeddings):
        async def embed(self, texts, query=False):
            raise ConnectionError("offline")

    async def run():
        db = Storage(tmp_path / "memory.sqlite3")
        note, _ = db.save_note(1, 1, "Русская заметка про поездку")
        retrieval = Retrieval(db, Broken())
        assert await retrieval.index_pending() == 0
        assert retrieval.status == "fts_only"
        assert (await retrieval.search("поездку"))[0].note_id == note
        assert db.conn.execute("SELECT index_status FROM chunks").fetchone()[0] == "pending"
        retrieval.embedder = Embeddings()
        assert await retrieval.index_pending() == 1
        retrieval.embedder = Broken()
        assert (await retrieval.search("поездку"))[0].note_id == note
        assert retrieval.status == "fts_only"
        reason = retrieval.degraded_reason
        assert await retrieval.index_pending() == 0
        assert retrieval.status == "fts_only" and retrieval.degraded_reason == reason
        retrieval.embedder = Embeddings()
        await retrieval.search("поездку")
        assert retrieval.status == "ready" and retrieval.degraded_reason is None
        db.close()

    asyncio.run(run())


def test_incompatible_index_requires_explicit_rebuild_without_data_loss(tmp_path):
    class Changed(Embeddings):
        signature = "new-provider/new-model/revision-2/prep-v2"

        async def embed(self, texts, query=False):
            return [[1.0, 0.0, 0.1] for _ in texts]

    async def run():
        db = Storage(tmp_path / "memory.sqlite3")
        note, _ = db.save_note(1, 1, "Память о прогулке")
        old = Retrieval(db, Embeddings())
        await old.index_pending()
        retrieval = Retrieval(db, Changed())
        assert retrieval.status == "incompatible"
        assert (await retrieval.search("прогулке"))[0].matched_by == ("lexical",)
        assert await retrieval.index_pending() == 0
        assert await retrieval.reindex() == 1
        assert retrieval.status == "ready"
        assert db.get_meta("embedding_dimension") == "3"
        assert (await retrieval.search("пёс"))[0].note_id == note
        assert len(db.history()) == 1
        db.close()

    asyncio.run(run())


def test_same_model_changed_dimension_disables_semantic_search(tmp_path):
    class DifferentDimensions(Embeddings):
        async def embed(self, texts, query=False):
            return [[1.0, 0.0, 0.1] for _ in texts]

    async def run():
        db = Storage(tmp_path / "memory.sqlite3")
        db.save_note(1, 1, "Заметка для поиска")
        await Retrieval(db, Embeddings()).index_pending()
        retrieval = Retrieval(db, DifferentDimensions())
        hits = await retrieval.search("заметка")
        assert retrieval.status == "incompatible"
        assert hits[0].matched_by == ("lexical",)
        db.close()

    asyncio.run(run())
