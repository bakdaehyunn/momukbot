from contextlib import closing
import sqlite3
from types import SimpleNamespace

from momukbot.restaurant_collector import collect


def test_collection_links_corroborated_evidence_and_cools_down_unmatched_targets():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE areas (id, name);
            CREATE TABLE places (id PRIMARY KEY, name, area_id);
            CREATE TABLE evidence_items (id, provider, url, title, snippet, author,
                collected_at, query_text, area_id, UNIQUE(provider, url));
            CREATE TABLE place_evidence (id, place_id, evidence_item_id, match_type,
                score, decision, created_at, UNIQUE(place_id, evidence_item_id));
            INSERT INTO areas VALUES ('a', 'Mokdong');
            INSERT INTO places VALUES ('1', 'Alpha', 'a'), ('2', 'Beta', 'a');
        """)
        calls = []

        def search(query, *_):
            calls.append(query)
            return [SimpleNamespace(title="Alpha in Mokdong", summary="", blogger="author", url="https://blog.naver.com/example/1")]

        provider = SimpleNamespace(collect_blog_evidence=search)
        assert collect(db, provider, "Mokdong", 2) == [
            {"place": "Alpha", "linked": 1}, {"place": "Beta", "linked": 0},
        ]
        assert collect(db, provider, "Mokdong", 2) == []
        assert calls == ["Mokdong Alpha", "Mokdong Beta"]
