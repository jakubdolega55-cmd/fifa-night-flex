"""R42: changes to comparison, threshold and read paths. Isolated synthetic SQLite."""
from pathlib import Path
import runpy
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
fixture=runpy.run_path(str(ROOT/'tests/competition_r41_b_smoke.py'))
D,client,year=fixture['D'],fixture['client'],fixture['year']
import rivalry
# Exact 50-point boundary; pre-match values, not today's or rounded display ratings.
match={'tournament_id':'X','match_no':1,'home_player_id':'A','away_player_id':'B'}
for gap,expected in [(49.99,0),(50,1),(50.01,1),(74.9,1)]:
    changes={('X',1,'A'):{'elo':1010.,'delta':10.},('X',1,'B'):{'elo':990.+gap,'delta':-10.}}
    with patch.object(rivalry,'replay_elo',return_value=([{'player_id':'A','name':'A'},{'player_id':'B','name':'B'}],changes,{})):
        rows=rivalry.competition_rows([match],{'history':[]},lambda m,p:'W' if p=='A' else 'L',{'X'})[0][3]
        assert sum(r['score'] for r in rows)==expected,(gap,rows)
# Neutral ties, context counts, missing data and correct lower-is-better metrics.
for g,l,a,b,want in [('Wyniki','Zwycięstwa',10,15,'b'),('Wyniki','Tytuły',2,1,'a'),('Wyniki','Porażki',2,5,'a'),('Wyniki','Mecze',20,31,None),('ELO','Pozycja ELO',1,3,'a'),('Summary','xGA / mecz',1.2,0.8,'b'),('Summary','Posiadanie %',60,40,None),('Wyniki','Gole',3,3,None),('Summary','xG / mecz',None,1.3,None),('Trofea','Aktualny mistrz','NIE','TAK','b'),('Drużyny','Najczęściej używana','A','B',None)]:
    assert rivalry.comparison_advantage(g,l,a,b)==want,(g,l,a,b,want)
comp=client.get('/api/v1/stats/compare/A/C').json()
assert all('better' in row for row in comp['rows'])
assert next(r for r in comp['rows'] if r['label']=='Mecze')['better'] is None
# Annual calculation no longer computes unused placements.
with patch.object(D,'_placement_order_conn',side_effect=AssertionError('unused placement query')):
    awards=D.annual_awards(year)
assert len([c for c in awards['categories'] if not c['award']])==13
# Opening season navigation cannot trigger heavy gala or awards rebuild.
with patch.object(D,'annual_awards',side_effect=AssertionError('eager annual calculation')),patch.object(D,'awards_gala_status',side_effect=AssertionError('eager gala calculation')):
    nav=client.get('/api/v1/awards-seasons')
    assert nav.status_code==200 and isinstance(nav.json()['gala_nav_visible'],bool)
# Read data once per profile instead of recomputing achievement center/awards for trophy case.
with patch.object(D,'achievement_center',wraps=D.achievement_center) as ach,patch.object(D,'player_award_wins',wraps=D.player_award_wins) as aw:
    data=client.get('/api/v1/players/A').json()
    assert data['achievement']['count']==data['trophy_case']['badge_count']
    assert data['awards']==data['trophy_case']['awards'] and ach.call_count==1 and aw.call_count==1
with patch.object(D,'_official_matches_conn',wraps=D._official_matches_conn) as official:
    ranking=client.get('/api/v1/stats/players').json()
    assert ranking['elo_ranking'] and official.call_count==1
print('PASS R42: 50 ELO boundary, comparison directions/ties/missing, no unused placements, lightweight gala nav, profile and ranking query reuse')
