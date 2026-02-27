"""Initialize the unified ARCC database"""
import sqlite3
import pathlib

SQL_PATH = pathlib.Path(__file__).parent / "unified_schema.sql"
DB_PATH = pathlib.Path(__file__).parent.parent / "arcc.db"


def main():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    sql = SQL_PATH.read_text(encoding="utf-8")
    with sqlite3.connect(DB_PATH) as cxn:
        cxn.executescript(sql)
    print(f"Created {DB_PATH} from {SQL_PATH.name}")


if __name__ == "__main__":
    main()
