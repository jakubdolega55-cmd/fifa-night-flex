"""Browser CORS and card edits on historically inconsistent goal data."""
import runpy
from copy import deepcopy
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
a=runpy.run_path(str(ROOT/'tests/events_history_r45b_smoke.py'))
D,client,tid,AUTH=a['D'],a['client'],a['tid'],a['AUTH']
path=f'/api/v1/tournaments/{tid}/matches/1/events-edit'
headers={'Origin':'https://fifa-night-pwa.example','Access-Control-Request-Method':'PUT','Access-Control-Request-Headers':'authorization,content-type'}
r=client.options(path,headers=headers)
assert r.status_code==200,r.text
assert 'PUT' in r.headers['access-control-allow-methods']
assert r.headers['access-control-allow-origin']=='*'
print('PASS browser PUT preflight')
# A historical match with a duplicate goal and too many scorer goals (user report).
snap=D.event_edit_snapshot(tid,1);rows=deepcopy(snap['events']);goal=next(e for e in rows if e['event_type']=='normal_goal');card=next(e for e in rows if e['event_type']=='yellow_card')
with D.connect() as c:
    D._save_match_events_conn(c,tid,1,[goal,{**goal,'event_order':3,'minute':15,'minute_label':'15'},card])
    c.execute(D._sql('UPDATE match_scorers SET goals=2 WHERE tournament_id=? AND match_no=?'),(tid,1))
snap=D.event_edit_snapshot(tid,1);before=a['protected'](tid)
assert len([e for e in snap['events'] if e['event_type']=='normal_goal'])==2
rows=deepcopy(snap['events']);next(e for e in rows if e['event_type']=='yellow_card')['event_type']='red_card'
# Attack on derived fields must not change unchanged goals.
next(e for e in rows if e['event_type']=='normal_goal')['credited_player_id']='bad'
r=client.put(path,headers={**AUTH,'Origin':headers['Origin']},json={'revision':snap['revision'],'events':rows});assert r.status_code==200,r.text
assert r.headers['access-control-allow-origin']=='*'
saved=client.get(path,headers=AUTH).json();assert any(e['event_type']=='red_card' for e in saved['events']);assert not any(e['event_type']=='yellow_card' for e in saved['events'])
assert saved['scorers']==snap['scorers'];assert a['protected'](tid)==before
assert [e['credited_player_id'] for e in saved['events'] if e['event_type']=='normal_goal']==[e['credited_player_id'] for e in snap['events'] if e['event_type']=='normal_goal']
assert client.put(path,headers=AUTH,json={'revision':snap['revision'],'events':rows}).status_code==409
# Editing a goal while still over count fails; correcting duplicate succeeds.
rows=deepcopy(saved['events']);next(e for e in rows if e['event_type']=='normal_goal')['footballer_name']='Different'
assert client.put(path,headers=AUTH,json={'revision':saved['revision'],'events':rows}).status_code==422
assert D.event_edit_snapshot(tid,1)==saved
rows=deepcopy(saved['events']);rows.pop(next(i for i,e in enumerate(rows) if e['event_type']=='normal_goal' and e['minute']==15))
r=client.put(path,headers=AUTH,json={'revision':saved['revision'],'events':rows});assert r.status_code==200,r.text
assert sum(s['goals'] for s in r.json()['scorers'])==1
assert a['protected'](tid)==before
print('PASS card-only correction despite existing excess goals; fresh GET, preserved scorers/results, strict goal corrections, stale edit rejection')
