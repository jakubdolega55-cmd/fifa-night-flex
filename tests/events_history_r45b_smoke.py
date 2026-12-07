"""Historical Events: real SQLite + API; no production DB or vision calls."""
import runpy,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
a=runpy.run_path(str(ROOT/'tests/events_quality_r45a_smoke.py'))
D,client,api,tid,buf=a['D'],a['client'],a['api'],a['tid'],a['buf']
from awards_cache import revision
from database import now_iso
from copy import deepcopy
from unittest.mock import patch
from datetime import datetime
AUTH={'Authorization':'Bearer '+client.post('/api/v1/auth/controller',json={'password':'test-admin'}).json()['token']}
path=f'/api/v1/tournaments/{tid}/matches/1/events-edit'
assert client.get(path).status_code==401
r=client.get(path,headers=AUTH);assert r.status_code==200,r.text
snap=r.json();m=snap['match'];events=snap['events'];assert len(events)==2
D.upsert_match_summary_stats(tid,1,'FC27','test',{'home':{'possession':55,'shots':8,'expected_goals':1.4},'away':{'possession':45,'shots':5,'expected_goals':.8}}, {})
def protected(tid):
 return (D.matches(tid),D.finance_event(tid),D.elo_ranking(),D.belt_state(),D.tournament_absences(tid,True),D.match_summary_stats(tid,1))
before=protected(tid);rev=revision(D);year=datetime.now().year;D.cached_annual_awards(year)
# changes to card, scorer name; result, teams, penalty, finance, belt, Summary and absences unchanged
new=deepcopy(events);new[0]['footballer_name']='Martin Correct';new[0]['footballer_resolution']={'raw':events[0]['footballer_name'],'team':events[0]['actor_team_name']};new[1]['event_type']='yellow_card'
assert client.put(path,json={'revision':snap['revision'],'events':new}).status_code==401
r=client.put(path,headers=AUTH,json={'revision':snap['revision'],'events':new});assert r.status_code==200,r.text
edited=r.json();assert edited['events'][0]['footballer_name']=='Martin Correct';assert edited['events'][1]['event_type']=='yellow_card';assert edited['scorers'][0]['scorer_name']=='Martin Correct';assert protected(tid)==before;assert revision(D)!=rev
with patch.object(D,'annual_awards',wraps=D.annual_awards) as compute:
 D.cached_annual_awards(year);assert compute.call_count==1
assert client.put(path,headers=AUTH,json={'revision':snap['revision'],'events':new}).status_code==409
# invalid removal of goal, invalid side, invalid minute; no changes or cache invalidation
rev=revision(D)
for invalid in [new[1:], [{**new[0],'actor_player_id':'bad'},new[1]], [{**new[0],'minute_label':'abc'},new[1]], [*new,new[0]]]:
 assert client.put(path,headers=AUTH,json={'revision':edited['revision'],'events':invalid}).status_code==422
assert D.event_edit_snapshot(tid,1)==edited and revision(D)==rev
# Simulate failure after replacing timeline before changing scorer rows: atomic rollback.
with patch.object(D,'_save_scorers_conn',side_effect=RuntimeError('test rollback')):
 try: D.edit_completed_events(tid,1,edited['revision'],[{**new[0],'footballer_name':'Another'},new[1]])
 except RuntimeError: pass
 else: raise AssertionError('missing failure')
assert D.event_edit_snapshot(tid,1)==edited and revision(D)==rev
# historical rescan requires control; returns preview only
api._openai_structured_vision=a['mocked'];files=[('images',('events.jpg',buf.getvalue(),'image/jpeg'))]
scan=path.replace('events-edit','scan-preview')
assert client.post(scan+'?historical=true',files=files).status_code==401
assert client.post(scan,files=files).status_code==409
r=client.post(scan+'?historical=true',files=files,headers=AUTH);assert r.status_code==200,r.text;assert not r.json()['saved_to_database'];assert D.event_edit_snapshot(tid,1)==edited
print('PASS archive/controller, stale writes, atomic rollback, score/ELO/belt/finance/Summary/absence preservation, scan preview and cache')
# Legacy scorer-only match and two legs. The second leg has the opposite clubs.
D.start_new();duel=D.create_duel(['A','B'],['Arsenal','Manchester City'],game_version='FC27',two_leg=True)
m1,m2=D.matches(duel);D.save_result(duel,1,1,0,scorers={'home':{'items':[{'name':'Legacy scorer','goals':1}]}})
legacy=D.event_edit_snapshot(duel,1);assert legacy['scorers'][0]['scorer_name']=='Legacy scorer';assert not legacy['events']
card={'event_type':'red_card','actor_player_id':m1['home_player_id'],'footballer_name':'Other','minute_label':'90+2'}
r=D.edit_completed_events(duel,1,legacy['revision'],[card]);assert r['scorers']==legacy['scorers'] and r['events'][0]['minute_label']=='90+2'
assert client.get(f'/api/v1/tournaments/{duel}/matches/2/events-edit',headers=AUTH).status_code==422
D.save_result(duel,2,1,0)
s=D.event_edit_snapshot(duel,2);goal={'event_type':'normal_goal','actor_player_id':m2['home_player_id'],'footballer_name':'Second leg scorer','minute_label':'5'}
r=D.edit_completed_events(duel,2,s['revision'],[goal]);assert r['events'][0]['actor_team_name']==m1['away_team'];assert r['scorers'][0]['team_name']==m1['away_team'];assert D.match_scorers(duel,1)[0]['scorer_name']=='Legacy scorer'
print('PASS active match, legacy scorer preservation, swapped clubs in second leg')
# Construct group and DE matches on a small isolated fixture, ensuring immutable fair play and no synthetic scorer.
now=now_iso();ids=[m1['home_player_id'],m1['away_player_id']]
for t,fmt,stage,group,hs in [('group','groups6','GROUP','A',1),('de','double4','FINAL',None,2)]:
 with D.connect() as c:
  c.execute(D._sql("INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at,completed_at,champion_player_id) VALUES (?,'completed','completed',0,0,'FC27',1,?,?,?)"),(t,now,now,ids[0]))
  c.execute(D._sql("INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES (?,2,?,'[]','{}','{}',1,0)"),(t,fmt))
  for i,pid in enumerate(ids,1):c.execute(D._sql("INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,1,?,?)"),(t,pid,('Arsenal' if i==1 else 'Manchester City'),i,group or '',i))
  c.execute(D._sql("INSERT INTO matches (id,tournament_id,match_no,stage,group_name,home_player_id,away_player_id,home_score,away_score,winner_player_id,played_at,match_status) VALUES (?,?,1,?,?,?,?,?,?,?,?,'played')"),(str(uuid.uuid4()),t,stage,group,*ids,hs,0,ids[0],now))
  raw=[{'event_type':'normal_goal','actor_player_id':ids[0],'credited_player_id':ids[0],'footballer_name':'Test scorer','minute_label':'10','minute':10},{'event_type':'yellow_card','actor_player_id':ids[1],'footballer_name':'Opponent','minute_label':'20','minute':20}]
  if t=='de':raw.insert(0,{'event_type':'own_goal','actor_player_id':ids[1],'credited_player_id':ids[0],'footballer_name':'Technical','minute_label':'1','minute':1,'synthetic_de':True})
  D._save_match_events_conn(c,t,1,raw)
  if t=='group':old_fair=D._group_fair_play_conn(c,t,group)
 snap=D.event_edit_snapshot(t,1);rows=deepcopy(snap['events']);rows[-1]['event_type']='red_card';rows[-2]['footballer_name']='Correct scorer';r=D.edit_completed_events(t,1,snap['revision'],rows)
 if t=='group':
  with D.connect() as c:assert D._group_fair_play_conn(c,t,group)==old_fair
 else:
  assert r['events'][0]['synthetic_de'] and len(r['scorers'])==1 and r['scorers'][0]['goals']==1
report=client.get('/api/v1/events-integrity',headers=AUTH).json();assert report['matches_checked']>=5 and any(i['kind']=='incomplete_or_excess_goals' for i in report['issues']);assert client.get('/api/v1/events-integrity').status_code==401
print('PASS frozen group fair-play, technical DE goal and read-only integrity report')
