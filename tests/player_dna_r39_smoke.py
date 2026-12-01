"""Shared, real-match calibration; outcomes and volume differentiate styles."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from player_ratings import player_dna,dna_reference,classify_dna,DNA_LABELS

def side(xg,shots):return {'xg_for':xg,'shots_for':shots}
ref=dna_reference([(4,1,side(3.2,12),side(1.0,4))]*10)
assert ref['source']=='fifa_night' and ref['matches']==10 and ref['goals']==2.5 and ref['shots']==8
assert dna_reference([(4,1,side(3.2,12),side(1,4))]*9)['source']=='fixed'
assert dna_reference([(4,1,side(-1,12),side(1,4))]*10)['source']=='fixed'
assert dna_reference([(1,0,side(.5,2),side(0,0))]*10)['source']=='fifa_night'
def match(gf,ga,xg,xga,shots,pos,result):
    return {'gf':gf,'ga':ga,'summary':{'xg_for':xg,'xg_against':xga,'shots_for':shots,'possession_for':pos,'possession_against':100-pos},'pressure':{'decisive':{'W':1,'D':.5,'L':0}[result]},'result':result}
def axes(d):return {a['key']:a['value'] for a in d['axes']}
strong=player_dna([match(4,1,3.2,1,12,55,'W')]*9+[match(1,2,1,2,4,50,'L')],ref)
weak=player_dna([match(1,4,1,3.2,4,45,'L')]*9+[match(2,1,2,1,8,50,'W')],ref)
a,b=axes(strong),axes(weak)
assert a['attack']>=80 and a['defense']>=80 and a['mentality']>=80 and a['consistency']>=80,(a,b)
assert a['attack']-b['attack']>=30 and a['defense']-b['defense']>=30 and a['consistency']-b['consistency']>=35,(a,b)
assert strong['style']!=weak['style'] and weak['style']!='Kliniczny egzekutor',(strong['style'],weak['style'])
assert strong['reference']==weak['reference'] and weak['results_detail']['wins']==1
assert player_dna([match(1,4,1,3.2,4,45,'L')]*4,ref)['style'] is None
# Old screenshot vectors: test naming in isolation; not a replay of actual players.
old=[(71,86,72,69,70,67),(59,89,64,60,45,65),(55,91,59,64,59,61),(41,83,62,56,63,53),(33,75,47,38,58,50)]
names=[classify_dna(dict(zip(DNA_LABELS,v)))[0] for v in old]
assert names==['Kompletny zawodnik','Skuteczny bez piłki','Styl w trakcie kształtowania','Kontrola bez zagrożenia','Poszukujący rytmu'],names
# Shootout results change official result quality without changing real goal difference.
assert axes(player_dna([match(2,2,2,2,8,50,'W')]*10,ref))['consistency']>axes(player_dna([match(2,2,2,2,8,50,'L')]*10,ref))['consistency']
print('R39 shared calibration, coverage, outcomes, distinct styles PASS')
print('Synthetic strong 9W/1L:',a,strong['style'])
print('Synthetic weak 1W/9L:',b,weak['style'])
print('R38 screenshot vectors, names only:',names)
