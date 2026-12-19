"""PostgreSQL helpers: a small connection pool and three easy functions."""
from contextlib import contextmanager
import re

from psycopg2 import pool
from psycopg2.extras import RealDictCursor

from config import Config

_pool = None
_ID_TABLES = {"users", "hospitals", "ambulances", "junctions", "requests", "junction_alerts", "events"}


def init_pool(pool_size=10):
    global _pool
    if _pool is None:
        _pool = pool.ThreadedConnectionPool(
            minconn=1,
            maxconn=pool_size,
            host=Config.DB_HOST,
            port=Config.DB_PORT,
            user=Config.DB_USER,
            password=Config.DB_PASSWORD,
            dbname=Config.DB_NAME,
            sslmode=Config.DB_SSLMODE,
        )
    return _pool


@contextmanager
def cursor():
    """Use as:  with db.cursor() as cur: ...   (commits on success, rolls back on error)."""
    conn = init_pool().getconn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        init_pool().putconn(conn)


def fetch_all(sql, params=()):
    with cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_one(sql, params=()):
    with cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def run(sql, params=()):
    """INSERT / UPDATE / DELETE. Returns the new row id (for INSERT)."""
    with cursor() as cur:
        match = re.match(r"\s*INSERT\s+INTO\s+([a-z_]+)", sql, re.IGNORECASE)
        returns_id = bool(match and match.group(1).lower() in _ID_TABLES)
        if returns_id:
            sql = sql.rstrip().rstrip(";") + " RETURNING id"
        cur.execute(sql, params)
        if returns_id:
            return cur.fetchone()["id"]
