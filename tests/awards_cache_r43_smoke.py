"""R43-A: database-backed revision, read-only cache, cross-connection writes."""
import runpy
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
f=runpy.run_path(str(ROOT/'tests/competition_r41_b_smoke.py'))
D,client,year=f['D'],f['client'],f['year']
from database import Database
from awards_cache import revision
from copy import deepcopy
other=Database(); other.sqlite_path=D.sqlite_path
baseline=D.annual_awards(year)
with patch.object(D,'annual_awards',wraps=D.annual_awards) as compute:
    assert D.cached_annual_awards(year)==baseline
    assert compute.call_count==1
    warm=D.cached_annual_awards(year); assert warm==baseline and compute.call_count==1
    warm['categories'].clear();assert D.cached_annual_awards(year)==baseline
    # API and Streamlit-equivalent second instance share cache in this process.
    with patch.object(other,'annual_awards',side_effect=AssertionError('unexpected recompute')):
        assert other.cached_annual_awards(year)==baseline
    assert client.get(f'/api/v1/awards/{year}').json()['overview']==baseline['overview']
    assert compute.call_count==1
    token=revision(D)
    # External transaction changes a real result. Rollback must not invalidate.
    try:
        with other.connect() as c:
            c.execute("UPDATE matches SET home_score=home_score+1 WHERE tournament_id='current' AND match_no=1")
            raise RuntimeError('rollback')
    except RuntimeError:pass
    assert revision(D)==token and D.cached_annual_awards(year)==baseline and compute.call_count==1
    with other.connect() as c:
        c.execute("UPDATE matches SET home_score=home_score+1 WHERE tournament_id='current' AND match_no=1")
    assert revision(D)!=token
    updated=D.cached_annual_awards(year); assert updated==D.annual_awards(year) and updated['overview']['goals']==baseline['overview']['goals']+1
    assert compute.call_count==3
    # Award selection changes through another DB instance.
    other.set_award_selection(year,'player_year','A','A')
    assert D.cached_annual_awards(year)['selections']['player_year']['id']=='A'
    other.clear_award_selection(year,'player_year')
    assert 'player_year' not in D.cached_annual_awards(year)['selections']
    with other.connect() as c:
        c.execute("UPDATE matches SET home_score=home_score-1 WHERE tournament_id='current' AND match_no=1")
    assert D.cached_annual_awards(year)==baseline
# Mid-computation revision change: stale data must not be cached.
with other.connect() as c:c.execute("UPDATE players SET name='A2' WHERE id='A'")
real=D.annual_awards; count=[0]
def during(y):
    value=real(y);count[0]+=1
    if count[0]==1:
        with other.connect() as c:c.execute("UPDATE players SET name='A3' WHERE id='A'")
    return value
with patch.object(D,'annual_awards',side_effect=during):
    assert D.cached_annual_awards(year)==real(year) and count[0]==2
    assert D.cached_annual_awards(year)==real(year) and count[0]==2
print('PASS R43-A: cold/warm, API, copy isolation, rollback, external writes, selection, concurrent revision change')
