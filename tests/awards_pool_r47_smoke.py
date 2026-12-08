"""Bulk laureate selection, one write per pool, cache and stale form safety."""
import os, sys, tempfile, types, ast, json
from datetime import datetime, timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));os.chdir(tempfile.mkdtemp(prefix='fifa_r47_'));os.environ.pop('DATABASE_URL',None)
try:import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit');st.secrets={};st.cache_resource=lambda *a,**k:lambda f:f;sys.modules['streamlit']=st
try:import psycopg
except ModuleNotFoundError:
    ps=types.ModuleType('psycopg');rs=types.ModuleType('psycopg.rows');rs.dict_row=object();ps.rows=rs;sys.modules['psycopg']=ps;sys.modules['psycopg.rows']=rs
from database import Database, AWARD_PRIORITY_GROUPS, AWARDS_SEASON_NO_KEY
from awards_cache import revision
from unittest.mock import patch
from copy import deepcopy
D=Database();D.init_schema();year=datetime.now(timezone.utc).year;season=D.current_awards_season()['season_no']
keys=AWARD_PRIORITY_GROUPS[0][2];other=AWARD_PRIORITY_GROUPS[1][2][0]
D.set_award_selection(year,other,'outside','Outside')
prior=D.award_selections(year);assert other in prior
expected={k:prior.get(k) for k in keys}
choices={k:{'id':str(i),'name':f'Player {i}'} if i<3 else None for i,k in enumerate(keys)}
base=revision(D)
with patch.object(D,'_setting_set_conn',wraps=D._setting_set_conn) as write:
    assert D.save_award_selection_pool(year,season,choices,expected)==3
    assert write.call_count==1,write.call_args_list
assert revision(D)[1]==base[1]+1
saved=D.award_selections(year);assert len(saved)==4 and saved[other]==prior[other]
assert len({saved[k]['selected_at'] for k in keys[:3]})==1
expected={k:saved.get(k) for k in keys};base=revision(D)
assert D.save_award_selection_pool(year,season,choices,expected)==0
assert D.award_selections(year)==saved and revision(D)==base
# Stale edit: no partial writes even when one changed candidate is still valid.
other_db=Database();other_db.sqlite_path=D.sqlite_path
other_db.set_award_selection(year,keys[0],'new','New')
new=dict(choices);new[keys[1]]={'id':'replacement','name':'Replacement'}
before=D.award_selections(year)
try:D.save_award_selection_pool(year,season,new,expected)
except ValueError:pass
else:raise AssertionError('stale pool accepted')
assert D.award_selections(year)==before
expected={k:before.get(k) for k in keys};new={k:(before.get(k) or None) for k in keys};new[keys[0]]=None
assert D.save_award_selection_pool(year,season,new,expected)==1
assert keys[0] not in D.award_selections(year) and D.award_selections(year)[other]==prior[other]
for invalid,exp in [({other:None,keys[0]:None},{other:None,keys[0]:None}),({keys[0]:{'id':'','name':'bad'}},{keys[0]:None})]:
    before=D.award_selections(year)
    try:D.save_award_selection_pool(year,season,invalid,exp)
    except ValueError:pass
    else:raise AssertionError('invalid pool accepted')
    assert D.award_selections(year)==before
# Forced failure after the single SQL write rolls back the entire pool.
before=D.award_selections(year);base=revision(D);write=D._setting_set_conn
def fail(conn,key,value):
    write(conn,key,value)
    raise RuntimeError('simulated failure')
with patch.object(D,'_setting_set_conn',side_effect=fail):
    try:D.save_award_selection_pool(year,season,{keys[0]:{'id':'x','name':'X'},keys[1]:None},{k:before.get(k) for k in keys[:2]})
    except RuntimeError:pass
    else:raise AssertionError('failure expected')
assert D.award_selections(year)==before and revision(D)==base
with D.connect() as c:D._setting_set_conn(c,AWARDS_SEASON_NO_KEY,str(season+1))
try:D.save_award_selection_pool(year,season,{keys[0]:None},{keys[0]:None})
except ValueError:pass
else:raise AssertionError('old season accepted')
assert D.award_selections(year)=={}
# Exercise the exact Streamlit loop with stub widgets, not a separately implemented UI.
src=(ROOT/'app.py').read_text(encoding='utf-8');tree=ast.parse(src)
loop=next(n for n in ast.walk(tree) if isinstance(n,ast.For) and isinstance(n.iter,ast.Call) and isinstance(n.iter.func,ast.Name) and n.iter.func.id=='enumerate' and any(isinstance(x,ast.Name) and x.id=='award_priority_groups' for x in ast.walk(n.iter)))
code=compile(ast.Module(body=[loop],type_ignores=[]),'app.py','exec')
from contextlib import contextmanager
import hashlib
class FakeSt:
    def __init__(self,submit):self.submit=submit;self.forms=[];self.session_state={};self.inside=False;self.errors=[]
    def markdown(self,*a):pass
    def caption(self,*a):pass
    def divider(self):pass
    def error(self,e):self.errors.append(e)
    @contextmanager
    def form(self,key):
        assert not self.inside;self.inside=True;self.forms.append(key)
        try:yield
        finally:self.inside=False
    def selectbox(self,label,*,options,index,format_func,key):
        assert self.inside
        # First two categories selected, leave third blank by default.
        if self.submit and any(key.endswith('_'+k) for k in keys[:2]):return 'A'
        return options[index]
    def form_submit_button(self,title,**kwargs):
        assert self.inside;return self.submit and '1/4' in title
cats={k:{'key':k,'title':k,'candidates':[{'id':'A','name':'A'}]} for k in keys[:3]+[other]}
def run_ui(submit):
    st=FakeSt(submit);reruns=[]
    with patch.object(D,'save_award_selection_pool',wraps=D.save_award_selection_pool) as save:
        exec(code,dict(st=st,db=D,year=year,season_no=season+1,scope_key='test',award_priority_groups=AWARD_PRIORITY_GROUPS,cat_by_key=cats,selections=D.award_selections(year),counts={},pick_no=0,hashlib=hashlib,json=json,award_owner_name=lambda *args:None,rr=lambda:reruns.append(True)))
        assert len(st.forms)==2 and not st.errors
        assert save.call_count==int(submit) and len(reruns)==int(submit)
run_ui(False);assert D.award_selections(year)=={}
run_ui(True);assert set(D.award_selections(year))==set(keys[:2])
print('PASS R47: per-pool form, empty defaults, one atomic write, unchanged timestamp, reset, conflict/season guards, rollback and UI wiring')
