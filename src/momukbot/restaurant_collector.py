"""Fill gaps in restaurant evidence using Momukbot's Naver provider."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from momukbot.config import get_settings, load_env
from momukbot.restaurant_knowledge import DEFAULT_DB
from momukbot.search.naver import NaverBlogEvidenceProvider


def targets(db, area, limit):
    return db.execute("""
        SELECT p.id, p.name, a.id, a.name FROM places p JOIN areas a ON a.id=p.area_id
        WHERE a.name=? AND NOT EXISTS (
            SELECT 1 FROM place_evidence e WHERE e.place_id=p.id AND e.decision='matched'
        )
        ORDER BY p.name, p.id LIMIT ?
    """, (area, limit)).fetchall()


def compact(value):
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def collect(db, provider, area, limit):
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    retry_before = (now - timedelta(days=7)).isoformat()
    db.execute("""
        CREATE TABLE IF NOT EXISTS evidence_collection_attempts (
          place_id TEXT PRIMARY KEY REFERENCES places(id),
          attempted_at TEXT NOT NULL, status TEXT NOT NULL
        )
    """)
    results = []
    for place_id, name, area_id, area_name in targets(db, area, -1):
        if len(results) >= limit:
            break
        with db:
            claimed = db.execute("""
                INSERT INTO evidence_collection_attempts VALUES (?, ?, 'started')
                ON CONFLICT(place_id) DO UPDATE SET
                  attempted_at=excluded.attempted_at, status='started'
                WHERE attempted_at < ?
            """, (place_id, stamp, retry_before)).rowcount
        if not claimed:
            continue
        query = f"{area_name} {name}"
        try:
            items = provider.collect_blog_evidence(query, area_name, name, 10, 10)
        except Exception:
            with db:
                db.execute("UPDATE evidence_collection_attempts SET status='failed' WHERE place_id=?", (place_id,))
            raise
        linked = 0
        with db:
            for item in items:
                match_text = compact(f"{item.title} {item.summary}")
                if len(compact(name)) < 3 or compact(name) not in match_text or compact(area_name) not in match_text:
                    continue
                db.execute("""
                    INSERT INTO evidence_items
                      (id, provider, url, title, snippet, author, collected_at, query_text, area_id)
                    VALUES (?, 'naver_blog', ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(provider, url) DO NOTHING
                """, (str(uuid4()), item.url, item.title, item.summary, item.blogger, stamp, query, area_id))
                linked += db.execute("""
                    INSERT INTO place_evidence (id, place_id, evidence_item_id, match_type, score, decision, created_at)
                    SELECT ?, ?, id, 'name_and_area', 0.5, 'matched', ?
                    FROM evidence_items WHERE provider='naver_blog' AND url=?
                    ON CONFLICT(place_id, evidence_item_id) DO NOTHING
                """, (str(uuid4()), place_id, stamp, item.url)).rowcount
            db.execute("UPDATE evidence_collection_attempts SET status=? WHERE place_id=?",
                       ("linked" if linked else "no_match", place_id))
        results.append({"place": name, "linked": linked})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--area", required=True)
    parser.add_argument("--limit", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    mode = "rw" if args.apply else "ro"
    with closing(sqlite3.connect(args.db.resolve().as_uri() + f"?mode={mode}", uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        if args.apply:
            load_env()
            provider = NaverBlogEvidenceProvider(get_settings())
            if not provider.configured:
                parser.error("Configure Momukbot's Naver credentials before using --apply")
            result = collect(db, provider, args.area, args.limit)
        else:
            result = [{"query": f"{area} {name}"} for _, name, _, area in targets(db, args.area, args.limit)]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
