from __future__ import annotations

import pytest

from syvrio.backend.modules.memory.repo.store import MemoryStore
from syvrio.backend.modules.memory.retrieval import KeywordRetriever, tokenize

pytestmark = pytest.mark.retrieval


def seed(tmp_path):
    store = MemoryStore(tmp_path)
    store.append("preferences", "喜欢清淡、像茶的风味")
    store.append("career", "目前在找后端和 Agent 方向的工作")
    store.append("devices", "使用手冲滤纸和磨豆机")
    return store


def test_search_finds_keyword(tmp_path):
    store = seed(tmp_path)
    hits = KeywordRetriever(store).search("清淡")
    assert len(hits) == 1
    assert hits[0].topic == "general/preferences"
    assert "清淡" in hits[0].text


@pytest.mark.parametrize("count", [1, 2, 5])
def test_search_keeps_common_terms_in_small_corpus(tmp_path, count):
    store = MemoryStore(tmp_path)
    for index in range(count):
        store.append("preferences", f"喜欢无糖热饮，合成记录{index}")
    retriever = KeywordRetriever(store)
    hits = retriever.search("饮品偏好 喜欢喝什么 无糖热饮 饮料口味")
    assert len(hits) == count
    assert all(hit.score > 0 for hit in hits)
    assert retriever.search("完全无关的键盘轴体") == []


def test_search_handles_empty_token_corpus_and_subsequent_addition(tmp_path):
    store = MemoryStore(tmp_path)
    store.append("test", "的 了")
    retriever = KeywordRetriever(store)
    assert retriever.search("无糖热饮") == []
    store.append("preferences", "喜欢无糖热饮")
    assert len(retriever.search("无糖热饮")) == 1


def test_search_limit(tmp_path):
    store = MemoryStore(tmp_path)
    for index in range(5):
        store.append("devices", f"设备编号 {index} 可用")
    hits = KeywordRetriever(store).search("设备编号", limit=2)
    assert len(hits) == 2


def test_search_ignores_inactive_entries(tmp_path):
    store = MemoryStore(tmp_path)
    entry = store.append("preferences", "喜欢浓咖啡")
    store.set_status(entry.id, "deprecated")
    assert KeywordRetriever(store).search("浓咖啡") == []


def test_empty_query_returns_nothing(tmp_path):
    store = seed(tmp_path)
    assert KeywordRetriever(store).search("  ") == []


def test_search_sees_new_entries_without_recreating_retriever(tmp_path):
    store = MemoryStore(tmp_path)
    store.append("preferences", "喜欢浓咖啡")
    retriever = KeywordRetriever(store)
    assert retriever.search("浓咖啡")

    store.append("preferences", "喜欢清淡风味")
    hits = retriever.search("清淡")

    assert hits and "清淡" in hits[0].text


def test_tokenize_drops_punctuation():
    tokens = tokenize("apartment, budget.")

    assert "apartment" in tokens
    assert "budget" in tokens
    assert "," not in tokens
    assert "." not in tokens


def test_bigram_coverage_distinguishes_hit_from_noise():
    from syvrio.backend.modules.memory.retrieval.matching import bigram_coverage

    assert bigram_coverage("法压壶", "咖啡器具包括法压壶、分享壶和电子秤") == 1.0
    # 虚匹配：查询与干扰项只有零星 bigram 重叠
    assert bigram_coverage("投递了多少份申请", "申请里的经历的措辞改了很多遍") < 0.3
    assert bigram_coverage("coffee", "纯中文条目") == 0.0


def test_hybrid_gates_literal_mismatch():
    # 回归（issue #3）：keyword 虚匹配（干扰项 BM25 高名次）不得拖累 RRF 融合。
    from syvrio.backend.modules.memory.models import SearchHit
    from syvrio.backend.modules.memory.retrieval import HybridRetriever

    class Stub:
        def __init__(self, hits):
            self.hits = hits

        def search(self, query, limit=10, *, snapshot=None):
            return self.hits[:limit]

    query = "投递了多少份申请"
    distractor = SearchHit(text="申请里的经历的措辞改了很多遍", topic="career")
    target = SearchHit(text="上月在活动平台提交申请约 12 场，大多数没有回执", topic="career")
    hybrid = HybridRetriever(Stub([distractor]), Stub([target]))

    hits = hybrid.search(query, 5)
    assert hits[0].text == target.text


def test_hybrid_keeps_keyword_hits_for_non_cjk_query():
    # 非 CJK 查询没有 bigram 信号，字面闸不应把精确命中过滤掉。
    from syvrio.backend.modules.memory.models import SearchHit
    from syvrio.backend.modules.memory.retrieval import HybridRetriever

    class Stub:
        def __init__(self, hits):
            self.hits = hits

        def search(self, query, limit=10, *, snapshot=None):
            return self.hits[:limit]

    target = SearchHit(text="Uses Neovim as the daily editor", topic="devices")
    hybrid = HybridRetriever(Stub([target]), Stub([]))

    hits = hybrid.search("Neovim", 5)
    assert [hit.text for hit in hits] == [target.text]


def test_keyword_token_cache_reuses_unchanged_retokenizes_updates_and_prunes_deleted(monkeypatch):
    from dataclasses import dataclass
    from types import SimpleNamespace

    from syvrio.backend.modules.memory.retrieval import keyword as keyword_module

    @dataclass(frozen=True)
    class Record:
        id: str
        text: str
        index_text: str
        topic: str = "notes"
        timestamp: str = "2026-01-01"
        embedding_text: str = ""

    class Source:
        def __init__(self, rows, revision=1):
            self.rows = rows
            self.revision = revision

        def snapshot(self):
            return SimpleNamespace(records=tuple(self.rows), revision=self.revision)

    calls: list[str] = []
    real_tokenize = keyword_module.tokenize

    def counting_tokenize(text: str) -> tuple[str, ...]:
        calls.append(text)
        return real_tokenize(text)

    monkeypatch.setattr(keyword_module, "tokenize", counting_tokenize)

    first = Record(id="m1", text="喜欢清淡茶饮", index_text="喜欢清淡茶饮")
    second = Record(id="m2", text="使用手冲滤纸", index_text="使用手冲滤纸")
    source = Source([first, second], revision=1)
    retriever = KeywordRetriever(source)

    assert retriever.search("清淡")[0].id == "m1"
    assert calls == ["清淡", "喜欢清淡茶饮", "使用手冲滤纸"]

    # 新增一条：仅新条目和查询词被分词，m1/m2 直接复用缓存。
    calls.clear()
    third = Record(id="m3", text="喜欢冰美式", index_text="喜欢冰美式")
    source.rows = [first, second, third]
    source.revision = 2
    assert retriever.search("冰美式")[0].id == "m3"
    assert calls == ["冰美式", "喜欢冰美式"]

    # 同 id 内容变更：仅变更条目被重新分词。
    calls.clear()
    updated_second = Record(id="m2", text="使用法压壶冲泡", index_text="使用法压壶冲泡")
    source.rows = [first, updated_second, third]
    source.revision = 3
    assert retriever.search("法压壶")[0].id == "m2"
    assert calls == ["法压壶", "使用法压壶冲泡"]

    # 删除条目且主版本推进：过期 id 从缓存清理。
    calls.clear()
    source.rows = [first, updated_second]
    source.revision = 4
    assert retriever.search("冰美式") == []
    assert calls == ["冰美式"]
    assert set(retriever._doc_cache) == {"m1", "m2"}
    assert set(retriever._committed_docs) == {"m1", "m2"}


def test_keyword_uncommitted_and_stale_snapshots_reuse_cache_without_polluting_index(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from syvrio.backend.infra.persistence.database import transaction
    from syvrio.backend.modules.memory.retrieval import keyword as keyword_module

    store = MemoryStore(tmp_path)
    committed = store.append("preferences", "喜欢清淡乌龙茶")
    retriever = KeywordRetriever(store)
    assert retriever.search("乌龙茶")[0].id == committed.id
    committed_revision = retriever._revision

    calls: list[str] = []
    real_tokenize = keyword_module.tokenize

    def counting_tokenize(text: str) -> tuple[str, ...]:
        calls.append(text)
        return real_tokenize(text)

    monkeypatch.setattr(keyword_module, "tokenize", counting_tokenize)

    # 写事务内 snapshot.revision 为 None：复用分词缓存，不污染共享索引，也不误删已提交缓存。
    with pytest.raises(RuntimeError, match="rollback"):
        with transaction(store.paths):
            temp = store.append("preferences", "临时事务记录抹茶拿铁")
            store.set_status(committed.id, "deprecated")
            tx_snapshot = store.snapshot()
            assert tx_snapshot.revision is None
            assert retriever.search("抹茶拿铁", snapshot=tx_snapshot)[0].id == temp.id
            assert retriever.search("乌龙茶", snapshot=tx_snapshot) == []
            assert committed.id in retriever._doc_cache
            # 第二次检索同一事务快照不应重新分词 temp 条目。
            assert calls.count(temp.index_text) == 1
            raise RuntimeError("rollback")

    # 回滚后共享索引仍停留在已提交版本，不会读到未提交/已回滚数据。
    assert retriever._revision == committed_revision
    assert retriever.search("乌龙茶")[0].id == committed.id
    assert retriever.search("抹茶拿铁") == []

    # 旧版本快照同样不覆盖共享索引，也不误删新版本条目的分词缓存。
    stale = SimpleNamespace(records=(), revision=committed_revision - 1)
    assert retriever.search("乌龙茶", snapshot=stale) == []
    assert retriever._revision == committed_revision
    assert committed.id in retriever._doc_cache


def test_keyword_incremental_bm25_matches_rank_bm25_scores(tmp_path):
    import math

    from rank_bm25 import BM25Okapi

    store = MemoryStore(tmp_path)
    first = store.append("preferences", "喜欢手冲咖啡和清淡乌龙茶")
    second = store.append("preferences", "平时喝无糖乌龙茶，不加奶")
    third = store.append("devices", "使用手冲滤纸和磨豆机制作咖啡")
    retriever = KeywordRetriever(store)
    # 先触发一次初始建索引，再经过增删改检验增量维护与全量 BM25Okapi 完全等价。
    retriever.search("咖啡")
    store.set_status(second.id, "deprecated")
    store.append("preferences", "周末常去喝手冲咖啡，也喜欢冷萃咖啡")

    entries = store.snapshot().records
    corpus = [list(tokenize(entry.index_text)) for entry in entries]
    bm25 = BM25Okapi(corpus, k1=retriever.k1, b=retriever.b)
    frequencies: dict[str, int] = {}
    for document in corpus:
        for token in set(document):
            frequencies[token] = frequencies.get(token, 0) + 1
    bm25.idf = {
        token: math.log1p((len(corpus) - count + 0.5) / (count + 0.5))
        for token, count in frequencies.items()
    }

    for query in ("手冲咖啡", "咖啡 咖啡 滤纸", "乌龙茶"):
        expected_raw = bm25.get_scores(list(tokenize(query)))
        lowered = query.lower()
        expected = {
            entry.id: float(score) + (2.0 if lowered in entry.index_text.lower() else 0.0)
            for entry, score in zip(entries, expected_raw, strict=True)
            if score > 0 or lowered in entry.index_text.lower()
        }
        hits = retriever.search(query, limit=10)
        assert {hit.id for hit in hits} == set(expected)
        for hit in hits:
            assert hit.score == pytest.approx(round(expected[hit.id], 4), abs=1e-9)
    assert first.id in retriever._committed_docs
    assert third.id in retriever._committed_docs
    assert second.id not in retriever._committed_docs


def test_keyword_substring_fallback_and_tie_breaker(tmp_path):
    store = MemoryStore(tmp_path)
    pg = store.append("stack", "线上数据库使用 PostgreSQL")
    older = store.append("notes", "固定短语测试")
    newer = store.append("notes", "固定短语测试")
    retriever = KeywordRetriever(store)

    # 英文子串无 token 重叠时仍应通过子串兜底召回。
    sub_hits = retriever.search("sql", limit=5)
    assert [hit.id for hit in sub_hits] == [pg.id]
    assert sub_hits[0].score == pytest.approx(2.0)

    # 同分时保持后写入优先（index 倒序），limit<=0 返回空。
    tied = retriever.search("固定短语测试", limit=2)
    assert [hit.id for hit in tied] == [newer.id, older.id]
    assert retriever.search("固定短语测试", limit=0) == []


def test_keyword_cold_start_reuses_persisted_token_cache(tmp_path, monkeypatch):
    from syvrio.backend.modules.memory.retrieval import keyword as keyword_module

    store = MemoryStore(tmp_path)
    first = store.append("preferences", "喜欢手冲浅烘埃塞俄比亚耶加雪菲")
    second = store.append("devices", "使用锥形滤杯与手摇磨豆机")

    # 首次冷启动写入 runtime 分词缓存。
    KeywordRetriever(store).search("耶加雪菲")
    assert (store.paths.cache_dir / "keyword-tokens.sqlite3").exists()

    # 新实例冷启动时，已缓存记忆不再调用 jieba 分词；查询本身仍正常分词。
    original_tokenize = keyword_module.tokenize
    seen_texts: list[str] = []

    def spy_tokenize(text: str):
        seen_texts.append(text)
        return original_tokenize(text)

    monkeypatch.setattr(keyword_module, "tokenize", spy_tokenize)
    warm_retriever = KeywordRetriever(store)
    hits = warm_retriever.search("耶加雪菲")
    assert [hit.id for hit in hits] == [first.id]
    assert seen_texts == ["耶加雪菲"]

    # 新增记忆增量分词并写入缓存，同时保留既有记忆检索能力。
    third = store.append("preferences", "也喜欢冷萃乌龙茶")
    hits2 = warm_retriever.search("乌龙茶")
    assert [hit.id for hit in hits2] == [third.id]
    assert second.id in warm_retriever._committed_docs
