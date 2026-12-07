"""R45-A: real scan/save API with mocked vision; no external AI or production DB."""
import os,sys,tempfile,types,asyncio
from pathlib import Path
from io import BytesIO
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_r45a_'));sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None)
os.environ['ADMIN_PASSWORD']='test-admin';os.environ['MOBILE_TOKEN_SECRET']='test-secret'
try: import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try: import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rows=types.ModuleType('psycopg.rows');rows.dict_row=object();ps.rows=rows;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rows
from fastapi.testclient import TestClient
from fastapi import HTTPException
from PIL import Image
import mobile_api as api
D=api.db;D.init_schema();client=TestClient(api.app)

def row(typ,minute,side,name,confidence='high',indices=None):
    return {'event_type':typ,'minute':minute,'stoppage':None,'minute_label':str(minute),'side':side,'player':name,'own_goal_by':None,'related_player':None,'credited_side':side if typ=='normal_goal' else 'unknown','image_indices':indices or [1],'confidence':confidence}

def scan(events):
    return {'left_label':'Arsenal','right_label':'Manchester City','score_left':1,'score_right':0,'score_confidence':'high','match_clock':'FT','events':events,'event_list_complete':True,'needs_more_images':False,'notes':[], 'left_participant_slot':'home','right_participant_slot':'away','mapping_confidence':'high','shootout_left':None,'shootout_right':None}

# Team/side, minute, source image and a unique name are all necessary for automatic correction.
main=scan([row('yellow_card',25,'left','Saliba'),row('yellow_card',30,'right','Rodri'),row('yellow_card',39,'right','Rodri'),row('own_goal',60,'left','Other'),row('yellow_card',80,'left','A. Test')])
check={'cards':[row('red_card',25,'left','Saliba'),row('yellow_card',30,'right','Rodri'),row('yellow_card',39,'right','Rodri'),row('red_card',60,'left','Other'),row('red_card',80,'left','A. Test',confidence='low')]}
assert api._apply_card_recheck(main,check)==1
assert [e['event_type'] for e in main['events']]==['red_card','yellow_card','yellow_card','own_goal','yellow_card']
for competing in [[row('red_card',25,'right','Saliba')],[row('red_card',25,'left','Saliba',indices=[2])],[row('red_card',25,'left','Saliba'),row('yellow_card',25,'left','Saliba')]]:
    m=scan([row('yellow_card',25,'left','Saliba')]);assert api._apply_card_recheck(m,{'cards':competing})==0
print('PASS independent card check / no conversion of own goals, double yellows, uncertain or conflicting rows')

# Full preview: high-confidence unknown player is not blocked by a partial local squad.
tid=D.create_duel(['A','B'],['Arsenal','Manchester City'],game_version='FC27')
url=f'/api/v1/tournaments/{tid}/matches/1';calls=[]
async def mocked(prepared,prompt,schema,schema_name,**kw):
    calls.append(schema_name)
    if schema_name=='ea_fc_screen_classifier_summary':
        data={'screens':[{'image_index':1,'screen_type':'events','confidence':'high'}],'summary':{'present':False}}
    elif schema_name=='ea_fc_match_scan':
        data=scan([row('normal_goal',12,'left','M. Newplayer'),row('yellow_card',25,'left','Saliba')])
    elif schema_name=='ea_fc_card_recheck':
        data={'cards':[row('red_card',25,'left','Saliba')]}
    else: raise AssertionError(schema_name)
    return data,{'usage':{'input_tokens':10,'output_tokens':5,'total_tokens':15}},1
api._openai_structured_vision=mocked
buf=BytesIO();Image.new('RGB',(32,32)).save(buf,format='JPEG')
r=client.post(url+'/scan-preview',files=[('images',('events.jpg',buf.getvalue(),'image/jpeg'))]);assert r.status_code==200,r.text
out=r.json();fn=out['result']['fifa_night'];events=fn['events'];assert fn['goal_validation']['complete'],fn
assert events[0]['footballer_resolution']['status']=='observed',events
assert events[1]['event_type']=='red_card',events
assert out['result']['card_recheck']=={'completed':True,'corrected_rows':1}
assert set(calls)=={'ea_fc_screen_classifier_summary','ea_fc_match_scan','ea_fc_card_recheck'} and out['usage']['total_tokens']==45,out
assert D.resolve_footballer_name('FC27','Arsenal','M. Newplayer')['status']=='unresolved'
# Explicit operator edit preserves raw OCR name and only teaches the alias after save.
events[0]['footballer_name']='Martin Newplayer';events[0]['footballer_confirmed']=True
r=client.post(url+'/result',json={'home_score':1,'away_score':0,'events':events});assert r.status_code==200,r.text
assert D.resolve_footballer_name('FC27','Arsenal','M. Newplayer')['name']=='Martin Newplayer'
with D.connect() as c:
    assert D._fetchone(c,'SELECT event_type FROM match_events WHERE tournament_id=? AND event_order=2',(tid,))['event_type']=='red_card'
print('PASS preview + accepted unknown name + red correction + alias learned only after result')

# A correction must not create an alias in another club after changing the assigned participant.
D.learn_saved_event_names('FC27','Manchester City',{'event_type':'normal_goal','footballer_name':'Martin Newplayer','footballer_resolution':{'raw':'M. Newplayer','team':'Arsenal'}})
assert D.resolve_footballer_name('FC27','Manchester City','M. Newplayer')['status']=='unresolved'
ctx={'game_version':'FC27','participants':[{'slot':'home','player_id':'h','team':'Arsenal'},{'slot':'away','player_id':'a','team':'Manchester City'}]}
for name,conf in [('Erling Haaland','high'),('Unreadable Name','low')]:
    x=api._resolve_scan_footballer_names(api._map_scan_to_fifa_context(scan([row('normal_goal',12,'left',name,conf)]),ctx),ctx)
    assert not x['fifa_night']['goal_validation']['complete'],x
D.learn_saved_event_names('FC27','Arsenal',{'event_type':'normal_goal','footballer_name':'Unreadable Name','footballer_confirmed':True,'footballer_resolution':{'raw':'Unreadable Name','status':'unresolved','team':'Arsenal'}})
assert D.resolve_footballer_name('FC27','Arsenal','Unreadable Name')['status']=='remembered'
print('PASS genuine wrong-team / low-confidence review, saved explicit confirmation and no cross-club alias poisoning')
async def fail(*a,**k):raise HTTPException(504,'timeout')
api._openai_structured_vision=fail
assert asyncio.run(api._recheck_card_icons([]))==({},{},0)
print('PASS card verification fallback on service error')
