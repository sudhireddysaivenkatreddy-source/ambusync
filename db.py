"""MySQL helpers: a small connection pool and three easy functions."""
from contextlib import contextmanager

import mysql.connector
from mysql.connector import pooling

from config import Config

_pool = None


def init_pool(pool_size=10):
    global _pool
    if _pool is None:
        _pool = pooling.MySQLConnectionPool(
            pool_name="ambusync",
            pool_size=pool_size,
            host=Config.DB_HOST,
            port=Config.DB_PORT,
            user=Config.DB_USER,
            password=Config.DB_PASSWORD,
            database=Config.DB_NAME,
            charset="utf8mb4",
            autocommit=False,
        )
    return _pool


@contextmanager
def cursor():
    """Use as:  with db.cursor() as cur: ...   (commits on success, rolls back on error)."""
    conn = init_pool().get_connection()
    cur = conn.cursor(dictionary=True)
    try:
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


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
        cur.execute(sql, params)
        return cur.lastrowid
