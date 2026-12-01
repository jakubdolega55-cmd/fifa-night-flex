"""R37 integration: historical ELO and per-axis DNA coverage."""
import ast,json,os,sys,tempfile,types,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_r35_'));sys.path.insert(0,str(ROOT))
os.environ.pop('DATABASE_URL',None);os.environ['ADMIN_PASSWORD']='test-admin';os.environ['MOBILE_TOKEN_SECRET']='test-secret'
try:import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try:import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rs=types.ModuleType('psycopg.rows');rs.dict_row=object();ps.rows=rs;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rs
import mobile_api as api
from fastapi.testclient import TestClient
D=api.db;D.init_schema();client=TestClient(api.app)
players=list('ABCDEFGH')
with D.connect() as c:
    for pid in players:
        c.execute(D._sql('INSERT INTO players (id,name,normalized_name,created_at) VALUES (?,?,?,?)'),(pid,pid,pid.casefold(),'2026-01-01'))

def event(tid,day,fmt='league4_final',status='completed',test=0,champ='A',pids='ABCD'):
    stamp=f'2026-01-{day:02}T12:00:00+00:00'
    with D.connect() as c:
        c.execute(D._sql('INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at,completed_at,champion_player_id) VALUES (?,?,?,?,?,?,?,?,?,?)'),(tid,status,status,test,0,'FC27',1,stamp,stamp if status!='active' else None,champ if status=='completed' else None))
        c.execute(D._sql('INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES (?,?,?,?,?,?,?,?)'),(tid,len(pids),fmt,'[]','{}','{}',1,0))
        for i,pid in enumerate(pids,1):
            c.execute(D._sql('INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,?,?,?)'),(tid,pid,'Team '+pid,i,1,'L' if fmt.startswith('league') else '',i))

def match(tid,no,h,a,hs,away,winner,stage='LEAGUE',status='played',summary=None,pen=None):
    with D.connect() as c:
        c.execute(D._sql('INSERT INTO matches (id,tournament_id,match_no,stage,group_name,home_player_id,away_player_id,home_score,away_score,winner_player_id,played_at,match_status,home_penalties,away_penalties) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)'),(str(uuid.uuid4()),tid,no,stage,'L' if stage=='LEAGUE' else '',h,a,hs,away,winner,'2026-02-01T12:00:00+00:00',status,*(pen or (None,None))))
        if summary:
            c.execute(D._sql('INSERT INTO match_summary_stats (tournament_id,match_no,game_version,parser_version,stats_json,confidence_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)'),(tid,no,'FC27','r35',json.dumps(summary),'{}','2026-02-01','2026-02-01'))


from player_ratings import replay_elo,player_dna
from math import isclose
# Make real chronology differ from tournament/match number.
event('official',1,status='active');event('duel',2,fmt='duel1v1',pids='AB');event('test',3,test=1);event('arch',4,status='abandoned')
match('official',2,'A','B',3,1,'A');match('official',1,'A','B',1,1,None)
match('duel',1,'B','A',2,2,'B',stage='FINAL',pen=(5,3))
match('test',1,'A','B',99,0,'A');match('arch',1,'A','B',3,0,'A',status='forfeit')
with D.connect() as c:
    for tid,no,stamp in [('official',2,'2026-02-01'),('official',1,'2026-02-02'),('duel',1,'2026-02-03')]:
        c.execute(D._sql('UPDATE matches SET played_at=? WHERE tournament_id=? AND match_no=?'),(stamp,tid,no))
rows=D.elo_ranking();a=next(r for r in rows if r['player_id']=='A');b=next(r for r in rows if r['player_id']=='B')
expected=1016+32*(.5-1/(1+10**(-32/400)))
expected-=16*(1-1/(1+10**((2*expected-2000)/400)))
assert isclose(a['elo'],expected,abs_tol=1e-10),(a,expected)
assert a['matches']==b['matches']==3 and isclose(a['elo']+b['elo'],2000) and isclose(a['peak'],1016)
assert a['last_delta']<0<b['last_delta'] and isclose(a['last_delta'],-b['last_delta'])
payload=client.get('/api/v1/stats/players').json();assert payload['elo_ranking']==rows and 'players' in payload
p=client.get('/api/v1/players/A').json()['profile'];assert p['elo']==a and isclose(p['history'][0]['elo']['elo'],expected)
assert all(x['value'] is None for x in p['player_dna']['axes'])
# Deletion/replay is deterministic, no persisted rating state to drift.
D.delete_archived_tournament('duel');a2=next(r for r in D.elo_ranking() if r['player_id']=='A');assert a2['matches']==2 and a2['elo']>a['elo']
# Standalone DNA: same-match data, no synthetic zeros, coverage per axis.
sample={'gf':3,'ga':1,'summary':{'xg_for':2.5,'xg_against':1.0,'shots_for':10,'possession_for':55,'possession_against':45,'fouls_for':2},'pressure':{'decisive':1}}
full=player_dna([sample]*5);axes={x['key']:x for x in full['axes']};assert all(x['value'] is not None and 0<=x['value']<=100 and x['matches']==5 for x in axes.values())
assert axes['possession']['value']==72 and axes['consistency']['value']==100 and full['style']
partial=player_dna([dict(sample,summary=None,pressure=None)]*5);assert partial['style'] is None and all(x['value'] is None for x in partial['axes'] if x['key']!='consistency')
invalid=player_dna([dict(sample,summary=dict(sample['summary'],possession_for=120,xg_for=-2))]*5);assert next(a for a in invalid['axes'] if a['key']=='possession')['value'] is None
# Add six valid match samples in the DB and verify profile, archive chart, partial coverage.
event('dna',5);summary={'home':{'expected_goals':2.5,'shots':10,'possession':55,'fouls':2},'away':{'expected_goals':1,'shots':6,'possession':45,'fouls':3},'usable_for_awards':True}
for i in range(1,7):match('dna',i,'A','B',3,1,'A',summary=summary,stage='FINAL' if i==6 else 'LEAGUE')
p=D.player_profile('A');assert p['player_dna']['axes'][0]['matches']==6 and p['player_dna']['axes'][0]['value'] is not None
assert next(a for a in p['player_dna']['axes'] if a['key']=='mentality')['value'] is None
assert next(r for r in p['tournament_history'] if r['tournament_id']=='dna')['elo'] is not None
# R39: reference is shared even with other players' games; unrelated matches
# must not contaminate the existing profile's personal advanced statistics.
event('reference',8,pids='CDAB')
for i in range(1,11):match('reference',i,'C','D',4,2,'C',summary={'home':{'expected_goals':3.5,'shots':14,'possession':60},'away':{'expected_goals':2,'shots':8,'possession':40},'usable_for_awards':True})
pa0=D.player_profile('A');pc0=D.player_profile('C')
assert pa0['player_dna']['reference']==pc0['player_dna']['reference']
assert pa0['player_dna']['reference']['matches']==16
assert pa0['advanced_stats']==p['advanced_stats'],(pa0['advanced_stats'],p['advanced_stats'])
assert pa0['player_dna']['axes'][0]['matches']==6
assert pc0['player_dna']['axes'][0]['matches']==10
# R38: real database event orientation, own goal credit, incomplete timeline,
# and actual DE score instead of synthetic bonus. Existing ELO assertions above unchanged.
event('pressure',6,pids='ABCD')
for i in range(1,6):
    match('pressure',i,'B','A',1,2,'A',summary=summary)
    with D.connect() as c:
        timeline=[('B','B','normal_goal',0),('B','A','own_goal',0),('A','A','normal_goal',0)]
        if i==2:timeline=timeline[:2] # incomplete: close still valid, no comeback/hold
        for order,(actor,credited,etype,synthetic) in enumerate(timeline,1):
            c.execute(D._sql("INSERT INTO match_events (id,tournament_id,match_no,event_order,event_type,minute,stoppage,minute_label,actor_player_id,credited_player_id,synthetic_de,source_images_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"),(str(uuid.uuid4()),'pressure',i,order,etype,order*10,0,str(order*10),actor,credited,synthetic,'[]','2026-02-01'))
pa=D.player_profile('A')['player_dna'];pb=D.player_profile('B')['player_dna']
assert pa['pressure_counts']['comeback']==4 and pa['pressure_counts']['hold_lead']==4,pa
assert pb['pressure_counts']['comeback']==4,pb
assert pb['pressure_counts']['hold_lead']==4,pb
assert pa['axes'][3]['value']>pb['axes'][3]['value'] and pa['style_reason']
event('de-pressure',7,fmt='double4');match('de-pressure',1,'A','B',1,0,'A',stage='FINAL')
# Actual 0:0, no penalties: no phantom lead or comeback from the DE bonus.
prev=pa['pressure_counts'].copy();pa=D.player_profile('A')['player_dna']
assert pa['pressure_counts']['close']==prev['close']+1 and pa['pressure_counts']['decisive']==prev['decisive']+1
assert pa['pressure_counts']['hold_lead']==prev['hold_lead']

# Render actual Streamlit radar and ELO plot using a minimal harness (not a browser).
class UI:
    def __init__(self):self.figure=None;self.session_state={}
    def columns(self,n):return (self,)*(n if isinstance(n,int) else len(n))
    def segmented_control(self,label,*a,**k):return 'ELO' if label=='Statystyka' else 'Wszystkie'
    def selectbox(self,label,options,**kw):return options[kw.get('index',0)]
    def pyplot(self,fig,**kw):self.figure=fig;fig.canvas.draw()
    def expander(self,*a,**kw):return self
    def popover(self,*a,**kw):return self
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def __getattr__(self,name):return lambda *a,**kw:None
import pandas as pd
code=ast.parse((ROOT/'app.py').read_text());ui=UI();g={'st':ui,'pd':pd,'fmt_history_datetime':lambda x:x}
for name in ['render_player_ratings','render_player_development']:
    func=next(n for n in code.body if isinstance(n,ast.FunctionDef) and n.name==name);exec(compile(ast.Module(body=[func],type_ignores=[]),'app.py','exec'),g)
g['render_player_ratings'](p);assert ui.figure is not None
ui.figure=None;g['render_player_development'](p,'A');assert ui.figure is not None
print('R37 ELO chronology / K / sum-zero / archive deletion / API / DNA / charts PASS')
