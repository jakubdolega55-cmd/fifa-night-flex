import os,sys,tempfile,types
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
WORK=tempfile.mkdtemp(prefix='fifa_new_changes_');os.chdir(WORK);sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None)
try: import streamlit
except ModuleNotFoundError:
 st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:(lambda f:f);sys.modules['streamlit']=st
try: import psycopg
except ModuleNotFoundError:
 ps=types.ModuleType('psycopg');rows=types.ModuleType('psycopg.rows');rows.dict_row=object();ps.rows=rows;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rows
from database import Database
from logic import allowed_teams

# 1) last team assignment: no final wheel event / no animation contract
DB=Database();DB.init_schema()
tid=DB.create_tournament(['A','B','C','D','E','F'],6,'groups6',allowed_teams(6,'FC27'),True,0,[True]*6,'FC27')
# team_draw is the random-assignment path; reveal until only the last assignment remains
assert DB.setup_bundle(tid)['tournament']['phase']=='team_draw'
last=None
for i in range(6):
 r=DB.reveal_next_team(tid);assert r
 if i<5: assert r.get('auto_assigned') is False,r
 else: last=r; assert r.get('auto_assigned') is True,r
 if r.get('wildcard'):
  for team in DB.available_wildcard_suggestions(tid):
   try: DB.confirm_wildcard_team(tid,r['player_id'],team);break
   except ValueError: pass
assert last
with DB.connect() as c:
 ev=DB._fetchall(c,"SELECT kind,payload_json FROM flex_live_events WHERE tournament_id=? ORDER BY created_at",(tid,))
ev=[e for e in ev if e['kind'] in {'team_wheel','team_auto_assign','team_auto_wildcard'}]
assert ev[-1]['kind'] in {'team_auto_assign','team_auto_wildcard'},ev[-1]
print('LAST TEAM AUTO PASS',last.get('wildcard'),ev[-1]['kind'])

# finish setup if last is WC
if last.get('wildcard'):
 for team in DB.available_wildcard_suggestions(tid):
  try: DB.confirm_wildcard_team(tid,last['player_id'],team);break
  except ValueError: pass

# 2) two tournament yellows for same footballer => one next-match suspension
# use a new 4-player league so target has enough matches.
tid2=DB.create_tournament(['Y1','Y2','Y3','Y4'],4,'league4_final',allowed_teams(4,'FC27'),True,0,[True]*4,'FC27')
# reveal teams and start structure
for _ in range(20):
 b=DB.setup_bundle(tid2);ph=b['tournament']['phase']
 if ph=='draft_order': DB.reveal_draft_order(tid2);DB.confirm_draft_order(tid2)
 elif ph=='team_draft':
  p=next(x for x in DB.tournament_players(tid2) if not x.get('team_revealed'));avail=[x for x in DB.available_draft_teams(tid2) if x!='🃏 Wild Card'];DB.draft_pick(tid2,p['player_id'],avail[0])
 elif ph=='team_draw':
  r=DB.reveal_next_team(tid2)
  if r and r.get('wildcard'):
   for team in DB.available_wildcard_suggestions(tid2):
    try: DB.confirm_wildcard_team(tid2,r['player_id'],team);break
    except ValueError: pass
  if all(bool(p['team_revealed']) for p in DB.setup_bundle(tid2)['players']): DB.start_structure_draw(tid2)
 elif ph=='structure_draw': DB.reveal_structure(tid2);DB.confirm_structure(tid2);break
 elif ph=='active':break
else: raise AssertionError('setup did not finish')

matches=DB.bundle(tid2)['matches'];target=str(DB.tournament_players(tid2)[0]['player_id']);yellow_count=0;footballer='Accum Test'
# play schedule in actual current order until target receives two yellows
for _ in range(20):
 b=DB.bundle(tid2);m=DB.current_match_from(b['matches'],b['meta'].get('extra') or {})
 if not m:break
 pids={str(m.get('home_player_id') or ''),str(m.get('away_player_id') or '')}
 events=[]
 if target in pids and yellow_count<2:
  events=[{'event_type':'yellow_card','actor_player_id':target,'footballer_name':footballer}];yellow_count+=1
 DB.save_result(tid2,int(m['match_no']),1,0,events=events)
 if yellow_count==2:break
assert yellow_count==2
active=[a for a in DB.active_absences(tid2) if str(a['player_id'])==target and a['normalized_footballer']==DB._norm_scorer_name(footballer)]
assert len(active)==1 and active[0]['reason']=='yellow_accumulation',active
print('YELLOW ACCUMULATION CREATED PASS',active[0]['source_match_no'])
# progress until target's next actually played match and ensure suspension is served there
served_on=None
for _ in range(30):
 b=DB.bundle(tid2);m=DB.current_match_from(b['matches'],b['meta'].get('extra') or {})
 if not m:break
 pids={str(m.get('home_player_id') or ''),str(m.get('away_player_id') or '')}
 no=int(m['match_no']);DB.save_result(tid2,no,1,0,events=[])
 if target in pids:
  served_on=no;break
assert served_on is not None
remaining=[a for a in DB.active_absences(tid2) if str(a['player_id'])==target and a['normalized_footballer']==DB._norm_scorer_name(footballer)]
assert not remaining,remaining
with DB.connect() as c:
 row=DB._fetchone(c,"SELECT served_match_no FROM tournament_absences WHERE tournament_id=? AND player_id=? AND normalized_footballer=? AND reason='yellow_accumulation'",(tid2,target,DB._norm_scorer_name(footballer)))
assert int(row['served_match_no'])==served_on,(row,served_on)
print('YELLOW SUSPENSION SERVED PASS',served_on)

# 3) Summary parser source contract is explicitly FC27-real and does not infer SOT.
api_src=(ROOT/'mobile_api.py').read_text()
assert 'summary-v3-auto-validation' in api_src
assert 'Czas odzyskania piłki' in api_src and 'Celność strzałów' in api_src
assert 'Never derive it from Shot Accuracy' in api_src
print('SUMMARY FC27 CONTRACT PASS')

# 4) mobile source shows teams while uploading and auto-triggers final assignment.
mobile_src=(ROOT/'mobile/src/FifaScreen.tsx').read_text()
assert 'NASTĘPNY MECZ — MOŻECIE JUŻ USTAWIAĆ' in mobile_src
assert "upcoming.home_team" in mobile_src and "upcoming.away_team" in mobile_src
assert 'autoFinalRef' in mobile_src and 'api.teamReveal(t.id)' in mobile_src
print('MOBILE UX CONTRACT PASS')
