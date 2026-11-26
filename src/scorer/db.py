"""Database connections. The writer role owns the tables; the agent's SQL tool
uses scorer_ro, which can only read and is cut off after 5 s."""
import os
from importlib import resources

import psycopg

DATABASE_URL = os.environ.get("SCORER_DATABASE_URL", "postgres://scorer@127.0.0.1:5432/scorer?sslmode=disable")
READONLY_URL = os.environ.get("SCORER_READONLY_URL", DATABASE_URL.replace("://scorer@", "://scorer_ro@", 1))


def connect(url: str = DATABASE_URL, **kw) -> psycopg.Connection:
    return psycopg.connect(url, **kw)


def sql_file(name: str) -> str:
    return resources.files("scorer").joinpath(name).read_text()


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(sql_file("schema.sql"))
    conn.commit()


def rebuild_views(conn: psycopg.Connection) -> None:
    conn.execute(sql_file("views.sql"))
    conn.execute(sql_file("entities.sql"))
    conn.commit()
