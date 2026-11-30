"""R34: successful mocked vision previews remain read-only; result commits atomically."""
import os,sys,tempfile,types
from pathlib import Path
from io import BytesIO
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_r34_'));sys.path.insert(0,str(ROOT))
os.environ.pop('DATABASE_URL',None)
os.environ['ADMIN_PASSWORD']='test-admin';os.environ['MOBILE_TOKEN_SECRET']='test-secret'
try: import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try: import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rows=types.ModuleType('psycopg.rows');rows.dict_row=object();ps.rows=rows;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rows
from fastapi.testclient import TestClient
from PIL import Image
import mobile_api as api
from summary_validation import clean_summary
D=api.db;D.init_schema();client=TestClient(api.app)
for h,a in [(55,45),(55,44),(55,46)]:
    clean,issues=clean_summary({'home':{'possession':h,'shots':-1,'expected_goals':-2},'away':{'possession':a},'usable_for_awards':True})
    assert clean['home']['possession']==h and clean['away']['possession']==a and clean['home']['shots']==1 and clean['home']['expected_goals']==2
for h,a in [(60,50),(100,50)]:
    clean,issues=clean_summary({'home':{'possession':h,'shots':3},'away':{'possession':a},'usable_for_awards':True})
    assert clean['home']['possession'] is None and clean['away']['possession'] is None and clean['home']['shots']==3 and 'possession:sum' in issues
clean,issues=clean_summary({'home':{'possession':120,'shots':1.5,'expected_goals':float('nan')},'away':{},'usable_for_awards':True})
assert not clean['usable_for_awards'] and all(v is None for v in clean['home'].values())
print('SUMMARY VALIDATION PASS')

def create():
    return D.create_duel(['R34 A','R34 B'],['Arsenal','Bayern Monachium'],game_version='FC27')

tid=create();no=1
calls=[]
async def mocked(prepared,prompt,schema,schema_name,**kw):
    calls.append(schema_name)
    second=schema_name=='ea_fc_summary_recheck'
    return {'screens':[{'image_index':1,'screen_type':'summary','confidence':'high'}], 'summary':{
        'present':True,'source_image_indices':[1],'left_participant_slot':'away','right_participant_slot':'home',
        'mapping_confidence':'high','summary_confidence':'high','possession_left':45 if second else 60,'possession_right':55 if second else 50,
        'expected_goals_left':1.0,'expected_goals_right':3.1,'shots_left':4,'shots_right':12,'fouls_left':1,'fouls_right':0,
        'raw_metrics':[],'notes':[]}}, {'usage':{'input_tokens':10,'output_tokens':5}},10
api._openai_structured_vision=mocked
bio=BytesIO();Image.new('RGB',(32,32)).save(bio,format='JPEG');raw=bio.getvalue()
url=f'/api/v1/tournaments/{tid}/matches/{no}'
r=client.post(url+'/scan-preview',files=[('images',('summary.jpg',raw,'image/jpeg'))]);assert r.status_code==200,r.text
assert calls==['ea_fc_screen_classifier_summary','ea_fc_summary_recheck'],calls
preview=r.json()['summary_preview'];assert preview['stats']['home']['possession']==55
assert r.json()['summary_saved_to_database'] is False and D.match_summary_stats(tid,no) is None
r=client.post(url+'/result',json={'home_score':3,'away_score':1,'summary_preview':preview});assert r.status_code==200,r.text
assert D.match_summary_stats(tid,no)['stats']['home']['expected_goals']==3.1
r=client.post(url+'/scan-preview',files=[('images',('summary.jpg',raw,'image/jpeg'))]);assert r.status_code==409,r.text
assert D.match_summary_stats(tid,no)['stats']['home']['expected_goals']==3.1
assert D.undo_last_result(tid)==1 and D.match_summary_stats(tid,no) is None
# A manual replay does not resurrect a stale Summary.
D.save_result(tid,no,2,1);assert D.match_summary_stats(tid,no) is None
print('PREVIEW / RETRY / COMMIT / UNDO PASS')
# Archived deletion removes even historical orphan data for that tournament.
D.upsert_match_summary_stats(tid,no,'FC27','test',preview['stats'])
with D.connect() as c:
    c.execute(D._sql('INSERT INTO flex_live_events (id,tournament_id,kind,payload_json,created_at) VALUES (?,?,?,?,?)'),('evt',tid,'test','{}','2026-01-01'))
D.delete_archived_tournament(tid)
assert D.match_summary_stats(tid,no) is None
with D.connect() as c: assert not D._fetchall(c,'SELECT * FROM flex_live_events WHERE tournament_id=?',(tid,))
print('ARCHIVE CLEANUP PASS')
