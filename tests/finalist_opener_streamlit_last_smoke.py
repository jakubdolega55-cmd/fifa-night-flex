import os,sys,tempfile,types,random
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp(prefix='fifa_finalist_open_'));sys.path.insert(0,str(ROOT));os.environ.pop('DATABASE_URL',None)
try: import streamlit  # noqa
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:(lambda f:f);sys.modules['streamlit']=st
try: import psycopg  # noqa
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rows=types.ModuleType('psycopg.rows');rows.dict_row=object();ps.rows=rows;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rows
from database import Database
from logic import optimize_opening_order

def m(no,h,a):
    return {'match_no':no,'home_player_id':h,'away_player_id':a,'home_score':None,'away_score':None,'match_status':'pending','played_at':None}

def main():
    db=Database()
    # Even with a newcomer in the finalist match, a clean opener must win.
    extra={
        'smart_scheduler':True,
        'match_play_order':[1,2,3],
        'scheduler_tiebreak':{'1':.1,'2':.2,'3':.3},
        'cross_tournament_priority':{
            'new_player_ids':['new'],
            'previous_finalist_player_ids':['champ','runner'],
        },
    }
    matches=[m(1,'new','runner'),m(2,'a','b'),m(3,'champ','c')]
    chosen=db.current_match_from(matches,extra)
    assert chosen['match_no']==2,chosen
    print('PASS smart scheduler avoids BOTH previous finalists in tournament opener')

    # Precomputed opening order uses the same policy before smart scheduling.
    plan=[
        {'match_no':1,'stage':'GROUP','group_name':'A','home':'P:new','away':'P:runner'},
        {'match_no':2,'stage':'GROUP','group_name':'B','home':'P:a','away':'P:b'},
        {'match_no':3,'stage':'GROUP','group_name':'A','home':'P:champ','away':'P:c'},
    ]
    ordered=optimize_opening_order(plan,{'new':20,'runner':0,'champ':0,'a':3,'b':2,'c':1},random.Random(7),['new'],['champ','runner'])
    first={ordered[0]['home'][2:],ordered[0]['away'][2:]}
    assert not first.intersection({'champ','runner'}),ordered
    print('PASS precomputed opening order protects both previous finalists before newcomer priority')

    # Streamlit source contract: penultimate wheel stays visible; the final slot is
    # assigned without a wheel and its result remains visible before structure draw.
    src=(ROOT/'app.py').read_text(encoding='utf-8')
    assert 'if len(remaining)==1 and len(after_pool)==1:' in src and 'POKAŻ OSTATNI PRZYDZIAŁ' in src
    assert 'final_auto_reveal_' in src and 'OSTATNI PRZYDZIAŁ • BEZ LOSOWANIA' in src
    assert 'if len(hidden)==1 and len(remaining_pool)==1:' in src and 'result=db.reveal_next_team(tid)' in src
    assert 'if not pending.get("auto_assigned"):' in src
    print('PASS Streamlit penultimate wheel is preserved and final assignment is visible')

    # Backend preserves the auto flag into pending WC state so reruns know not to animate.
    db.init_schema()
    from logic import allowed_teams
    tid=db.create_tournament([f'P{i}' for i in range(8)],8,'groups8_sf',allowed_teams(8,'FC27',team_mode='nationals'),True,0,[True]*8,'FC27','nationals')
    last=None
    for _ in range(8):
        r=db.reveal_next_team(tid); assert r
        if r.get('wildcard'):
            if r.get('auto_assigned'):
                last=r; break
            for team in db.available_wildcard_suggestions(tid):
                try: db.confirm_wildcard_team(tid,r['player_id'],team); break
                except ValueError: pass
        if r.get('auto_assigned'):
            last=r;break
    assert last and last.get('auto_assigned') is True,last
    if last.get('wildcard'):
        pending=db.pending_wildcard(tid)
        assert pending and pending.get('auto_assigned') is True,pending
    print('PASS FC27 nationals final assignment carries auto-assignment contract')
    print('FINALIST OPENER + STREAMLIT LAST DRAW SMOKE PASS')

if __name__=='__main__':main()
