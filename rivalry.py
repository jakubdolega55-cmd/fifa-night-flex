"""R41: derived championship belt, ELO preview and season competitions."""
from collections import defaultdict
from player_ratings import replay_elo, START_ELO


def duel_outcome(first, second):
    if not first or not second or first.get('home_score') is None or second.get('home_score') is None:
        return None
    h=first['home_score']+second['home_score']; a=first['away_score']+second['away_score']
    if h==a:
        h,a=second.get('home_penalties'),second.get('away_penalties')
        if h is None or a is None or h==a:return None
    return second['home_player_id'] if h>a else second['away_player_id']


def belt_replay(matches, seed, result_for_player):
    holder=seed.get('champion_player_id') if seed else None
    names={holder:seed.get('name')} if holder and seed else {}; stats=defaultdict(lambda:{'captures':0,'defenses':0,'best_streak':0,'matches':0})
    history=[]; streak=0; legs={}
    if holder:stats[holder]['captures']=1
    for m in matches:
        h,a=m.get('home_player_id'),m.get('away_player_id'); tid=m['tournament_id']
        names.update({pid:name for pid,name in ((h,m.get('home_name')),(a,m.get('away_name'))) if pid and name})
        if not holder or not h or not a or h==a or m.get('match_status')=='forfeit' or m.get('home_score') is None or m.get('away_score') is None:continue
        stage=m.get('stage'); stamp=m.get('played_at') or m.get('completed_at') or m.get('created_at') or ''
        if stage=='DUEL_LEG1':legs[tid]=m;continue
        if seed and (stamp, str(tid)) <= (seed.get('completed_at') or seed.get('created_at') or '',str(seed['id'])):continue
        if seed and tid==seed['id']:continue
        if holder not in (h,a):continue
        other=a if holder==h else h
        if not other:continue
        if stage=='DUEL_LEG2':
            first=legs.get(tid); winner=duel_outcome(first,m)
            if not winner:continue
            hs=first['home_score']+m['home_score'];ass=first['away_score']+m['away_score']
            result='W' if winner==holder else 'L'
        else:
            hs,ass=m['home_score'],m['away_score'];result=result_for_player(m,holder)
        old=holder;stats[old]['matches']+=1;stats[other]['matches']+=1
        if result=='W':
            streak+=1;stats[old]['defenses']+=1;stats[old]['best_streak']=max(stats[old]['best_streak'],streak)
        elif result=='L':holder=other;streak=0;stats[holder]['captures']+=1
        history.append(dict(tournament_id=tid,match_no=m['match_no'],date=stamp,home_name=m.get('home_name'),away_name=m.get('away_name'),home_id=h,away_id=a,home_score=hs,away_score=ass,home_penalties=m.get('home_penalties'),away_penalties=m.get('away_penalties'),holder_before=old,holder_after=holder,holder_before_name=names.get(old),holder_after_name=names.get(holder),home_team=m.get('home_team'),away_team=m.get('away_team'),format_key=m.get('format_key'),stage=stage,result={'W':'defense','L':'transfer','D':'draw'}[result],duel=stage=='DUEL_LEG2'))
    return dict(holder_id=holder,holder_name=names.get(holder),streak=streak,seed=seed,players={pid:{**v,'name':names.get(pid) or '?'} for pid,v in stats.items()},history=history[::-1])


def match_preview(ranking, belt, m):
    by={r['player_id']:r['elo'] for r in ranking};h,a=m.get('home_player_id'),m.get('away_player_id')
    if not h or not a or h==a or m.get('home_score') is not None or m.get('match_status') in ('played','forfeit','skipped'):return None
    hr,ar=by.get(h,START_ELO),by.get(a,START_ELO);p=1/(1+10**((ar-hr)/400))
    return dict(home_elo=round(hr),away_elo=round(ar),home_expected=round(100*p,1),away_expected=round(100*(1-p),1),home_gain=round(32*(1-p),1),away_gain=round(32*p,1),belt_holder=belt.get('holder_id') if belt.get('holder_id') in (h,a) else None)


def competition_rows(matches, belt, result_for_player, tids):
    ranking, changes,_=replay_elo(matches,result_for_player)
    names={r['player_id']:r['name'] for r in ranking}; up=defaultdict(int); recent=defaultdict(list); defenses=defaultdict(int)
    for m in matches:
        if str(m['tournament_id']) not in tids:continue
        h,a=m['home_player_id'],m['away_player_id']; key=(str(m['tournament_id']),int(m['match_no']))
        x,y=changes.get((*key,h)),changes.get((*key,a))
        if not x or not y:continue
        pre_h=x['elo']-x['delta'];pre_a=y['elo']-y['delta']
        for pid,other,pre,opp,change in ((h,a,pre_h,pre_a,x),(a,h,pre_a,pre_h,y)):
            recent[pid].append(change['delta'])
            if opp-pre>=50 and result_for_player(m,pid)=='W':up[pid]+=1
    for m in belt['history']:
        if str(m['tournament_id']) in tids and m['result']=='defense':defenses[m['holder_before']]+=1
    def rows(values,kind):
        def reason(v):
            if kind=='upset':return f'{v} wygranych z faworytami'
            if kind=='form':return f'{v:+.1f} ELO / 10 meczów'
            return f'{v} zwycięskich obron'
        return [dict(id=str(p),name=names.get(p,'?'),score=round(v,2),reason=reason(v)) for p,v in sorted(values.items(),key=lambda x:(x[1],names.get(x[0],'')),reverse=True)[:5]]
    return [('upset_king','⚡ Pogromca faworytów','Wygrane z rywalem o co najmniej 50 ELO wyższym przed meczem.',rows(up,'upset')),('elo_form','🔥 Gracz w gazie','Zmiana ELO w ostatnich 10 meczach sezonu.',rows({p:sum(v[-10:]) for p,v in recent.items() if len(v)>=10},'form')),('belt_king','👑 Król tronu','Zwycięskie obrony pasa w sezonie.',rows(defenses,'belt'))]


def comparison_rows(db, a, b):
    """All comparable profile metrics, using null for absent samples."""
    ids=[a['player_id'],b['player_id']];profiles=[a,b];out=[]
    def add(group,label,values):
        out.append({'group':group,'label':label,'a':values[0],'b':values[1],
                    'better':comparison_advantage(group,label,*values)})
    for key,label in [('matches','Mecze'),('tournaments','Turnieje'),('titles','Tytuły'),('finals','Finały'),('w','Zwycięstwa'),('d','Remisy'),('l','Porażki'),('win_pct','Zwycięstwa %'),('gf','Gole'),('ga','Stracone gole'),('gd','Bilans bramek'),('pen_wins','Wygrane serie karnych'),('duels','Pojedynki 1 vs 1'),('duel_wins','Wygrane pojedynki')]:add('Wyniki',label,[p.get(key) for p in profiles])
    for key,label in [('gf','Gole / mecz'),('ga','Stracone gole / mecz')]:add('Wyniki',label,[round(p[key]/p['matches'],2) if p.get('matches') else None for p in profiles])
    add('Wyniki','Ostatnia forma',[' '.join(p.get('form') or []) or None for p in profiles])
    for key,label in [('elo','Aktualne ELO'),('rank','Pozycja ELO'),('peak','Rekord ELO'),('last_delta','Ostatnia zmiana')]:add('ELO',label,[round(p['elo'][key],1 if key=='last_delta' else 0) if p.get('elo') and p['elo'].get(key) is not None else None for p in profiles])
    for key,label in [('xg_per_match','xG / mecz'),('xga_per_match','xGA / mecz'),('xgd_per_match','xGD / mecz'),('possession_pct','Posiadanie %'),('shots_per_match','Strzały / mecz'),('shots_against_per_match','Strzały rywala / mecz'),('fouls_per_match','Faule / mecz')]:add('Summary',label,[(p.get('advanced_stats') or {}).get(key) for p in profiles])
    add('DNA','Styl gry',[(p.get('player_dna') or {}).get('style') for p in profiles])
    axes=[{x['key']:x.get('value') for x in (p.get('player_dna') or {}).get('axes',[])} for p in profiles]
    from player_ratings import DNA_LABELS
    for k,label in DNA_LABELS.items():add('DNA',label,[x.get(k) for x in axes])
    ev=[db.player_detailed_event_stats(pid) for pid in ids]
    for key,label in [('coverage_matches','Mecze z Events'),('yellow_cards','Żółte kartki'),('red_cards','Czerwone kartki'),('cards_total','Kartki łącznie'),('detailed_goals','Gole z Events'),('penalties_awarded','Karne w meczu'),('penalties_scored','Karne wykorzystane'),('penalties_missed','Karne niewykorzystane'),('own_goals','Samobóje'),('goals_90_plus','Gole 90+'),('extra_time_goals','Gole w dogrywce')]:add('Events',label,[v.get(key) if v.get('coverage_matches') or key=='coverage_matches' else None for v in ev])
    add('Events','Skuteczność karnych %',[round(100*v['penalties_scored']/v['penalties_awarded'],1) if v.get('penalties_awarded') else None for v in ev])
    def fastest(v):
        g=v.get('fastest_goal') or {}
        return f"{g['minute_label']}′ · {g['footballer_name']}" if g.get('minute_label') and g.get('footballer_name') else None
    add('Events','Najszybszy gol',[fastest(v) for v in ev])
    center=db.achievement_center(); badges={p['player_id']:p for p in center.get('players',[])}
    add('Trofea','Odznaki',[badges.get(pid,{}).get('count',0) for pid in ids]);add('Trofea','Awards',[len(db.player_award_wins(pid)) for pid in ids])
    for key,label in [('captures','Zdobycia pasa'),('defenses','Obrony pasa'),('best_streak','Rekord serii obron'),('matches','Walki o pas')]:add('Trofea',label,[(p.get('belt') or {}).get(key,0) for p in profiles])
    add('Trofea','Aktualny mistrz',['TAK' if (p.get('belt') or {}).get('current') else 'NIE' for p in profiles])
    fin={r['player_id']:r for r in db.financial_ranking()}
    for key,label in [('paid_cents','Wpłaty (zł)'),('won_cents','Wygrane (zł)'),('balance_cents','Bilans (zł)')]:add('Finanse',label,[fin.get(pid,{}).get(key,0)/100 for pid in ids])
    add('Drużyny','Liczba różnych drużyn',[len(p.get('teams') or []) for p in profiles]);add('Drużyny','Najczęściej używana',[(p.get('teams') or [{}])[0].get('team') for p in profiles])
    add('Drużyny','Mecze najczęstszą drużyną',[(p.get('teams') or [{}])[0].get('matches') for p in profiles])
    add('Drużyny','Zwycięstwa najczęstszą drużyną %',[(p.get('teams') or [{}])[0].get('win_pct') for p in profiles])
    for key,label in [('most_frequent','Najczęstszy rywal'),('favorite','Ulubiony rywal'),('nemesis','Nemesis')]:
        add('Rywale',label,[(p.get(key) or {}).get('name') for p in profiles])
    for key,label in [('most_frequent','Mecze z najczęstszym rywalem'),('favorite','Wygrane z ulubionym rywalem'),('nemesis','Porażki z nemesis')]:
        field={'most_frequent':'meetings','favorite':'w','nemesis':'l'}[key]
        add('Rywale',label,[(p.get(key) or {}).get(field) for p in profiles])
    return out

# Only metrics with an unambiguous performance direction. Activity, styles,
# possession, sample counts, raw money paid and categorical names stay neutral.
_COMPARISON_HIGH={
    'Wyniki': {'Tytuły','Finały','Zwycięstwa','Zwycięstwa %','Gole','Bilans bramek','Wygrane serie karnych','Wygrane pojedynki','Gole / mecz'},
    'ELO': {'Aktualne ELO','Rekord ELO','Ostatnia zmiana'},
    'Summary': {'xG / mecz','xGD / mecz','Strzały / mecz'},
    'Events': {'Skuteczność karnych %','Karne wykorzystane','Gole 90+','Gole w dogrywce'},
    'Trofea': {'Odznaki','Awards','Zdobycia pasa','Obrony pasa','Rekord serii obron'},
    'Finanse': {'Wygrane (zł)','Bilans (zł)'},
    'Drużyny': {'Zwycięstwa najczęstszą drużyną %'},
}
_COMPARISON_LOW={
    'Wyniki': {'Porażki','Stracone gole','Stracone gole / mecz'},
    'ELO': {'Pozycja ELO'},
    'Summary': {'xGA / mecz','Strzały rywala / mecz','Faule / mecz'},
    'Events': {'Żółte kartki','Czerwone kartki','Kartki łącznie','Karne niewykorzystane','Samobóje'},
}
def comparison_advantage(group,label,a,b):
    if group=='Trofea' and label=='Aktualny mistrz' and {a,b}=={'TAK','NIE'}:
        return 'a' if a=='TAK' else 'b'
    if not all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in (a,b)) or a==b:
        return None
    if label in _COMPARISON_HIGH.get(group,set()):return 'a' if a>b else 'b'
    if label in _COMPARISON_LOW.get(group,set()):return 'a' if a<b else 'b'
    return None
