"""Simulate every tournament size and every stage against isolated SQLite snapshots."""
import re
from collections import defaultdict
from de456_draw_smoke import setup
from logic import FORMAT_LABELS
from night_sim import Forecast
from night_live import scenarios

def drive(fmt):
    n=int(re.search(r'\d+',fmt)[0])
    db,tid=setup(n,fmt)
    seen=0
    for _ in range(60):
        b=db.bundle(tid)
        if b['tournament']['status']=='completed':
            assert seen
            db.start_new()
            return
        if fmt in ('double5','double7','double8'):
            get,draw,ack={
                'double5':(db.double5_draw_state, db.reveal_double5_opponent, db.ack_double5_draw),
                'double7':(db.double7_combined_draw_state, db.reveal_double7_combined_draw,db.ack_double7_combined_draw),
                'double8':(db.double_wb_draw_state,db.reveal_double_wb_draw,db.ack_double_wb_draw)
            }[fmt]
            s=get(tid)
            if s and not s.get('ack'):
                draw(tid);ack(tid);continue
        if fmt.startswith('groups') and not fmt.startswith('groups9') and db.group_playoff_reveal_state(tid):
            db.ack_group_playoffs(tid);continue
        ev=db.big_visible_draw_state(tid)
        if ev:
            db.reveal_big_visible_draw(tid,ev['kind']);db.ack_big_visible_draw(tid,ev['kind']);continue
        b=db.bundle(tid)
        tables=db.standings(tid)
        cur=db.current_match_from(b['matches'],b['meta']['extra'])
        assert cur,(fmt,seen)
        sc=scenarios(db,b,cur,tables)
        if sc:
            for x in range(8):
                for y in range(8):
                    assert sum(row['sign']==(x>y)-(x<y) and row['margin']<=abs(x-y)
                               and (row['end'] is None or row['end']>=abs(x-y)) and row['low']<=min(x,y)
                               and (row['high'] is None or row['high']>=min(x,y)) for row in sc['bands'])==1
        run=Forecast(b,tables,{}, {},defaultdict(lambda:[0,0]),5,db._group_advancement_cutoff,'test')
        data=run.simulate(45)
        assert abs(sum(r['champ'] for r in data['rows'])-100)<1e-6
        assert abs(sum(r['final'] for r in data['rows'])-(300 if data['final_label']=='Final Three' else 200))<1e-6
        assert all(r['champ']<=r['final']<=100 for r in data['rows'])
        if cur['stage']=='FINAL':
            assert all(r['final']==(100 if r['player_id'] in (cur['home_player_id'],cur['away_player_id']) else 0)
                       for r in data['rows'])
        assert db.matches(tid)==b['matches']
        db.save_result(tid,cur['match_no'],2,1 if seen%3 else 3)
        seen+=1
    raise AssertionError(fmt)

if __name__=='__main__':
    for fmt in FORMAT_LABELS:
        if fmt!='duel1v1':
            print(fmt,flush=True)
            drive(fmt)
