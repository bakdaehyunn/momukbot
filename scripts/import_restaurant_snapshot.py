"""Copy DaLife's restaurant knowledge into a new, independent SQLite file."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3


TABLES = (
    "areas", "places", "evidence_items", "place_evidence", "tags", "place_tags",
    "place_classifications", "place_freshness", "query_ledger", "query_ledger_runs",
    "mobility_zones", "mobility_zone_areas",
)


def copy_snapshot(source: Path, destination: Path) -> dict[str, int]:
    # Reserve the file exclusively; never overwrite an existing database.
    with destination.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(destination.resolve().as_uri(), uri=True)) as db, db:
            db.execute("ATTACH DATABASE ? AS source", (source.resolve().as_uri() + "?mode=ro",))
            db.execute("BEGIN")
            counts = {}
            for table in TABLES:
                schema = db.execute(
                    "SELECT sql FROM source.sqlite_schema WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not schema or not schema[0].upper().startswith("CREATE TABLE "):
                    raise ValueError(f"Missing ordinary source table: {table}")
                db.execute(schema[0])
                db.execute(f'INSERT INTO main."{table}" SELECT * FROM source."{table}"')
                counts[table] = db.execute(f'SELECT count(*) FROM main."{table}"').fetchone()[0]
                for (sql,) in db.execute(
                    "SELECT sql FROM source.sqlite_schema WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                    (table,),
                ).fetchall():
                    db.execute(sql)
            if db.execute("PRAGMA main.foreign_key_check").fetchone():
                raise ValueError("Restaurant snapshot contains broken references")
            if db.execute("PRAGMA main.integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Restaurant snapshot failed integrity check")
        return counts
    except BaseException:
        destination.unlink()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    for table, count in copy_snapshot(args.source, args.destination).items():
        print(f"{table}: {count}")
