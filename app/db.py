import json
from contextlib import contextmanager # create functions that can be used in a with statement
import psycopg
from psycopg.rows import dict_row # returns rows as dictionaries instead of tuples
from app.config import settings

@contextmanager
def connection():
    url = settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is missing from .env")
    with psycopg.connect(url, row_factory=dict_row, connect_timeout=10) as conn:
        yield conn # not return, use yield (allow to use connection in a with statement)

def audit(conn, actor, tenant, action, detail):
    conn.execute(
        'INSERT INTO audit_events (actor,tenant_id,action,detail) VALUES (%s,%s,%s,%s)',
        (actor, tenant, action, json.dumps(detail))
    )