"""R41-C: isolated API data contracts + extracted Streamlit render helpers.
No external AI, real Streamlit server, Expo runtime or production database.
"""
import ast, runpy, os, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
# A's setup exercises finance, belt, ELO, undo and restores a completed duel.
a=runpy.run_path(str(ROOT/'tests/competition_r41_smoke.py'))
D,client=a['D'],a['client']
# Complete a second duel; leg1 home wins, leg2 away wins, home takes aggregate pens.
D.start_new()
r=client.post('/api/v1/duels',json={'player_names':['A','B'],'team_names':['Arsenal','Bayern Monachium'],'game_version':'FC27','stake_per_player':0,'cash_flags':[False,False],'two_leg':True});assert r.status_code==200,r.text
tid=r.json()['id'];url=f'/api/v1/tournaments/{tid}/matches/'
first,second=D.matches(tid)
assert r.json()['live']['tournament']['format_matches']=='2 mecze'
assert not r.json()['live']['tournament']['forfeit']['allowed']
assert second['first_leg_home_score'] is None

def preview(no):
    ctx=D.match_ai_context(tid,no)
    return {'participants':ctx['participants'],'tournament_id':tid,'match_no':no,'stats':{'home':{'possession':55,'shots':8,'expected_goals':1.4},'away':{'possession':45,'shots':5,'expected_goals':0.8},'usable_for_awards':True},'confidence':{'mapping':'high'}}

def save(no,hs,away,hp=None,ap=None,with_preview=True):
    ctx=D.match_ai_context(tid,no);h,b=ctx['participants']
    ev=[]
    for side,count in [(h,hs),(b,away)]:
        for i in range(count):ev.append({'event_type':'normal_goal','event_order':len(ev)+1,'minute':i+10,'actor_player_id':side['player_id'],'footballer_name':'Test Footballer','footballer_confirmed':True})
    return client.post(url+str(no)+'/result',json={'home_score':hs,'away_score':away,'home_penalties':hp,'away_penalties':ap,'events':ev,'summary_preview':preview(no) if with_preview else None})
assert save(1,2,1,5,4).status_code==422
r=save(1,2,1);assert r.status_code==200,r.text
m=r.json()['tournament']['current_match'];assert m['stage']=='DUEL_LEG2' and (m['first_leg_home_score'],m['first_leg_away_score'],m['aggregate_offset'])==(2,1,1)
assert m['home_team']==first['away_team'] and m['away_team']==first['home_team']
ctx=D.match_ai_context(tid,2);assert ctx['participants'][0]['team']==m['home_team']
assert client.get(url+'2/scorer-options').json()['home']['team']==m['home_team']
assert save(2,0,1).status_code==422 and save(2,0,1,4,4).status_code==422 and save(2,2,0,4,3).status_code==422
before={p['player_id']:p['pen_wins'] for p in D.all_time_stats()}
r=save(2,0,1,5,4);assert r.status_code==200,r.text
assert D.current_tournament()['champion_player_id']==first['home_player_id']
assert D.matches(tid)[1]['winner_player_id']==first['away_player_id']
# Per-leg ELO delta, not the aggregate champion's result. Points are zero-sum.
played=r.json()['tournament']['schedule'];assert len(played)==2
for leg in played:
    er=leg['elo_result'];assert abs(er['home_delta']+er['away_delta'])<1e-8
assert played[0]['elo_result']['home_delta']>0 and played[1]['elo_result']['home_delta']<0

assert D.match_summary_stats(tid,1)['stats']['home']['shots']==8 and D.match_summary_stats(tid,2)['stats']['home']['shots']==8
assert len(D.match_events(tid,1))==3 and len(D.match_events(tid,2))==1
assert D.match_scorers(tid,2)[0]['team_name']==m['away_team']
after={p['player_id']:p['pen_wins'] for p in D.all_time_stats()};assert after[first['home_player_id']]==before[first['home_player_id']]+1 and after[first['away_player_id']]==before[first['away_player_id']]
p=D.player_profile(first['home_player_id']);assert p['history'][0]['event_context']=='1 VS 1 · Dwumecz' and 'k. dwumeczu' in p['history'][0]['player_score']
archive=client.get('/api/v1/history').json()['items'];row=next(x for x in archive if x['id']==tid);assert row['two_leg'] and row['format_label']=='Dwumecz 1 vs 1' and 'extra_json' not in row
archive_detail=client.get('/api/v1/history/'+tid).json();assert archive_detail['format_label']=='Dwumecz 1 vs 1' and archive_detail['matches'][1]['first_leg_home_score']==2
# Actual helper execution, not merely a grep: exercise the Streamlit presentation with a stub.
class UI:
    def __init__(self):self.messages=[]
    def success(self,msg):self.messages.append(msg)
    def caption(self,msg):self.messages.append(msg)
ui=UI();tree=ast.parse((ROOT/'app.py').read_text());func=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='render_duel_aggregate');g={'st':ui,'stage_name':lambda m:m['stage']};exec(compile(ast.Module(body=[func],type_ignores=[]),'app.py','exec'),g);g['render_duel_aggregate'](D.matches(tid));assert len(ui.messages)==3 and '2:2' in ui.messages[0] and 'karne 5:4' in ui.messages[0]
# rollback second leg, clear summary/events, keep first leg and its data
assert D.undo_last_result(tid)==2 and D.match_summary_stats(tid,2) is None and not D.match_events(tid,2) and D.match_summary_stats(tid,1)
assert D.matches(tid)[1]['first_leg_home_score']==2
# no change to legacy single-match creation / result flow
D.reset_current(tid)
r=client.post('/api/v1/duels',json={'player_names':['A','B'],'team_names':['Arsenal','Bayern Monachium'],'game_version':'FC27','stake_per_player':0,'cash_flags':[False,False]});assert r.status_code==200,r.text
assert len(D.matches(r.json()['id']))==1
print('PASS R41-C: aggregate UI data, swapped roster/AI context, Events and Summary each leg, penalties, archive, undo, legacy duel and Streamlit result helper')
