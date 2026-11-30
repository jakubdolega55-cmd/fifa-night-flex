"""Portable application-data snapshot. No credentials, no live restore endpoint."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime, timezone

TABLES = ('players','app_settings','tournaments','tournament_players','matches',
          'flex_tournament_meta','flex_match_sources','team_scorers','footballer_rosters',
          'match_scorers','footballer_aliases','match_events','match_summary_stats',
          'tournament_absences','flex_live_events')
FORMAT = 'fifa-night-data-v1'

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')

def snapshot(db):
    with db.connect() as conn:
        if db.is_postgres:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        else:
            conn.execute('BEGIN')
        tables = {}
        for name in TABLES:
            cur = conn.execute(f'SELECT * FROM {name}')
            columns = [d[0] for d in cur.description]
            rows = sorted((dict(r) for r in cur.fetchall()), key=canonical)
            tables[name] = {'columns': columns, 'rows': rows}
    payload = {'format': FORMAT, 'created_at': datetime.now(timezone.utc).isoformat(), 'tables': tables}
    return canonical({'payload': payload, 'sha256': hashlib.sha256(canonical(payload)).hexdigest()})

def read_snapshot(data):
    envelope = json.loads(data)
    payload = envelope['payload']
    if envelope['sha256'] != hashlib.sha256(canonical(payload)).hexdigest():
        raise ValueError('Backup checksum mismatch')
    if payload['format'] != FORMAT or set(payload['tables']) != set(TABLES):
        raise ValueError('Unsupported backup format or incomplete tables')
    return payload

def restore_sqlite(data, destination):
    """Restore into a NEW offline file only; publish only after full verification."""
    from database import Database
    payload = read_snapshot(data)
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError('Refusing to overwrite an existing database')
    fd, tmp = tempfile.mkstemp(prefix='.fifa-restore-', suffix='.db', dir=destination.parent)
    os.close(fd)
    try:
        db = Database.__new__(Database)
        db.url = None; db.is_postgres = False; db.sqlite_path = Path(tmp)
        db.init_schema()
        with db.connect() as conn:
            for name in reversed(TABLES):
                conn.execute(f'DELETE FROM {name}')
            for name in TABLES:
                entry = payload['tables'][name]
                columns = [d[0] for d in conn.execute(f'SELECT * FROM {name} LIMIT 0').description]
                if set(columns) != set(entry['columns']) or len(columns) != len(entry['columns']):
                    raise ValueError(f'Schema mismatch: {name}')
                # SQL identifiers originate exclusively from our initialized schema.
                rows = entry['rows']
                if any(set(r) != set(columns) for r in rows):
                    raise ValueError(f'Invalid row: {name}')
                conn.executemany(f'INSERT INTO {name} ({", ".join(columns)}) VALUES ({", ".join("?" for _ in columns)})',
                                 [tuple(r[c] for c in columns) for r in rows])
            if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('SQLite integrity check failed')
        restored = read_snapshot(snapshot(db))['tables']
        for name in TABLES:
            if restored[name]['rows'] != payload['tables'][name]['rows']:
                raise ValueError(f'Round-trip mismatch: {name}')
        os.link(tmp, destination)  # atomic no-overwrite publication, same filesystem
        return {name: len(payload['tables'][name]['rows']) for name in TABLES}
    finally:
        Path(tmp).unlink(missing_ok=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    export = sub.add_parser('export'); export.add_argument('file', type=Path)
    restore = sub.add_parser('restore-sqlite'); restore.add_argument('file', type=Path); restore.add_argument('destination', type=Path)
    args = parser.parse_args()
    if args.command == 'export':
        from database import Database
        db = Database()
        # No init_schema or other mutations on the source.
        data = snapshot(db)
        with args.file.open('xb') as f:
            f.write(data)
        print('Export OK')
    else:
        print(restore_sqlite(args.file.read_bytes(), args.destination))

if __name__ == '__main__':
    main()
