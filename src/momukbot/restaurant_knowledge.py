"""Inspect the standalone restaurant snapshot without consuming API quota."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from momukbot.config import ROOT


DEFAULT_DB = ROOT / ".local/restaurant-knowledge.sqlite3"


def local_reply(area: str, path: Path = DEFAULT_DB) -> str:
    if not area.strip():
        return "지역을 입력해주세요. 예: /local 목동"
    if not path.is_file():
        return "저장된 맛집 데이터가 아직 준비되지 않았어요."
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = shortlist(db, area.strip())
    if not rows:
        return "이 지역에 저장된 맛집이 없어요."
    lines = [f"{area.strip()} 저장 맛집"]
    for rank, row in enumerate(rows, 1):
        lines.append(f"{rank}. {row['name']} (연결 근거 {row['sources']}건)")
        lines.extend(str(row[key]) for key in ("address", "map_url") if row[key])
    return "\n".join(lines)


EVIDENCE = """
WITH evidence AS (
    SELECT place_id, COUNT(*) AS sources, MAX(score) AS best_match
    FROM place_evidence WHERE decision = 'matched'
    GROUP BY place_id
)
"""


def coverage(db: sqlite3.Connection) -> list[dict]:
    return _rows(db, EVIDENCE + """
        SELECT a.name AS area, COUNT(p.id) AS places, COUNT(e.place_id) AS supported,
               COUNT(p.id) - COUNT(e.place_id) AS missing_evidence
        FROM areas a LEFT JOIN places p ON p.area_id = a.id
        LEFT JOIN evidence e ON e.place_id = p.id
        GROUP BY a.id, a.name ORDER BY missing_evidence DESC, a.name
    """)


def shortlist(db: sqlite3.Connection, area: str, category: str = "", limit: int = 3) -> list[dict]:
    return _rows(db, EVIDENCE + """
        SELECT p.name, p.category, COALESCE(NULLIF(p.road_address, ''), p.address) AS address,
               p.map_url, COALESCE(e.sources, 0) AS sources, e.best_match
        FROM places p JOIN areas a ON a.id = p.area_id
        LEFT JOIN evidence e ON e.place_id = p.id
        WHERE (a.name = ? OR a.normalized_name = ?)
          AND (? = '' OR instr(lower(p.category), lower(?)) > 0)
        ORDER BY e.best_match DESC, min(COALESCE(e.sources, 0), 3) DESC, p.name, p.id
        LIMIT ?
    """, (area, area, category, category, max(1, min(limit, 30))))


def _rows(db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    cursor = db.execute(sql, params)
    return [dict(zip((column[0] for column in cursor.description), row)) for row in cursor]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--area", help="Return ranked places instead of area coverage")
    parser.add_argument("--category", default="")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = shortlist(db, args.area, args.category, args.limit) if args.area else coverage(db)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
