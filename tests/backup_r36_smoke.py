import os,sys,tempfile,types,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_backup_r36_'));sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None)
try: import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try: import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rows=types.ModuleType('psycopg.rows');rows.dict_row=object();ps.rows=rows;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rows
from database import Database
from backup_data import snapshot, restore_sqlite, read_snapshot, TABLES
D=Database();D.init_schema()
tid=D.create_duel(['Żółw','Gracz B'],['Arsenal','Bayern Monachium'],game_version='FC27')
D.save_result(tid,1,3,1)
D.upsert_match_summary_stats(tid,1,'FC27','test',{'home':{'expected_goals':2.3},'away':{'expected_goals':1.0},'usable_for_awards':True})
with D.connect() as c:
    c.execute('INSERT INTO app_settings(key,value) VALUES (?,?)',('backup_test','{"season":2}'))
    c.execute('INSERT INTO flex_live_events(id,tournament_id,kind,payload_json,created_at) VALUES (?,?,?,?,?)',('backup_event',tid,'test','{}','2026-11-30'))
raw=snapshot(D);assert set(read_snapshot(raw)['tables'])==set(TABLES)
assert b'backup_test' in raw and 'Żółw'.encode() in raw
out=Path('restored.db');counts=restore_sqlite(raw,out);assert counts['matches']==1 and counts['match_summary_stats']==1
R=Database();R.sqlite_path=out
assert read_snapshot(snapshot(R))['tables']==read_snapshot(raw)['tables']
assert R.match_summary_stats(tid,1)['stats']['home']['expected_goals']==2.3
before=out.read_bytes()
try: restore_sqlite(raw,out);raise AssertionError('overwrite allowed')
except FileExistsError: pass
assert out.read_bytes()==before
bad=json.loads(raw);bad['payload']['tables']['players']['rows'].clear()
try: restore_sqlite(json.dumps(bad),Path('bad.db'));raise AssertionError('corruption accepted')
except ValueError: pass
assert not Path('bad.db').exists()
source=(ROOT/'app.py').read_text();assert 'if not controller_access() or not admin_password():' in source and 'if not admin_ok(pwd):' in source
print('BACKUP R36 ROUND TRIP / CHECKSUM / NO OVERWRITE PASS')
