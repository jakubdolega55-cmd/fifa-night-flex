"""R41 integration test on isolated SQLite, no production data."""
import os,sys,tempfile,types,uuid,math
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];os.chdir(tempfile.mkdtemp(prefix='fifa_r41_'));sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None);os.environ['ADMIN_PASSWORD']='test-admin';os.environ['MOBILE_TOKEN_SECRET']='test-secret'
try:import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try:import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rs=types.ModuleType('psycopg.rows');rs.dict_row=object();ps.rows=rs;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rs
from fastapi.testclient import TestClient
import mobile_api as api
from rivalry import belt_replay,competition_rows,duel_outcome
D=api.db;D.init_schema();client=TestClient(api.app)
# The historical seed comes from the first completed real FIFA Night, not a duel.
with D.connect() as c:
    for pid in ('A','B','C'):
        c.execute(D._sql('INSERT INTO players (id,name,normalized_name,created_at) VALUES (?,?,?,?)'),(pid,pid,pid.casefold(),'2026-01-01'))
    c.execute(D._sql("INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at,completed_at,champion_player_id) VALUES ('seed','completed','completed',0,0,'FC27',1,'2026-01-01','2026-01-01T22:00:00+00:00','A')"))
    c.execute(D._sql("INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES ('seed',3,'league3_final','[]','{}','{}',1,0)"))
    for i,pid in enumerate(('A','B','C'),1):c.execute(D._sql('INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,?,?,?)'),('seed',pid,'Team '+pid,i,1,'L',i))
assert D.belt_state()['holder_id']=='A'
r=client.post('/api/v1/duels',json={'player_names':['A','B'],'team_names':['Arsenal','Bayern Monachium'],'game_version':'FC27','stake_per_player':10,'cash_flags':[True,True],'two_leg':True});assert r.status_code==200,r.text
tid=r.json()['id'];m1,m2=D.matches(tid);assert m1['stage']=='DUEL_LEG1' and m2['stage']=='DUEL_LEG2';assert m1['home_team']==m2['away_team'] and m1['away_team']==m2['home_team']
assert r.json()['live']['tournament']['current_match']['competition']['belt_holder']=='A'
assert r.json()['live']['tournament']['next_match']['match_no']==2
path=f'/api/v1/tournaments/{tid}/matches/'
def save(no,h,a,hp=None,ap=None):return client.post(path+str(no)+'/result',json={'home_score':h,'away_score':a,'home_penalties':hp,'away_penalties':ap})
assert save(2,2,1).status_code==409
# no early settlement and no early belt transfer
r=save(1,1,3);assert r.status_code==200,r.text
assert D.current_tournament()['status']=='active';assert D.belt_state()['holder_id']=='A';assert D.financial_ranking()==[]
live=r.json()['tournament'];assert live['current_match']['match_no']==2 and live['current_match']['aggregate_offset']==-2
assert save(2,3,1).status_code==422
# Tie aggregate but not leg: A wins the leg; B wins penalty shootout and the whole duel.
r=save(2,3,1,3,4);assert r.status_code==200,r.text
assert D.current_tournament()['status']=='completed';assert D.current_tournament()['champion_player_id']=='B'
belt=D.belt_state();assert belt['holder_id']=='B' and len(belt['history'])==1 and belt['history'][0]['home_score']==4 and belt['history'][0]['away_score']==4,belt
fin={r['player_id']:r for r in D.financial_ranking()};assert fin['A']['balance_cents']==-1000 and fin['B']['balance_cents']==1000 and fin['A']['paid_cents']==1000,fin
stats={r['player_id']:r for r in D.all_time_stats()};assert stats['A']['matches']==2 and stats['A']['duel_wins']==0 and stats['B']['duel_wins']==1
assert stats['A']['w']==1 and stats['B']['w']==1
elo={r['player_id']:r for r in D.elo_ranking()};assert elo['A']['matches']==2 and math.isclose(elo['A']['elo']+elo['B']['elo'],2000)
assert D.player_profile('A')['history'][0]['team']=='Bayern Monachium'
assert client.get('/api/v1/stats/belt').json()['holder_id']=='B'
comp=client.get('/api/v1/stats/compare/A/B');assert comp.status_code==200,comp.text;assert len(comp.json()['rows'])>=40
# rollback changes the result, belt, and finance, without deleting the first leg.
assert D.undo_last_result(tid)==2;assert D.belt_state()['holder_id']=='A' and D.financial_ranking()==[]
assert D.current_tournament()['status']=='active'
assert save(2,4,0).status_code==200;assert D.belt_state()['holder_id']=='A' and D.belt_state()['players']['A']['defenses']==1
print('PASS R41 API: two legs, swapped teams, aggregate penalties, finance, belt, ELO, comparison, undo')
# Pure replay: remises, transfer, defenses, chronological seed, excluding walkovers.
def m(no,h,a,hs,ass,winner=None,**extra):return dict(tournament_id='event',match_no=no,home_player_id=h,away_player_id=a,home_name=h,away_name=a,home_score=hs,away_score=ass,winner_player_id=winner,played_at=f'2026-02-{no:02}',stage='LEAGUE',**extra)
ms=[m(1,'A','B',1,1),m(2,'A','C',3,0,'A'),m(3,'A','B',1,2,'B'),m(4,'B','C',3,0,'B',match_status='forfeit'),m(5,'B','C',4,0,'B')]
b=belt_replay(ms,{'id':'seed','champion_player_id':'A','name':'A','completed_at':'2026-01-01'},D._result_for_player)
assert b['holder_id']=='B' and b['streak']==1 and b['players']['A']['defenses']==1 and b['players']['B']['captures']==1 and len(b['history'])==4
print('PASS R41 belt chronology, draw, transfer, exclusion of forfeit')
