"""R43-B: seed idempotency, indexed event reads, season isolation."""
import runpy
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
f=runpy.run_path(str(ROOT/'tests/competition_r41_b_smoke.py'))
D,client,year=f['D'],f['client'],f['year']
import mobile_api as api
with D.connect() as c:
    before=[D._fetchall(c,f'SELECT * FROM {t} ORDER BY id') for t in ('team_scorers','footballer_rosters')]
    queries=[];c.set_trace_callback(queries.append)
    D._seed_scorers_conn(c)
    c.set_trace_callback(None)
    assert len(queries)==2 and all(q.startswith('SELECT') for q in queries),queries
    after=[D._fetchall(c,f'SELECT * FROM {t} ORDER BY id') for t in ('team_scorers','footballer_rosters')]
    assert before==after and len(before[0])>0
    plan=D._fetchall(c,'EXPLAIN QUERY PLAN SELECT * FROM match_events WHERE tournament_id=? AND match_no=? ORDER BY event_order',('current',1))
    assert any('idx_match_events_tid_no_order' in r['detail'] for r in plan),plan
season=D.current_awards_season()['season_no']
assert client.get(f'/api/v1/awards-season/{season}').json()['season']['season_no']==season
# Simulate a season closing between the current-season query and the aggregate read.
with patch.object(D,'cached_annual_awards',return_value={'season':{'season_no':season+1}}),patch.object(D,'awards_season_snapshot',return_value={'season':{'season_no':season},'categories':[]}):
    assert api._season_payload_or_404(season)['season']['season_no']==season
print(f'PASS R43-B: {len(before[0])} scorer seeds / {len(before[1])} roster rows unchanged; 2 SELECT; event index; season isolation')
