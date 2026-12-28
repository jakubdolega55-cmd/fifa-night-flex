"""R49: real revision invalidation + coalesced reads under concurrent load."""
import os
os.environ['FIFA_GALA_TEST_MODE']='1'
from de456_draw_smoke import setup
from unittest.mock import patch
import asyncio
import threading
import httpx
import mobile_api
from datetime import datetime, timezone

db,tid=setup(3,'league3_final')
db.set_test_mode(tid,False)
db.save_result(tid,db.current_match_from(db.matches(tid),db.bundle(tid)['meta']['extra'])['match_no'],3,2)
year=datetime.now(timezone.utc).year
mobile_api.db=db
db.current_awards_season()
# First idle GET computes; repeated GETs reuse the revision-checked Awards cache.
with patch.object(db,'annual_awards',wraps=db.annual_awards) as compute:
    first=db.awards_gala_status(year)
    assert first['status']=='idle' and first['available']
    for _ in range(5):assert db.awards_gala_status(year)==first
    assert compute.call_count==1,compute.call_count
    # A revision change invalidates even while the Gala is idle.
    with db.connect() as conn:db._setting_set_conn(conn,'test_r49_revision','1')
    assert db.awards_gala_status(year)['status']=='idle'
    assert compute.call_count==2

async def concurrent():
    original=db.awards_gala_status
    entered=threading.Event()
    release=threading.Event()
    count=0
    def slow(*args,**kwargs):
        nonlocal count
        count+=1
        entered.set()
        if not release.wait(5):raise AssertionError('slow response was not released')
        return original(*args,**kwargs)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mobile_api.app),base_url='http://test') as client:
        with patch.object(db,'awards_gala_status',side_effect=slow):
            pending=[asyncio.create_task(client.get(f'/api/v1/gala/{year}')) for _ in range(24)]
            try:
                for _ in range(100):
                    if entered.is_set():break
                    await asyncio.sleep(.01)
                assert entered.is_set()
                await asyncio.sleep(.1)
                # Independent liveness should finish even while the database read is held.
                health=await asyncio.wait_for(client.get('/api/v1/health'),timeout=1)
                assert health.status_code==200 and health.json()['revision']=='R49'
                assert count==1,count
            finally:release.set()
            result=await asyncio.gather(*pending)
            assert all(r.status_code==200 and r.json()['status']=='idle' for r in result)
            assert count==1,count
            assert (await client.get(f'/api/v1/gala/{year}')).status_code==200
            assert count==2,count
asyncio.run(concurrent())
print('PASS R49: idle cache + revision invalidation, 24 concurrent Gala reads share one DB read, health independently responds')
