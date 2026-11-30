"""R35: full career, real historical numbering, trustworthy xG and collection rarity."""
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

# 16 matches prove career isn't calculated from the R33 recent 15 rows.
event('one',1)
for n in range(1,17):
    match('one',n,'A','B',3,1,'A',stage='FINAL' if n==16 else 'LEAGUE',summary={'home':{'expected_goals':2.5},'away':{'expected_goals':0.5},'usable_for_awards':True} if n==1 else None)
match('one',17,'A','B',3,0,'A',status='forfeit',summary={'home':{'expected_goals':99},'usable_for_awards':True})
event('test',2,test=1);match('test',1,'A','B',20,0,'A')
event('duel',3,fmt='duel1v1',pids='AB');match('duel',1,'A','B',2,2,'A',stage='FINAL',pen=(5,3))
event('missed',4,pids='CDEF',champ='C');match('missed',1,'C','D',1,0,'C',stage='FINAL')
event('abandoned',5,status='abandoned');match('abandoned',1,'B','A',1,1,'A',pen=(4,5),summary={'home':{'expected_goals':1},'away':{'expected_goals':3},'usable_for_awards':False})
event('de',6,fmt='double4');match('de',6,'A','B',2,1,'A',stage='FINAL',summary={'home':{'expected_goals':1.1},'away':{'expected_goals':1.2},'usable_for_awards':True})
event('ko',7,fmt='knockout8',pids='ABCDEFGH',champ='C')
for n,h,a in [(1,'A','E'),(2,'B','F'),(3,'C','G'),(4,'D','H')]:match('ko',n,h,a,2,0,h,stage='QF')
match('ko',5,'C','A',1,0,'C',stage='SF');match('ko',6,'D','B',1,0,'D',stage='SF');match('ko',7,'C','D',1,0,'C',stage='FINAL')
event('active',8,status='active');match('active',1,'A','B',8,0,'A')
profile=client.get('/api/v1/players/A');assert profile.status_code==200,profile.text
payload=profile.json();p=payload['profile'];rows=p['tournament_history'];by={x['tournament_id']:x for x in rows}
assert [r['official_no'] for r in rows]==[5,4,3,1],rows
assert len(p['history'])==15 and by['one']['matches']==16
assert by['one']['place']==1 and by['one']['goals_per_match']==3 and by['one']['xg_per_match']==2.5
assert by['abandoned']['place'] is None and by['abandoned']['xg_per_match'] is None and by['abandoned']['win_pct']==100
assert by['de']['place']==1 and by['de']['gf']==1 and by['de']['ga']==1 and by['de']['xg_per_match']==1.1
assert by['ko']['place']==3
assert next(r for r in D.player_profile('B')['tournament_history'] if r['tournament_id']=='ko')['place']==3
assert D.archived_tournament('ko')['official_no']==5 and D.archived_tournament('active') is None
assert client.get('/api/v1/history/ko').status_code==200
resp=client.get('/api/v1/stats/badges');assert resp.status_code==200,resp.text
b=resp.json();assert b['badge_total']==53 and len(b['rarity'])==53 and b['player_count']==8
assert payload['achievement']['rarity']==b['rarity']
center=D.achievement_center()
for key,r in b['rarity'].items():
    assert r['owners']==sum(any(v['key']==key for v in x['unlocked']) for x in center['players'])
    assert r['pct']==round(100*r['owners']/8,1)
assert b['ranking']==sorted(b['ranking'],key=lambda x:(-x['count'],x['name'].casefold(),x['player_id']))
for i,row in enumerate(b['ranking']):assert row['rank']==next(j+1 for j,x in enumerate(b['ranking']) if x['count']==row['count'])
# Empty population does not invent a percent; ties share place.
empty=D.badge_collection_stats({'catalog':[{'key':'x'}],'players':[]});assert empty['rarity']['x']=={'owners':0,'players':0,'pct':None}
print('R35 career (all history / official numbers / DE / pens / KO tied podium / no fake Summary) PASS')
print('R35 API + badge collection ranking / rarity PASS')
# Render the actual Streamlit plotting code with a tiny UI harness, for every metric.
# Does not claim a real Streamlit browser/AppTest pass.
class UI:
    def __init__(self,metric):self.metric_choice=metric;self.figure=None;self.session_state={}
    def columns(self,*a,**k):return self,self
    def segmented_control(self,label,*a,**k):return self.metric_choice if label=='Statystyka' else 'Wszystkie'
    def selectbox(self,label,options,**kw):return options[kw.get('index',0)]
    def pyplot(self,fig,**kw):
        self.figure=fig;fig.canvas.draw()
    def popover(self,*a,**kw):return self
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def button(self,*a,**kw):return False
    def __getattr__(self,name):return lambda *a,**kw:None
import pandas as pd
code=ast.parse((ROOT/'app.py').read_text());func=next(n for n in code.body if isinstance(n,ast.FunctionDef) and n.name=='render_player_development')
for metric in ['Wygrane %','Gole / mecz','xG / mecz','Miejsce']:
    ui=UI(metric);g={'st':ui,'pd':pd,'fmt_history_datetime':lambda x:x};exec(compile(ast.Module(body=[func],type_ignores=[]),'app.py','exec'),g);g['render_player_development'](p,'A');assert ui.figure is not None
    ax=ui.figure.axes[0]
    if metric=='Miejsce':assert ax.yaxis_inverted()
    if metric=='xG / mecz':assert any(v!=v for v in ax.lines[0].get_ydata())
print('R35 Streamlit chart rendering harness (4 metrics) PASS')
