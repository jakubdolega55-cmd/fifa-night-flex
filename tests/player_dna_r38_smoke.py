"""R38: calibration, pressure coverage, overlapping style priorities, no fabricated data."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from player_ratings import player_dna, pressure_observations, classify_dna, DNA_LABELS, DNA_STYLE_TIERS

sample={'gf':2,'ga':2,'summary':{'xg_for':2.2,'xg_against':2.2,'shots_for':9,'possession_for':50,'possession_against':50},'pressure':{'close':.5}}
def scores(samples):return {a['key']:a['value'] for a in player_dna(samples)['axes']}
base=scores([sample]*5)
assert 55<=base['attack']<=70 and 55<=base['defense']<=70 and 50<=base['finishing']<=70,base
assert base['possession']==60 and base['mentality']==60 and base['consistency']>65
assert scores([sample]*4)==dict.fromkeys(DNA_LABELS)
assert scores([dict(sample,pressure={})]*5)['mentality'] is None
assert scores([dict(sample,summary=None)]*5)['attack'] is None
assert scores([dict(sample,summary=dict(sample['summary'],possession_against=60))]*5)['possession'] is None
assert scores([dict(sample,summary=dict(sample['summary'],shots_for=0))]*5)['finishing'] is None
# A complete goal sequence is needed to score comeback or lead retention.
assert pressure_observations(2,1,goal_sides=['against','for','for'])=={'close':1.0,'comeback':1.0,'hold_lead':1.0}
assert pressure_observations(1,2,goal_sides=['for','against','against'])=={'close':0.0,'hold_lead':0.0,'comeback':0.0}
assert pressure_observations(2,2,goal_sides=['for','against'])=={'close':.5}
assert pressure_observations(4,0,goal_sides=None)=={}
assert pressure_observations(0,0,shootout='W',decisive=True)=={'shootout':1.0,'decisive':1.0}
assert pressure_observations(0,0,shootout='L')=={'shootout':0.0}
assert pressure_observations(0,0,decisive=True)=={'close':.5,'decisive':.5}
assert pressure_observations(0,3,goal_sides=['against']*3)=={'comeback':0.0}
# Mentality is one observation per match (not one per pressure category).
assert player_dna([dict(sample,pressure={'close':1,'decisive':1,'comeback':1})]*4)['axes'][3]['value'] is None
assert scores([dict(sample,pressure={'close':1})]*5)['mentality']>base['mentality']>scores([dict(sample,pressure={'close':0})]*5)['mentality']
# Quality differentiates stable wins from stable losses, no automatic perfect score for losers.
assert scores([dict(sample,gf=3,ga=0)]*5)['consistency']>scores([dict(sample,gf=0,ga=3)]*5)['consistency']
# Defense and attack improve in expected directions.
assert scores([dict(sample,gf=4)]*5)['attack']>base['attack']
assert scores([dict(sample,ga=0)]*5)['defense']>base['defense']>scores([dict(sample,ga=5)]*5)['defense']
# Same-tier overlap resolved by margin, special style takes priority over generic.
def style(*vals):return classify_dna(dict(zip(DNA_LABELS,vals)))
assert style(90,80,40,65,80,60)[0]=='Ofensywny ryzykant' # stronger fit than dominator
assert style(90,90,70,65,90,60)[0]=='Ofensywny dominator'
assert style(80,90,55,60,35,65)[0]=='Mistrz kontrataku'
assert style(60,85,60,60,60,60)[0]=='Kliniczny egzekutor'
assert style(60,61,60,62,60,60)[0]=='Zrównoważony taktyk'
assert style(26,52,25,60,49,57)[0]=='Styl w trakcie kształtowania'
assert style(70,80,60,None,60,60)[0] is None
# Each declared style must be reachable despite overlap and priority. A seeded
# sample of score vectors verifies the actual decision hierarchy, not real player data.
import random
rng=random.Random(38)
seen={classify_dna(dict(zip(DNA_LABELS,[rng.randrange(20,101) for _ in DNA_LABELS])))[0] for _ in range(25000)}
assert {r[0] for tier in DNA_STYLE_TIERS for r in tier}|{'Zrównoważony taktyk','Styl w trakcie kształtowania'} <= seen
assert all(0<=v<=100 for v in base.values())
print('R38 DNA scales / missing coverage / pressure outcomes / style priority PASS',base)
