"""Revision-checked, process-local cache for read-only Awards views (R43-A).

The revision is updated in the same transaction as the source data. A separate
process (Streamlit/API) therefore sees invalidation without a network service.
Gala/season-closing paths deliberately keep using the uncached calculation.
"""
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from uuid import uuid4

# Include aliases/rosters: historical scorer names can be resolved dynamically.
TABLES = ('players', 'app_settings', 'tournaments', 'tournament_players', 'matches',
          'flex_tournament_meta', 'flex_match_sources', 'team_scorers',
          'footballer_rosters', 'match_scorers', 'footballer_aliases',
          'match_events', 'match_summary_stats')
_CACHE = OrderedDict()
_LOCK = RLock()


def init_revision(db, conn):
    conn.execute('CREATE TABLE IF NOT EXISTS flex_stats_revision (id INTEGER PRIMARY KEY, epoch TEXT NOT NULL, revision BIGINT NOT NULL)')
    conn.execute(db._sql('INSERT INTO flex_stats_revision (id,epoch,revision) VALUES (1,?,0) ON CONFLICT(id) DO NOTHING'), (uuid4().hex,))
    if db.is_postgres:
        conn.execute('''CREATE OR REPLACE FUNCTION flex_bump_stats_revision() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                UPDATE flex_stats_revision SET revision=revision+1 WHERE id=1;
                RETURN NULL;
            END; $$''')
        for table in TABLES:
            # Static identifiers only. Check table + trigger in the active schema.
            conn.execute(f'''DO $$ BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid='{table}'::regclass
                               AND tgname='flex_stats_revision_change') THEN
                    CREATE TRIGGER flex_stats_revision_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
                    ON {table} FOR EACH STATEMENT EXECUTE FUNCTION flex_bump_stats_revision();
                END IF;
            END; $$''')
    else:
        for table in TABLES:
            for op in ('INSERT','UPDATE','DELETE'):
                conn.execute(f'''CREATE TRIGGER IF NOT EXISTS flex_rev_{table}_{op.lower()}
                    AFTER {op} ON {table} BEGIN
                    UPDATE flex_stats_revision SET revision=revision+1 WHERE id=1;
                    END''')


def revision(db):
    with db.connect() as conn:
        row = db._fetchone(conn, 'SELECT epoch,revision FROM flex_stats_revision WHERE id=1')
    return (row['epoch'], int(row['revision'])) if row else None


def read_awards(db, year):
    year = int(year)
    # UTC year is part of the key because the current season scope changes at New Year.
    key = (str(db.url) if db.is_postgres else str(db.sqlite_path.resolve()), year, datetime.now(timezone.utc).year)
    with _LOCK:
        before = revision(db)
        cached = _CACHE.get(key)
        if before is not None and cached is not None and cached[0] == before:
            _CACHE.move_to_end(key)
            return deepcopy(cached[1])
        # If data changed during computation (or the first season was initialized),
        # recompute once. Never publish a mixed-revision response into the cache.
        for _ in range(2):
            value = db.annual_awards(year)
            after = revision(db)
            if before is not None and after == before:
                _CACHE[key] = (after, deepcopy(value))
                _CACHE.move_to_end(key)
                while len(_CACHE) > 16:
                    _CACHE.popitem(last=False)
                break
            before = after
        return value
