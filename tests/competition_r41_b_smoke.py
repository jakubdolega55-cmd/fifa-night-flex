"""R41-B: season competitions, preview, comparison and historical belt context.
Synthetic data, isolated SQLite. No changes to production DB.
"""
import os,sys,tempfile,types,uuid,json,math
from pathlib import Path
from datetime import datetime,timezone
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_r41_b_'));sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None)
os.environ['ADMIN_PASSWORD']='test-admin';os.environ['MOBILE_TOKEN_SECRET']='test-secret'
try:import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try:import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rs=types.ModuleType('psycopg.rows');rs.dict_row=object();ps.rows=rs;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rs
from fastapi.testclient import TestClient
import mobile_api as api
from database import CLASSIFICATION_DISPLAY_ORDER,AWARD_DISPLAY_ORDER
from rivalry import competition_rows
D=api.db;D.init_schema();client=TestClient(api.app)
year=datetime.now(timezone.utc).year
old=f'{year-1}-12-01';cur=f'{year}-03-01'
with D.connect() as c:
    for pid in 'ABCD':c.execute(D._sql('INSERT INTO players (id,name,normalized_name,created_at) VALUES (?,?,?,?)'),(pid,pid,pid.casefold(),old))
def event(tid,day,status='completed',test=0,champ='A'):
    with D.connect() as c:
        c.execute(D._sql('INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at,completed_at,champion_player_id) VALUES (?,?,?,?,?,?,?,?,?,?)'),(tid,status,status,test,0,'FC27',1,day+'T10:00:00+00:00',day+'T23:00:00+00:00' if status=='completed' else None,champ if status=='completed' else None))
        c.execute(D._sql('INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES (?,?,?,?,?,?,?,?)'),(tid,4,'league4_final','[]','{}','{}',1,0))
        for i,pid in enumerate('ABCD',1):c.execute(D._sql('INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,?,?,?)'),(tid,pid,'Team '+pid,i,1,'L',i))
def match(tid,day,no,h,a,hs,ass,*,status='played',summary=None):
    stamp=f'{day}T{11+no//60:02}:{no%60:02}:00+00:00';winner=h if hs>ass else a if ass>hs else None
    with D.connect() as c:
        c.execute(D._sql('INSERT INTO matches (id,tournament_id,match_no,stage,group_name,home_player_id,away_player_id,home_score,away_score,winner_player_id,played_at,match_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)'),(str(uuid.uuid4()),tid,no,'LEAGUE','L',h,a,hs,ass,winner,stamp,status))
        if summary:
            c.execute(D._sql('INSERT INTO match_summary_stats (tournament_id,match_no,game_version,parser_version,stats_json,confidence_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)'),(tid,no,'FC27','r41-test',json.dumps(summary),'{}',stamp,stamp))
summary={'home':{'expected_goals':1.5,'shots':8,'possession':45,'fouls':1},'away':{'expected_goals':2.5,'shots':11,'possession':55,'fouls':2},'usable_for_awards':True}
event('old',old)
for i in range(1,9):match('old',old,i,'A','B',3,0)
event('current',cur,champ='B')
for i in range(1,13):
    # B beats established favorite A immediately. Includes an actual draw.
    hs,ass=(1,3) if i in (1,2,4,6,8,10,12) else (2,2) if i==5 else (3,1)
    match('current',cur,i,'A','B',hs,ass,summary=summary if i==1 else None)
for i in range(13,22):match('current',cur,i,'C','D',1,0)
match('current',cur,22,'A','B',9,0,status='forfeit')
event('test',f'{year}-03-02',test=1,champ='C');match('test',f'{year}-03-02',1,'C','B',9,0)
# Independent chronological oracle: all historical ELO; only current event contributes
# to season classifications; only the last ten current deltas count toward form.
with D.connect() as c:official=D._official_matches_conn(c)
assert len(official)==29 and all(m['tournament_id']!='test' for m in official)
elo={p:1000. for p in 'ABCD'};upsets={p:0 for p in elo};deltas={p:[] for p in elo}
for m in official:
    h,a=m['home_player_id'],m['away_player_id'];before_h,before_a=elo[h],elo[a]
    actual=1 if m['home_score']>m['away_score'] else 0 if m['home_score']<m['away_score'] else .5
    delta=32*(actual-1/(1+10**((before_a-before_h)/400)))
    if m['tournament_id']=='current':
        deltas[h].append(delta);deltas[a].append(-delta)
        if actual==1 and before_a-before_h>=75:upsets[h]+=1
        if actual==0 and before_h-before_a>=75:upsets[a]+=1
        if m['match_no']==1:assert before_h-before_a>=75
    elo[h]+=delta;elo[a]-=delta
actual={r['player_id']:r['elo'] for r in D.elo_ranking()}
assert all(math.isclose(actual[p],v) for p,v in elo.items()) and math.isclose(sum(actual.values()),4000)
belt=D.belt_state();assert belt['seed']['id']=='old' and belt['seed']['official_no']==1
assert len(belt['history'])==12 and all(m['event_context']=='FIFA Night #2' for m in belt['history'])
assert belt['history'][-1]['holder_before']=='A' and belt['history'][-1]['holder_after']=='B'
assert belt['history'][-1]['holder_after_name']=='B' and belt['history'][-1]['home_team']=='Team A'
assert belt['players']['B']['defenses']>=1
cats=D.annual_awards(year)['categories'];classes=[c for c in cats if not c['award']];by={c['key']:c for c in classes}
assert [c['key'] for c in classes]==CLASSIFICATION_DISPLAY_ORDER and len(classes)==13
assert [c['key'] for c in cats if c['award']]==[k for k in AWARD_DISPLAY_ORDER if k!='debut'],([c['key'] for c in cats if c['award']],AWARD_DISPLAY_ORDER)
values=lambda key:{c['id']:c['score'] for c in by[key]['candidates']}
assert values('upset_king')=={p:v for p,v in upsets.items() if v>0} and upsets['B']>0
assert values('elo_form')=={p:round(sum(v[-10:]),2) for p,v in deltas.items() if len(v)>=10}
assert 'C' not in values('elo_form') and 'D' not in values('elo_form')
assert values('belt_king')=={p:r['defenses'] for p,r in belt['players'].items() if r['defenses']>0}
assert all(c['reason'] for k in ('upset_king','elo_form','belt_king') for c in by[k]['candidates'])
# First season's 8 old games must not be used as samples in season form.
assert not {k:r for k,_,_,r in competition_rows(official,belt,D._result_for_player,{'old'})}['elo_form']
print('PASS R41-B: 13 classifications / unchanged award catalog, historical pre-match ELO, last 10 within season, minimum sample, belt context')
# Preview uses exact ratings, not their displayed integer values; no phantom players.
p=D.competition_preview([{'home_player_id':'A','away_player_id':'C'}, {'home_player_id':'A','away_player_id':'A'}, {'home_player_id':'A','away_player_id':None}, {'home_player_id':'A','away_player_id':'C','home_score':0,'away_score':0}, {'home_player_id':'A','away_player_id':'C','match_status':'forfeit'}])
expected=1/(1+10**((elo['C']-elo['A'])/400))
assert p[0]['home_expected']==round(100*expected,1) and p[0]['home_gain']==round(32*(1-expected),1) and p[0]['away_gain']==round(32*expected,1)
assert p[1:]==[None]*4
print('PASS R41-B: precise ELO preview and invalid/completed match exclusion')
# API comparison: real values, missing Summary/Events and DNA never replaced by 0.
r=client.get('/api/v1/stats/compare/A/C');assert r.status_code==200,r.text
v=r.json();rows={(x['group'],x['label']):x for x in v['rows']}
assert len(rows)==len(v['rows']) and len(rows)>=55
assert {'Wyniki','ELO','Summary','DNA','Events','Trofea','Finanse','Drużyny','Rywale'}=={x['group'] for x in v['rows']}
assert rows['Wyniki','Mecze']['a']==20 and rows['Wyniki','Mecze']['b']==9
assert rows['Summary','xG / mecz']['a']==1.5 and rows['Summary','xG / mecz']['b'] is None
assert rows['Events','Żółte kartki']['a'] is None and rows['Events','Żółte kartki']['b'] is None
assert rows['Events','Mecze z Events']['a']==0
assert rows['DNA','Posiadanie']['a'] is None and rows['DNA','Posiadanie']['b'] is None
assert rows['ELO','Aktualne ELO']['a']==round(elo['A'])
assert rows['Finanse','Bilans (zł)']['a']==0
assert rows['Trofea','Zdobycia pasa']['a']==belt['players']['A']['captures']
assert rows['Drużyny','Najczęściej używana']['a']=='Team A'
assert rows['Rywale','Najczęstszy rywal']['a']=='B'
assert client.get('/api/v1/stats/compare/A/A').status_code==422
assert client.get('/api/v1/stats/compare/A/unknown').status_code==404
print(f'PASS R41-B: {len(rows)} comparison rows, null handling, valid and invalid API requests')
