"""Public pre-match notes and exact, read-only qualification previews."""
from itertools import groupby

from logic import group_table


def facts(home, away, history, result, pitch):
    """History is the canonical ordered, official stream (no tests or forfeits)."""
    pair = [m for m in history if {m['home_player_id'], m['away_player_id']} == {home, away}]
    names = {m[side + '_player_id']: m.get(side + '_name') or '?'
             for m in history for side in ('home', 'away')}
    lines = []
    if not pair:
        if home in names and away in names:
            lines.append("Pierwsze oficjalne spotkanie tej pary.")
    else:
        finals = [m for m in pair if m['stage'] == 'FINAL']
        if pair[-1]['stage'] == 'FINAL':
            m = pair[-1]
            lines.append(f"Rewanż za finał. Ostatnio {m['home_name']} {m['home_score']}:{m['away_score']} {m['away_name']}" +
                         (" po karnych." if m.get('home_penalties') is not None else "."))
        elif len(finals) >= 2:
            n = sum(result(m, home) == 'W' for m in finals)
            lines.append(f"Finały tej pary • {names[home]} {n}:{len(finals)-n} {names[away]}.")
        pens = [m for m in pair if m.get('home_penalties') is not None and m['stage'] != 'DUEL_LEG2']
        if len(pens) >= 2:
            n = sum(result(m, home) == 'W' for m in pens)
            lines.append(f"Serie karnych • {names[home]} {n}:{len(pens)-n} {names[away]}.")
        for p, q in ((home, away), (away, home)):
            run = []
            for m in reversed(pair):
                if result(m, p) == 'L':
                    break
                run.append(result(m, p))
            if len(run) >= 3 and 'W' in run:
                lines.append(f"{names[p]} bez porażki w ostatnich {len(run)} meczach z {names[q]} "
                             f"({run.count('W')} zwycięstw, {run.count('D')} remisów).")
        if len(pair) >= 3 and all(sum(pitch(m)) >= 6 for m in pair[-3:]):
            lines.append("W każdym z 3 ostatnich spotkań tej pary padło co najmniej 6 goli.")
        if len(pair) >= 3 and all(result(m, home) == 'D' for m in pair[-3:]):
            lines.append("Trzy ostatnie spotkania tej pary zakończyły się remisami.")
        if (len(pair) + 1) % 5 == 0:
            lines.append(f"To będzie {len(pair)+1}. oficjalny mecz tej pary.")
        if not lines and len(pair) >= 2:
            lines.append(f"W {len(pair)} spotkaniach tej pary padło łącznie {sum(sum(pitch(m)) for m in pair)} bramek.")
    for p in (home, away):
        own = [m for m in history if p in (m['home_player_id'], m['away_player_id'])]
        if not own:
            continue
        goals = sum(pitch(m)[int(p == m['away_player_id'])] for m in own)
        gap = 50 - goals % 50
        if gap <= 3:
            lines.append(f"{names[p]} • do {goals+gap}. gola w historii brakuje {gap}.")
        streak = 0
        for m in reversed(own):
            if result(m, p) != 'W':
                break
            streak += 1
        if streak >= 3:
            lines.append(f"{names[p]} • seria zwycięstw we wszystkich rozgrywkach wynosi {streak}.")
    return lines[:3]


def decider(table, h, a, cutoff):
    """Same condition as the official last-group-match shoot-out."""
    if not cutoff:
        return False
    key = lambda r: (r['pts'], r['gd'], r['gf'])
    vals = {r['player_id']: key(r) for r in table}
    return (h in vals and {p for p,v in vals.items() if v == vals[h]} == {h,a}
            and sum(v > vals[h] for v in vals.values()) == cutoff - 1)


def cross_key(row):
    return row['pts'], row['gd'], row['gf'], -row.get('fair_play', 0)


def possible_ids(row):
    return row.get('lot_needed_ids') or [row['player_id']]


def describe(fmt, group, rows, others, cross_lot, names):
    """Report only placements that decide progress. Never expose a technical seed as a winner."""
    def label(r):
        return " / ".join(names[p] for p in possible_ids(r))

    def seats(title, block):
        ids = {r['player_id'] for r in block}
        sure = [names[r['player_id']] for r in block if set(possible_ids(r)) <= ids]
        uncertain = sorted({label(r) for r in block if set(possible_ids(r)) - ids})
        if uncertain:
            sure += ["losowanie (" + s + ")" for s in uncertain]
        return title + " • " + ", ".join(sure)

    if group == 'F3':
        return seats("Mistrz", rows[:1])
    if group == 'S':
        return seats("Półfinał", rows[:4])
    if group == 'L':
        return seats("Finał", rows[:2])
    if fmt in ('groups6_full', 'groups7', 'groups8_barrage'):
        return seats('Półfinał', rows[:1]) + '   ·   ' + seats(
            'Baraż' if fmt == 'groups8_barrage' else 'Ćwierćfinał', rows[1:3])
    if fmt == 'groups9_barrage_final3':
        return seats("Baraż", rows[:2])
    if fmt in ('groups9_final4', 'groups9_top8'):
        top8 = fmt == 'groups9_top8'
        pos = 2 if top8 else 1
        main = seats('Ćwierćfinał' if top8 else 'Półfinał', rows[:pos])
        candidate = rows[pos]
        who = label(candidate)
        if others is None:
            return main + f"   ·   {who} • decyduje porównanie {pos+1}. miejsc"
        rivals = [table[pos] for table in others]
        better = sum(cross_key(r) > cross_key(candidate) for r in rivals)
        equal = [r for r in rivals if cross_key(r) == cross_key(candidate)]
        if better >= pos:
            note = "bez awansu"
        elif better + len(equal) < pos:
            note = "awans"
        elif all(r['player_id'] in cross_lot for r in [candidate]+equal):
            note = ("awans" if better + sum(cross_lot[r['player_id']] < cross_lot[candidate['player_id']]
                                            for r in equal) < pos else "bez awansu")
        else:
            note = "losowanie między grupami"
        if len(possible_ids(candidate)) > 1:
            who = "po losowaniu w grupie • " + who
        return main + f"   ·   {pos+1}. miejsce ({who}) • {note}"
    return seats("Półfinał", rows[:2])


def scenarios(db, bundle, cur, standings):
    """Partition all non-negative scores by goal margin and the lesser goal count.

    After the last fixture, points change only at zero margin. GD comparisons
    can flip only at the crossings below. For a fixed margin only GF crossings
    against a third player's tally can matter. H2H within a tied block then
    either stays fixed, or has both participants and no third tied player.
    """
    if not cur:
        return None
    fmt = bundle['meta']['format_key']
    g = cur.get('group_name')
    stage = cur['stage']
    if stage not in ('GROUP','LEAGUE','FINAL3') and not stage.startswith('SWISS_'):
        return None
    matches = bundle['matches']
    phase = [m for m in matches if m.get('group_name') == g and m.get('match_status') != 'skipped']
    if sum(m.get('home_score') is None for m in phase) != 1:
        return None
    prev = [m for m in phase if m.get('home_score') is not None]
    extra = bundle['meta'].get('extra') or {}
    h, a = cur['home_player_id'], cur['away_player_id']
    names = {p['player_id']:p['name'] for p in bundle['players']}
    table = standings[g]
    ids = [r['player_id'] for r in table]
    fair = {r['player_id']:r.get('fair_play',0) for r in table}
    lots = (extra.get('group_lot_order') or {}).get(g,{})
    cutoff = db._group_advancement_cutoff(fmt,g)
    shoot = stage == 'GROUP' and decider(table,h,a,cutoff)
    cross = fmt in ('groups9_top8','groups9_final4')
    other = [standings[x] for x in ('A','B','C') if x != g] if cross else []
    if cross and any(m['stage']=='GROUP' and m['match_no']!=cur['match_no'] and m['home_score'] is None
                     and m.get('match_status')!='skipped' for m in matches):
        other = None
    def resolve(x, y, pen=None):
        m = dict(cur,home_score=x,away_score=y,winner_player_id=h if x>y else a if y>x else pen)
        if pen:
            m.update(home_penalties=int(pen==h),away_penalties=int(pen==a))
        if g in ('S','F3'):
            ranked = points_table(ids, prev+[m], swiss=g=='S', lot=extra.get('swiss_lot_order' if g=='S' else 'final3_lot_order'))
        else:
            ranked = group_table(ids,prev+[m],{},fair,lots)
        return describe(fmt,g,ranked,other,extra.get('cross_group_lot_order') or {},names)
    def explain(x,y):
        if x == y and (shoot or g=='F3'):
            left, right = resolve(x,y,h), resolve(x,y,a)
            if left == right:
                return "Po karnych • " + left
            return f"Karne dla {names[h]} → {left}   |   Karne dla {names[a]} → {right}"
        return resolve(x,y)

    by = {r['player_id']:r for r in table}
    rh,ra = by[h],by[a]
    rivals = [r for r in table if r['player_id'] not in (h,a)] + [r for t in (other or []) for r in t]
    cuts = {0, (ra['gd']-rh['gd'])//2}
    for r in rivals:
        cuts.update([r['gd']-rh['gd'], ra['gd']-r['gd']])
    def spans(values):
        starts = sorted({0} | {k for v in values for k in (v,v+1) if k>=0})
        return [(s,starts[i+1]-1 if i+1<len(starts) else None) for i,s in enumerate(starts)]
    def merge(items):
        for val, group in groupby(items,key=lambda x:x[2]):
            block=list(group)
            yield block[0][0],block[-1][1],val

    bands=[]
    for sign in (0,1,-1):
        intervals = [(0,0)] if not sign else [(v,w) for v,w in spans({sign*c for c in cuts}) if v>0]
        results=[]
        for margin, end in intervals:
            x,y = max(0,sign*margin),max(0,-sign*margin)
            bases = {r['gf']-p['gf']-offset for r in rivals for p,offset in ((rh,x),(ra,y))
                     if r['gd']==p['gd']+(x-y if p is rh else y-x)}
            variants = list(merge((lo,hi,explain(x+lo,y+lo)) for lo,hi in spans(bases)))
            results.append((margin,end,variants))
        for lo,hi,variants in merge(results):
            if not sign:
                title = "Remis"
            else:
                size = str(lo) if lo==hi else f"{lo}+" if hi is None else f"{lo}–{hi}"
                title = names[h if sign>0 else a] + (" wygrywa" if lo==1 and hi is None else f" • przewaga {size}")
            for low,high,meaning in variants:
                title2 = title
                if len(variants)>1:
                    def score(v):
                        return f"{v+max(0,sign*lo)}:{v+max(0,-sign*lo)}"
                    title2 = score(low) + (" i wyżej przy tej różnicy" if high is None else
                                           " – " + score(high) if high!=low else "")
                bands.append(dict(label=title2, outcome=meaning, sign=sign, margin=lo, end=hi, low=low, high=high))
    note = "Wynik w kolejności graczy na ekranie. Przewaga oznacza różnicę goli."
    if stage == 'GROUP':
        note += " Uwzględniono dotychczasowe kartki. Nowe mogą zmienić fair play."
    if shoot:
        note += " Remis po 90 minutach wymaga dogrywki, potem ewentualnie karnych."
    return dict(title={'F3':'Kto zdobędzie tytuł?', 'L':'Kto zagra w finale?', 'S':'Swiss • TOP 4'}.get(g,f"Awans z grupy {g}"),
                bands=bands,note=note)


def points_table(ids, games, *, swiss, lot=None):
    """Swiss and Final Three use match winners, including Final Three penalties."""
    lot = lot or {}
    points = dict.fromkeys(ids, 0)
    gd, gf = points.copy(), points.copy()
    opponents = {p:[] for p in ids}
    results = {}
    for m in games:
        h,a = m['home_player_id'],m['away_player_id']
        x,y = m['home_score'],m['away_score']
        win = m.get('winner_player_id')
        points[h] += 3 if h==win else int(not win)
        points[a] += 3 if a==win else int(not win)
        gd[h] += x-y
        gd[a] += y-x
        gf[h] += x
        gf[a] += y
        opponents[h].append(a)
        opponents[a].append(h)
        results[frozenset((h,a))] = win
    def key(p):
        return points[p],sum(points[q] for q in opponents[p]) if swiss else 0,gd[p],gf[p]
    rows = []
    for _,ps in groupby(sorted(ids,key=key,reverse=True),key):
        block = list(ps)
        win = results.get(frozenset(block)) if len(block)==2 else None
        pending = not win and len(block)>1 and not all(p in lot for p in block)
        block.sort(key=lambda p: (p!=win,lot.get(p,10**9)))
        for p in block:
            row = dict(player_id=p,pts=points[p],buchholz=key(p)[1],gd=gd[p],gf=gf[p])
            if pending:
                row['lot_needed_ids'] = sorted(block)
            rows.append(row)
    return rows


def live_analysis(db, bundle, cur, standings=None, *, wait=False):
    """Optional insights must never prevent viewing or saving a match."""
    import logging
    if not cur or bundle['meta']['format_key']=='duel1v1':
        return {}
    out = {}
    try:
        if standings is None:
            standings=db.standings(bundle['tournament']['id'])
        out['scenarios']=scenarios(db,bundle,cur,standings)
    except Exception:
        logging.exception("FIFA Night scenarios unavailable")
    try:
        from night_sim import forecast
        out['forecast']=forecast(db,bundle,standings,wait=wait)
    except Exception:
        logging.exception("FIFA Night forecast unavailable")
        out['forecast']={'unavailable':True}
    return out
