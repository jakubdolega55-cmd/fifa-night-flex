"""Opt-in integration test: only a disposable PostgreSQL test DB, no production URL."""
import os,sys,uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
url=os.environ['FIFA_TEST_POSTGRES_URL']
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
assert conninfo_to_dict(url).get('dbname')=='fifa_r43_test', 'Use disposable fifa_r43_test DB only'
schema='r43_'+uuid.uuid4().hex
with psycopg.connect(url,autocommit=True) as c:c.execute(f'CREATE SCHEMA {schema}')
# Set the isolated schema on explicit test connections.
from database import Database
from awards_cache import revision
from contextlib import contextmanager
from psycopg.rows import dict_row
class TestDatabase(Database):
    def __init__(self):self.url=url+'#'+schema;self.is_postgres=True
    @contextmanager
    def connect(self):
        with psycopg.connect(make_conninfo(url,options=f'-c search_path={schema}'),row_factory=dict_row) as c:yield c
try:
    d=TestDatabase();other=TestDatabase();d.init_schema();other.init_schema()
    r=revision(d)
    with other.connect() as c:c.execute("INSERT INTO players (id,name,normalized_name,created_at) VALUES ('r43','Test','test','2026-01-01')")
    assert revision(d)!=r
    r=revision(d)
    try:
        with other.connect() as c:
            c.execute("UPDATE players SET name='Rollback' WHERE id='r43'")
            raise RuntimeError('rollback')
    except RuntimeError:pass
    assert revision(d)==r
    with other.connect() as c:c.execute("DELETE FROM players WHERE id='r43'")
    assert revision(d)!=r
    print('PASS PostgreSQL R43 migration, cross-connection revision and rollback')
finally:
    with psycopg.connect(url,autocommit=True) as c:c.execute(f'DROP SCHEMA {schema} CASCADE')
