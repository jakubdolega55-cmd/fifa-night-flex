"""Simulate remaining FIFA Night fixtures on an immutable snapshot, never on a DB connection."""
from bisect import bisect_left
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from hashlib import sha256
from itertools import permutations
import json
import logging
import math
import random
from threading import RLock

from logic import group_table, weighted_bye_choice
from night_live import cross_key, decider, points_table

TRIALS = 10_000


def poisson_cdf(mean):
    prob = total = math.exp(-mean)
    out = [total]
    while total < 1-1e-12:
        prob *= mean/len(out)
        total += prob
        out.append(total)
    return out


def model(strength, goals):
    """Fit the independent goal means so E[W + D/2] matches adjusted ELO."""
    cdfs = {}
    for h in strength:
        for a in strength:
            if h == a or (h,a) in cdfs:
                continue
            target = 1/(1+10**((strength[a]-strength[h])/400))
            low,high = 0.02,0.98
            for _ in range(16):
                share = (low+high)/2
                home,away = poisson_cdf(goals*share),poisson_cdf(goals*(1-share))
                expected = 0.
                for i,p in enumerate(home):
                    below = away[i-1] if 0<i<=len(away) else float(i>0)
                    upto = away[i] if i<len(away) else 1.
                    expected += (p-(home[i-1] if i else 0))*(below+upto)/2
                if expected < target:
                    low = share
                else:
                    high = share
            cdfs[h,a],cdfs[a,h] = (home,away),(away,home)
    return cdfs


def toss_ties(rows,rng):
    # A pending public lot must be simulated, never replaced with the initial seed.
    i=0
    while i<len(rows):
        n = len(rows[i].get('lot_needed_ids') or []) or 1
        if n>1:
            block = rows[i:i+n]
            rng.shuffle(block)
            rows[i:i+n] = block
        i += n
    return rows


@lru_cache(maxsize=256)
def matchings(ids):
    if not ids:
        return ((),)
    return tuple(((ids[0],x),)+tail for i,x in enumerate(ids[1:],1)
                 for tail in matchings(ids[1:i]+ids[i+1:]))


def swiss_pairs(ids, games, historical):
    # Hard priorities: no immediate rematches, then no repeats. The remaining
    # matching cost is additive; solve each subset once instead of enumerating 945 draws.
    pts = dict.fromkeys(ids,0)
    last, seen, played, wins = {}, Counter(), Counter(), Counter()
    for m in games:
        a,b,w = m['home_player_id'],m['away_player_id'],m['winner_player_id']
        last[a],last[b] = b,a
        seen[a,b]+=1
        seen[b,a]+=1
        for p in (a,b):
            pts[p]+=3 if w==p else int(not w)
            played[p]+=1
            wins[p]+=int(w==p)
    def ratio(p):
        w,n = historical[p]
        return ((w+wins[p])/max(1,n+played[p]),w+wins[p])
    rank={p:i for i,p in enumerate(sorted(ids,key=ratio,reverse=True))}
    cost = {(a,b): (int(last.get(a)==b and last.get(b)==a)*1000000+seen[a,b]*10000+
                     abs(pts[a]-pts[b])*100+abs(rank[a]-rank[b]))
            for i,a in enumerate(ids) for b in ids[i+1:]}
    memo={(): (0,[()])}
    def solve(rest):
        if rest in memo:
            return memo[rest]
        best, pool = math.inf,[]
        a=rest[0]
        for j,b in enumerate(rest[1:],1):
            subtotal,tails=solve(rest[1:j]+rest[j+1:])
            val=cost[a,b]+subtotal
            if val<best:
                best,pool=val,[]
            if val==best:
                pool.extend(((a,b),)+t for t in tails)
        memo[rest]=best,pool
        return best,pool
    return solve(ids)[1]


class Forecast:
    """The played results and fixed pairing sources always take precedence over a draw."""
    def __init__(self, bundle, tables, ratings, club, historical, goals, cutoff, seed):
        self.fmt = bundle['meta']['format_key']
        self.extra = bundle['meta'].get('extra') or {}
        self.slots = bundle['meta']['draw']['slots']
        players = sorted(bundle['players'],key=lambda p:p.get('tie_order') or 9999)
        self.names = {p['player_id']:p['name'] for p in players}
        self.ids = tuple(self.names)
        self.hist = historical
        self.ratings=ratings
        strength = {p['player_id']:ratings.get(p['player_id'],1000) +
                    (club.get(p.get('team'),50)-50)*2 for p in players}
        self.cdfs = model(strength,goals)
        self.rng = random.Random(seed)
        self.ms = {m['match_no']:m for m in bundle['matches']}
        self.done = {no:m for no,m in self.ms.items() if m.get('home_score') is not None}
        self.group_ids = {g:[r['player_id'] for r in rows] for g,rows in tables.items() if g not in ('S','F3')}
        self.fair = {g:{r['player_id']:r.get('fair_play',0) for r in rows} for g,rows in tables.items()}
        self.by_group = {p:g for g,ids in self.group_ids.items() for p in ids}
        self.cut = {g:cutoff(self.fmt,g) for g in self.group_ids}
        self.g_games = {g:[m for m in self.ms.values() if m['group_name']==g and m.get('match_status')!='skipped']
                        for g in self.group_ids}
        self.sources = {**(self.extra.get('playoff_sources') or {}),**(self.extra.get('big_sources') or {})}
        self.ready = {n:(m['home_player_id'],m['away_player_id']) for n,m in self.ms.items()
                      if m['home_player_id'] and m['away_player_id']}
        self.swiss_cache = {}
        self.finished_groups = tables

    def play(self,n,h,a,*,shoot=False):
        if n in self.done:
            return self.done[n]
        if h==a or not h or not a:
            raise ValueError(f'Niepełna para M{n}')
        left,right=self.cdfs[h,a]
        x=bisect_left(left,self.rng.random())
        y=bisect_left(right,self.rng.random())
        stage=self.ms[n]['stage']
        if stage=='FINAL' and self.fmt.startswith('double'):
            x+=1
        win = h if x>y else a if y>x else None
        m = dict(home_player_id=h,away_player_id=a,home_score=x,away_score=y,
                 winner_player_id=win,match_no=n,stage=stage)
        if not win and (shoot or (stage not in ('LEAGUE','GROUP') and not stage.startswith('SWISS_'))):
            win = self.rng.choice((h,a))
            m.update(winner_player_id=win,home_penalties=int(win==h),away_penalties=int(win==a))
        return m

    def groups(self):
        tables={}
        for g,ids in self.group_ids.items():
            ms=self.g_games[g]
            games=[m for m in ms if m['match_no'] in self.done]
            remaining=[m for m in ms if m['match_no'] not in self.done]
            for i,m in enumerate(remaining):
                h,a=self.ready[m['match_no']]
                game=self.play(m['match_no'],h,a)
                if (self.cut[g] and i==len(remaining)-1 and not game['winner_player_id']
                        and decider(group_table(ids,games,{}),h,a,self.cut[g])):
                    w=self.rng.choice((h,a))
                    game.update(winner_player_id=w,home_penalties=int(w==h),away_penalties=int(w==a))
                games.append(game)
            rows=group_table(ids,games,{},self.fair[g],(self.extra.get('group_lot_order') or {}).get(g))
            tables[g]=toss_ties(rows,self.rng)
        return tables

    def swiss(self):
        games=[]
        per=len(self.ids)//2
        for rnd in range(3):
            start=rnd*per+1
            if start in self.ready:
                pairs=[self.ready[n] for n in range(start,start+per)]
            else:
                key=tuple((m['home_player_id'],m['away_player_id'],m['winner_player_id']) for m in games)
                # Cache candidate pools only for repeated partial standings.
                if key not in self.swiss_cache:
                    self.swiss_cache[key]=swiss_pairs(self.ids,games,self.hist)
                pairs=self.rng.choice(self.swiss_cache[key])
            games.extend(self.play(start+j,*pair) for j,pair in enumerate(pairs))
        rows=points_table(self.ids,games,swiss=True,lot=self.extra.get('swiss_lot_order'))
        top=[r['player_id'] for r in toss_ties(rows,self.rng)[:4]]
        return [(top[0],top[3]),(top[1],top[2])]

    def nine(self,tables):
        groups=('A','B','C')
        lot=self.extra.get('cross_group_lot_order') or {}
        def ordered(pos):
            rows=[tables[g][pos] for g in groups]
            self.rng.shuffle(rows)
            rows.sort(key=lambda r:(cross_key(r),-lot.get(r['player_id'],10**9)),reverse=True)
            return [r['player_id'] for r in rows]
        first=[tables[g][0]['player_id'] for g in groups]
        second=ordered(1)
        if self.fmt=='groups9_final4':
            choices=[pairs for pairs in matchings(tuple(first+[second[0]]))
                     if all(self.by_group[a]!=self.by_group[b] for a,b in pairs)]
            # Prefer similarly ranked players among the legal pairings.
            ranked=sorted(first+[second[0]],key=lambda p:self.ratings.get(p,1000),reverse=True)
            def cost(pairs):
                return sum(abs(ranked.index(a)-ranked.index(b)) for a,b in pairs)
            if len({self.ratings.get(p,1000) for p in ranked})>1:
                choices=[pair for pair in choices if cost(pair)==min(map(cost,choices))]
            return self.rng.choice(choices)
        if self.fmt=='groups9_top8':
            first+=[second[0]]
            second=second[1:]+ordered(2)[:2]
        return self.rng.choice([list(zip(first,perm)) for perm in permutations(second)
                                if all(self.by_group[h]!=self.by_group[a] for h,a in zip(first,perm))])

    def regular(self):
        fmt=self.fmt
        end=len(self.ms)
        if fmt=='groups9_barrage_final3':
            pairs=None if 10 in self.ready else self.nine(self.groups())
            trio=[self.play(i,*(self.ready[i] if pairs is None else pairs[i-10]))['winner_player_id']
                  for i in (10,11,12)]
            first=self.play(13,*self.ready.get(13,(trio[1],trio[2])))
            win=first['winner_player_id']
            lose=first['away_player_id'] if win==first['home_player_id'] else first['home_player_id']
            other=next(p for p in trio if p not in (win,lose))
            games=[first,self.play(14,lose,other),self.play(15,win,other)]
            rows=points_table(trio,games,swiss=False,lot=self.extra.get('final3_lot_order'))
            return trio,toss_ties(rows,self.rng)[0]['player_id']
        if end in self.ready:
            final=self.ready[end]
        elif fmt.startswith('league'):
            final=[r['player_id'] for r in self.groups()['L'][:2]]
        else:
            start=end-2
            if fmt in ('knockout8','groups9_top8'):
                start-=4
            if fmt in ('groups8_barrage','groups6_full','groups7'):
                start-=2
            if start in self.ready:
                pairs=[self.ready[n] for n in range(start,end-2 if start<end-2 else end)]
                direct=[self.ms[i]['home_player_id'] for i in (end-2,end-1)]
                if len(pairs)==2 and start<end-2 and not all(direct):
                    direct=[self.by_source(self.ms[i]['home_source']) for i in (end-2,end-1)]
            elif fmt.startswith('swiss'):
                pairs=self.swiss()
            elif fmt.startswith('groups9_'):
                pairs=self.nine(self.groups())
            else:
                tabs=self.groups()
                A,B=([r['player_id'] for r in tabs[g]] for g in ('A','B'))
                if start<end-2:
                    pairs=[(A[1],B[2]),(B[1],A[2])]
                    direct=[B[0],A[0]]
                else:
                    pairs=[(A[0],B[1]),(B[0],A[1])]
            if start<end-2:
                ws=[self.play(start+i,*pair)['winner_player_id'] for i,pair in enumerate(pairs)]
                pairs=list(zip(direct,ws)) if len(ws)==2 else [ws[:2],ws[2:]]
            final=[self.play(end-2+i,*self.ready.get(end-2+i,pair))['winner_player_id'] for i,pair in enumerate(pairs)]
        return final,self.play(end,*final)['winner_player_id']

    def by_source(self,source):
        name=self.sources.get(source,source)
        if name.startswith('P:'):
            return name[2:]
        _,g,pos=name.split(':')
        return self.finished_groups[g][int(pos)-1]['player_id']

    def double(self):
        wins,losses={},{}
        routes=self.sources.copy()
        fmt,e,rng=self.fmt,self.extra,self.rng
        last={}
        seen_byes=[]
        def resolve(key):
            key=routes.get(key,key)
            kind,s=key.split(':',1)
            if kind=='P':
                return s
            if kind not in ('W','L'):
                raise ValueError(f'Nieznana ścieżka {key}')
            return (wins if kind=='W' else losses)[int(s)]

        def draw(no, pairs, prefix):
            for i,(h,a) in enumerate(pairs,no):
                routes[f'{prefix}:L{i}H']=h
                routes[f'{prefix}:L{i}A']=a

        def pick_bye(players):
            recent=max(last[p] for p in players)
            weight=[(1,0.25,0.1,0.05)[min(3,seen_byes.count(p))]/(1+0.82*(recent-last[p])) for p in players]
            return rng.choices(players,weights=weight,k=1)[0]

        if fmt=='double5':
            chosen=e.get('d5_opponent_match') or rng.choice((1,2))
            routes.update({'D5:E_OPP':f'W:{chosen}','D5:OTHER':f'W:{3-int(chosen)}'})
        if fmt=='double6' and 'D6:M6H' not in routes:
            first,second=rng.sample(('L:3','L:4'),2)
            routes.update({'D6:M6H':'W:5','D6:M6A':first,'D6:M8H':'W:6','D6:M8A':second})
        if fmt in ('double7','double8'):
            k=len(self.ids)
            sources=['W:1','W:2','W:3','W:4' if k==8 else 'P:'+self.slots['G']]
            rng.shuffle(sources)
            wb=e.get(f'd{k}_wb_draw') or {}
            for i,s in enumerate(sources):
                key=f'M{k-3+i//2}{"HA"[i%2]}'
                routes[f'D{k}W:{key}']=wb.get(key,s)
            if k==8:
                cross=e.get('d8_lb_cross') or {}
                l1,l2=rng.sample((5,6),2)
                routes['D8:PAIR7']='L:'+str(cross.get('PAIR7',l1))
                routes['D8:PAIR8']='L:'+str(cross.get('PAIR8',l2))
        if fmt=='double10' and 'D10:L10H' not in routes:
            draw(10,rng.choice(matchings(tuple(f'L:{i}' for i in range(1,7)))),'D10')

        for n,m in self.ms.items():
            if fmt=='double7' and n==6:
                bye=e.get('d7_lb_bye_match')
                priority=e.get('cross_tournament_priority') or {}
                if not bye and priority.get('priority_by_player_id'):
                    p=weighted_bye_choice([losses[i] for i in (1,2,3)],priority['priority_by_player_id'],
                                          rng,priority.get('new_player_ids') or [])
                    bye=next((i for i in (1,2,3) if losses[i]==p),None)
                bye=int(bye or rng.choice((1,2,3)))
                x,y=[i for i in (1,2,3) if i!=bye]
                cross=e.get('d7_pairing') or {}
                i,j=rng.sample((4,5),2)
                routes.update({'D7:LB1A':f'L:{x}','D7:LB1B':f'L:{y}','D7:LB_BYE':f'L:{bye}',
                               'D7:PAIR_BYE':'L:'+str(cross.get('bye_vs_sf',i)),
                               'D7:PAIR_W6':'L:'+str(cross.get('w6_vs_sf',j))})
            if fmt=='double9' and n in (9,11,13,14):
                if n==9:
                    pool=[losses[i] for i in range(1,6)]
                elif n==11:
                    pool=[wins[9],wins[10],seen_byes[-1],losses[6],losses[7]]
                elif n==13:
                    pool=[wins[11],wins[12],seen_byes[-1]]
                else:
                    pool=[wins[13],seen_byes[-1],losses[8]]
                bye=e.get(f'd9_bye{len(seen_byes)+1}') or pick_bye(pool)
                seen_byes.append(bye)
                if f'D9:L{n}H' not in routes:
                    choices=matchings(tuple(p for p in pool if p!=bye))
                    def rem(pairing):
                        return sum(last[x]==last[y] for x,y in pairing)
                    best=min(map(rem,choices))
                    pairs=rng.choice([z for z in choices if rem(z)==best])
                    draw(n,[('P:'+x,'P:'+y) for x,y in pairs],'D9')
                    if n==14:
                        draw(15,[('W:14','P:'+bye)],'D9')
            if fmt=='double10' and n==13 and 'D10:L14H' not in routes:
                pool=[wins[i] for i in (10,11,12)]
                bye=e.get('d10_lb_bye_player') or pick_bye(pool)
                draw(13,[tuple('P:'+p for p in pool if p!=bye)],'D10')
                draw(14,rng.choice(matchings(('P:'+bye,'W:13','L:7','L:8'))),'D10')
            h,a=self.ready[n] if n in self.ready else (resolve(m['home_source']),resolve(m['away_source']))
            winner=self.play(n,h,a)['winner_player_id']
            wins[n],losses[n]=winner,a if winner==h else h
            last[h]=last[a]=n
        return (h,a),winner

    def simulate(self, trials=TRIALS):
        run=self.double if self.fmt.startswith('double') else self.regular
        titles,finals=Counter(),Counter()
        for _ in range(trials):
            final,winner=run()
            if winner not in final or len(set(final))!=len(final):
                raise ValueError('Nieprawidłowa obsada finału')
            titles[winner]+=1
            finals.update(final)
        rows=[dict(player_id=p,name=self.names[p],champ=100*titles[p]/trials,final=100*finals[p]/trials)
              for p in self.ids]
        rows.sort(key=lambda r:(-r['champ'],-r['final'],r['name'].casefold()))
        return dict(rows=rows,trials=trials,final_label='Final Three' if self.fmt=='groups9_barrage_final3' else 'Finał')


# One worker per process. Polling/saving never waits for a new simulation.
_jobs=OrderedDict()
_lock=RLock()
_executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='night-forecast')


def _calculate(bundle,tables,history,clubs,cutoff,result,pitch,seed):
    from player_ratings import replay_elo
    elo={r['player_id']:r['elo'] for r in replay_elo(history,result)[0]}
    prior=defaultdict(lambda:[0,0])
    played=[m for m in history if m['tournament_id']!=bundle['tournament']['id']]
    for m in played:
        for p in (m['home_player_id'],m['away_player_id']):
            prior[p][0]+=int(p==m.get('winner_player_id'))
            prior[p][1]+=1
    recent=played[-200:]
    goals=max(3,min(8,(sum(sum(pitch(m)) for m in recent)+100)/(20+len(recent))))
    return Forecast(bundle,tables,elo,clubs,prior,goals,cutoff,seed).simulate()


def forecast(db,bundle,tables,wait=False):
    from copy import deepcopy
    t=bundle['tournament']
    tid=t['id']
    if t['status']!='active' or bundle['meta']['format_key']=='duel1v1' or not bundle['matches']:
        return None
    with db.connect() as conn:
        rev=db._fetchone(conn,'SELECT epoch,revision FROM flex_stats_revision WHERE id=1') or {}
    # Use the same seed across processes and repeated polls, independent of DB clocks.
    markers=tuple(sorted((m['match_no'],m.get('home_score'),m.get('away_score'),m.get('home_penalties'),
                          m.get('away_penalties'),m.get('match_status')) for m in bundle['matches']
                          if m.get('home_score') is not None or m.get('match_status')=='skipped'))
    pairings=[(m.get('home_player_id'),m.get('away_player_id')) for m in bundle['matches']]
    extra=bundle['meta']['extra']
    salt=json.dumps([tid,markers,pairings,extra.get('big_sources'),extra.get('playoff_sources')],
                    sort_keys=True,default=str)
    seed=sha256(salt.encode()).hexdigest()
    key=(rev.get('epoch'),tid,markers,seed,rev.get('revision'))
    with _lock:
        job=_jobs.get(key)
    if not job:
        with db.connect() as conn:
            history=db._official_matches_conn(conn)
            clubs=db._live_team_ratings_conn(conn,t.get('game_version') or 'FC26')
            if rev!=db._fetchone(conn,'SELECT epoch,revision FROM flex_stats_revision WHERE id=1'):
                return {'pending':True}
        with _lock:
            job=_jobs.get(key)
            if not job:
                # A score change supersedes any queued work for that tournament.
                for k,old in list(_jobs.items()):
                    if k[:2]==key[:2] and old.cancel():
                        del _jobs[k]
                job=_executor.submit(_calculate,deepcopy(bundle),deepcopy(tables),history,clubs,
                                     db._group_advancement_cutoff,db._result_for_player,db._stats_score_pair,seed)
                _jobs[key]=job
                while len(_jobs)>36:
                    _jobs.popitem(last=False)
    if not wait and not job.done():
        return {'pending':True}
    try:
        data=deepcopy(job.result())
    except Exception:
        logging.exception("FIFA Night forecast unavailable")
        return {'unavailable':True}
    # Compare only with an observed forecast from exactly one result earlier.
    # No made-up 0% deltas after restarts, resets or a different tournament.
    with _lock:
        previous=next((f for k,f in reversed(_jobs.items()) if k[:2]==key[:2] and
                       len(k[2])+1==len(markers) and set(k[2])<set(markers) and f.done()
                       and not f.cancelled() and f.exception() is None),None)
    if previous:
        before={r['player_id']:r['champ'] for r in previous.result()['rows']}
        for row in data['rows']:
            if row['player_id'] in before:
                row['delta']=round(row['champ']-before[row['player_id']],2)
    return data
