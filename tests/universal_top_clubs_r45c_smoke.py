"""R45-C: official main-final success, distinct clubs, Final Three and club balance."""
import os,sys,tempfile,types,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_r45c_'));sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None)
try: import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try: import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rows=types.ModuleType('psycopg.rows');rows.dict_row=object();ps.rows=rows;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rows
from database import Database,now_iso
from logic import strong_team_multiplier,fc27_real_player_multiplier,allowed_teams
for name in ('FC Barcelona','Barcelona','Barça'):
    for place,expected in [(1,.40),(2,.60),(3,1.0),(None,1.0)]:
        assert strong_team_multiplier(name,place,'FC27','clubs')==expected
    assert strong_team_multiplier(name,1,'FC26','clubs')==1
    assert strong_team_multiplier(name,1,'FC27','national')==1
assert strong_team_multiplier('Real Madryt',1,'FC27','clubs')==.25
assert strong_team_multiplier('Manchester City',1,'FC27','clubs')==1
assert fc27_real_player_multiplier('FC Barcelona','A','FC27','clubs',{'A':.1})==1
assert 'FC Barcelona' in allowed_teams(5,'FC27','clubs',True)
print('PASS Barcelona shares PSG handicap, Real-specific penalty unchanged, FC26 and national unchanged')
D=Database();D.init_schema();now=now_iso();year=int(now[:4]);D.current_awards_season()
with D.connect() as c:
    for pid in 'ABC':
        c.execute(D._sql('INSERT INTO players (id,name,normalized_name,created_at) VALUES (?,?,?,?)'),(pid,pid,pid.casefold(),now))
    def tournament(tid,fmt,teams,matches,champ=None,status='completed',test=0):
        c.execute(D._sql('INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at,completed_at,champion_player_id) VALUES (?,?,?,?,0,\'FC27\',1,?,?,?)'),(tid,status,status,test,now,now if status=='completed' else None,champ))
        c.execute(D._sql('INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES (?,?,?,\'[]\',\'{}\',\'{}\',1,0)'),(tid,len(teams),fmt))
        for i,(pid,team) in enumerate(teams.items(),1):
            c.execute(D._sql('INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,1,?,?)'),(tid,pid,team,i,'A' if fmt.startswith('groups') else '',i))
        for no,(stage,h,a,hs,aw) in enumerate(matches,1):
            w=h if hs>aw else a if aw>hs else None
            c.execute(D._sql('INSERT INTO matches (id,tournament_id,match_no,stage,group_name,home_player_id,away_player_id,home_score,away_score,winner_player_id,played_at,match_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,\'played\')'),(str(uuid.uuid4()),tid,no,stage,'A' if stage=='GROUP' else '',h,a,hs,aw,w,now))
    tournament('semi','swiss8',{'A':'Arsenal','B':'Inter','C':'Napoli'},[('SF','A','B',0,1),('FINAL','B','C',1,0)],'B')
    tournament('de','double4',{'A':'Bayern Monachium','B':'Inter','C':'Napoli'},[('WB_FINAL','A','B',1,0),('LB_FINAL','A','C',0,1),('FINAL','B','C',2,0)],'B')
    tournament('final3','groups9_barrage_final3',{'A':'FC Barcelona','B':'PSG','C':'Liverpool'},[('FINAL3','A','B',2,0),('FINAL3','B','C',1,0),('FINAL3','A','C',3,0)],'A')
    tournament('final','league3_final',{'A':'FC Barcelona','B':'PSG','C':'Liverpool'},[('LEAGUE','A','B',2,0),('FINAL','A','B',2,0)],'A')
    tournament('duel','duel1v1',{'A':'Real Madryt','B':'Manchester City'},[('DUEL','A','B',5,0)],'A')
    tournament('test','league3_final',{'A':'AC Milan','B':'Tottenham'},[('FINAL','A','B',5,0)],'A',test=1)
    tournament('unfinished','groups9_barrage_final3',{'A':'Chelsea','B':'Tottenham','C':'Liverpool'},[('FINAL3','A','B',5,0)],status='active')
aw=D.annual_awards(year);cat=next(x for x in aw['categories'] if x['key']=='universal');by={x['id']:x for x in cat['candidates']}
a,b=by['A'],by['B'];assert a['teams_count']==4 and a['successful_teams']==1,a
assert b['teams_count']==3 and b['successful_teams']==2,b
for row in (a,b):
    expected=.55*(100*row['successful_teams']/row['teams_count'])+5*min(row['teams_count'],6)+.15*row['win_pct']
    assert abs(row['score']-expected)<.011,(row,expected)
    assert row['score']<=100
assert D.cached_annual_awards(year)==aw
print('PASS main final only, DE bracket finals excluded, Final Three top two, distinct clubs, incomplete/test/duel excluded from success, 55/30/15')
