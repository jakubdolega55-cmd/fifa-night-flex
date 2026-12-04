"""R40: names for observed R39 vectors; no recalibration or personalised rules."""
from pathlib import Path
import sys
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from player_ratings import classify_dna,DNA_LABELS
vectors=[(91,65,82,74,70,73),(70,63,70,60,45,66),(65,67,61,66,59,66),(47,54,67,52,63,55),(32,43,42,22,58,33)]
expected=['Kompletny zawodnik','Pragmatyk bez piłki','Zrównoważony taktyk','Kontrola bez zagrożenia','Bezradny pod presją']
assert [classify_dna(dict(zip(DNA_LABELS,v)))[0] for v in vectors]==expected
for v,style in [((30,30,70,60,55,60),'Bezzębny atak'),((60,65,25,60,55,60),'Dziurawa obrona'),((60,65,60,20,55,65),'Pęka pod presją'),((55,25,60,60,55,60),'Nieskuteczny finalizator')]:
 assert classify_dna(dict(zip(DNA_LABELS,v)))[0]==style,(v,classify_dna(dict(zip(DNA_LABELS,v))))
assert classify_dna(dict(zip(DNA_LABELS,[70,65,70,None,45,66])))[0] is None
app=(root/'app.py').read_text();mobile=(root/'mobile/src/PlayerRatings.tsx').read_text();awards=(root/'mobile/src/AwardsScreen.tsx').read_text();fifa=(root/'mobile/src/FifaScreen.tsx').read_text()
assert 'st.caption(dna["style_reason"])' not in app and '{dna.style_reason}' not in mobile
assert 'Jak liczymy' not in app and 'Jak liczymy' not in mobile  # R42 removes explanation from profile
assert 'AWARD_QUIPS' not in app+awards and 'MATCH_BANTER' not in app+fifa
assert 'RESETUJ WSZYSTKICH LAUREATÓW I GALĘ' in app and 'POTWIERDŹ PIŁKARZA' in fifa
print('R40 styles, observed screenshot vectors, UI caption cleanup PASS:',expected)
