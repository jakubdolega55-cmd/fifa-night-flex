"""Read-only score variants, estimate refresh, gala controls and season isolation."""
import os
os.environ.update(FIFA_GALA_TEST_MODE='1',ADMIN_PASSWORD='test-admin',MOBILE_TOKEN_SECRET='test-secret')
from de456_draw_smoke import setup
from fastapi.testclient import TestClient
from logic import group_table
from night_live import facts,scenarios
from night_sim import forecast
from night_wrapped import comeback,build_wrapped
from database import Database
import mobile_api


def fixture(h,a,x,y,n):
    return dict(home_player_id=h,away_player_id=a,home_score=x,away_score=y,match_no=n,group_name='A',
                home_name=h,away_name=a,stage='GROUP',winner_player_id=None if x==y else h if x>y else a)


def variant(prev,x,y):
    ids=['Beniu','Kubsi','Jaro']
    cur=fixture(*ids[:2],None,None,3)
    bundle=dict(meta={'format_key':'groups6'},players=[dict(name=p,player_id=p) for p in ids],matches=prev+[cur])
    data=scenarios(Database,bundle,cur,{'A':group_table(ids,prev,{})})
    selected=[r['outcome'] for r in data['bands'] if r['sign']==(x>y)-(x<y) and r['margin']<=abs(x-y)
              and (r['end'] is None or abs(x-y)<=r['end']) and r['low']<=min(x,y)
              and (r['high'] is None or min(x,y)<=r['high'])]
    assert len(selected)==1
    return selected[0]


def check():
    prev=[fixture('Beniu','Jaro',0,2,1),fixture('Kubsi','Jaro',1,0,2)]
    assert 'Beniu' not in variant(prev,1,0) and 'Beniu' in variant(prev,2,0)
    prev=[fixture('Beniu','Jaro',0,1,1),fixture('Kubsi','Jaro',1,0,2)]
    assert 'losowanie' in variant(prev,1,0)
    assert 'Jaro' not in variant(prev,3,2) and 'Beniu' in variant(prev,3,2)
    prev[1]=fixture('Kubsi','Jaro',0,1,2)
    assert 'Karne dla Beniu' in variant(prev,1,1) and 'Karne dla Kubsi' in variant(prev,1,1)
    pitch=Database._stats_score_pair
    m=fixture('Beniu','Jaro',3,2,1)
    assert comeback(m,['Jaro']*2+['Beniu']*3,pitch)[1]=='0:2 → 3:2'
    assert comeback(m,['Jaro','Beniu','Beniu','Beniu'],pitch) is None
    assert facts('Jaro','Beniu',[m]*3,Database._result_for_player,pitch)[0].startswith('Beniu bez porażki')
    db,tid=setup(3,'league3_final')
    mobile_api.db=db
    client=TestClient(mobile_api.app)
    token=client.post('/api/v1/auth/controller',json={'password':'test-admin'}).json()['token']
    auth={'Authorization':f'Bearer {token}'}
    def live():
        return client.get('/api/v1/live').json()['tournament']
    def simulate():
        return forecast(db,db.bundle(tid),db.standings(tid),wait=True)
    path='/api/v1/gala-season/1/wrapped'
    assert client.post(path).status_code==401
    assert client.post(path,headers=auth).status_code==409
    assert client.post(path.replace('/1/','/2/'),headers=auth).status_code==409
    db.set_test_mode(tid,False)
    before=db.matches(tid)
    assert live()['analysis']['forecast']
    initial=simulate()
    assert initial['trials']==10000 and live()['analysis']['forecast']==initial and db.matches(tid)==before
    one=live()['current_match']
    db.save_result(tid,one['match_no'],3,2)
    changed=simulate()
    assert all('delta' in row for row in changed['rows'])
    assert changed==live()['analysis']['forecast']
    db.undo_last_result(tid)
    assert simulate()==initial
    db.save_result(tid,one['match_no'],3,2)
    two=live()['current_match']
    db.save_result(tid,two['match_no'],2,0)
    assert live()['analysis']['scenarios']['bands']
    assert len(build_wrapped(db,db.current_awards_season())['slides'])>=5
    try:
        build_wrapped(db,{'season_no':2,'started_at':'9999-12-01'})
        raise AssertionError('Previous-season games leaked')
    except ValueError:
        pass
    res=client.post(path,headers=auth)
    assert res.status_code==200,res.text
    data=res.json()
    assert data['current_category'] is None and data['winner_summary']==[] and data['status']=='idle'
    reel=data['wrapped']
    assert all(set(s)=={'kicker','value','detail'} for s in reel['slides'])
    assert reel['slides'][1]['value']=='2' and reel['slides'][2]['value']=='7'
    assert client.get('/api/v1/gala/'+str(mobile_api._current_awards_year())).json()['wrapped']==reel
    assert client.post(path,headers=auth).json()['wrapped']['id']!=reel['id']
    started=client.post('/api/v1/gala-season/1/start',headers=auth).json()
    assert started['waiting_for_tv'] and started['wrapped'] is None
    assert client.post(path,headers=auth).status_code==409
    assert client.get('/api/v1/gala-season/1').json()['status']=='running'
    print('PASS R48')

if __name__=='__main__':
    check()
