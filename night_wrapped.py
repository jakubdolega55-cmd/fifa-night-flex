"""Season highlights. Inputs are official games, never award votes or nominees."""
from collections import Counter, defaultdict

from player_ratings import replay_elo


def game_key(m):
    return str(m['tournament_id']),int(m['match_no'])


def comeback(m, goals, pitch):
    """Only reconstruct deficits from a complete, correctly credited timeline."""
    h,a=m['home_player_id'],m['away_player_id']
    x,y=pitch(m)
    if x==y or len(goals)!=x+y or goals.count(h)!=x or goals.count(a)!=y:
        return None
    winner=h if x>y else a
    if winner!=m.get('winner_player_id'):
        return None
    gf=ga=0
    peak=(0,0,0)
    for player in goals:
        if player==winner:
            gf+=1
        else:
            ga+=1
        if ga-gf>peak[0]:
            peak=(ga-gf,gf,ga)
    if peak[0]:
        name,other=(m['home_name'],m['away_name']) if h==winner else (m['away_name'],m['home_name'])
        return peak[0],f"{peak[1]}:{peak[2]} → {max(x,y)}:{min(x,y)}",f"{name} odwraca losy meczu z {other}"


def build_wrapped(db, season):
    start=str(season['started_at'])
    with db.connect() as conn:
        history=db._official_matches_conn(conn)
        champions=db._fetchall(conn,"""SELECT p.name FROM tournaments t
            JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
            JOIN players p ON p.id=t.champion_player_id
            WHERE t.is_test=0 AND t.status='completed' AND fm.format_key<>'duel1v1'
              AND COALESCE(t.completed_at,t.created_at)>=?
            ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""",(start,))
        events=db._fetchall(conn,"""SELECT e.tournament_id,e.match_no,e.credited_player_id
            FROM match_events e JOIN tournaments t ON t.id=e.tournament_id
            WHERE t.is_test=0 AND COALESCE(t.completed_at,t.created_at)>=?
              AND e.event_type IN ('normal_goal','own_goal','penalty_goal') AND e.synthetic_de=0
            ORDER BY e.tournament_id,e.match_no,e.event_order,e.id""",(start,))
    games=[m for m in history if str(m.get('completed_at') or m.get('created_at') or '')>=start]
    if not games:
        raise ValueError("Brak oficjalnych wyników w tym sezonie.")
    slides=[]
    def add(kicker,value,detail):
        slides.append(dict(kicker=kicker,value=str(value),detail=detail))
    def score(m):
        x,y=db._stats_score_pair(m)
        return f"{m['home_name']}  {x}:{y}  {m['away_name']}"
    players={m[side+'_player_id'] for m in games for side in ('home','away')}
    duels=sum(m.get('format_key')=='duel1v1' for m in games)
    add("FIFA NIGHT","WRAPPED",
        f"Sezon {season['season_no']}   /   Nasze mecze w liczbach")
    add("Oficjalne mecze",len(games),f"Gracze  {len(players)}     •     Turnieje ukończone  {len(champions)}     •     Mecze 1 na 1  {duels}")
    goals=sum(sum(db._stats_score_pair(m)) for m in games)
    avg=f"{goals/len(games):.2f}".replace('.',',')
    add("Gole na boisku",goals,f"Średnia na mecz  {avg}     •     Bez bonusów i serii karnych")
    high=max(games,key=lambda m:sum(db._stats_score_pair(m)))
    if goals:
        add("Najwięcej bramek w jednym meczu",sum(db._stats_score_pair(high)),score(high))
    timelines=defaultdict(list)
    for event in events:
        timelines[game_key(event)].append(event['credited_player_id'])
    best=None
    for m in games:
        # A technical +1 changes the starting score, so it isn't a clean comeback.
        if m['stage']=='FINAL' and str(m.get('format_key')).startswith('double'):
            continue
        entry=comeback(m,timelines[game_key(m)],db._stats_score_pair)
        if entry and (not best or entry[0]>best[0]):
            best=entry
    if best:
        add("Największy udokumentowany powrót",best[1],best[2])
    _,changes,_=replay_elo(history,db._result_for_player)
    biggest=0
    for m in games:
        h,a=m['home_player_id'],m['away_player_id']
        win=m.get('winner_player_id')
        if not h or not a or h==a or win not in (h,a) or m['stage']=='DUEL_LEG2':
            continue
        # The rating replay deliberately skips incomplete historical matches.
        # Such a match cannot supply a reliable pre-match rating.
        if any((*game_key(m),p) not in changes for p in (h,a)):
            continue
        def before(p):
            row=changes[(*game_key(m),p)]
            return row['elo']-row['delta']
        gap=round(before(a if win==h else h)-before(win))
        if gap>biggest:
            biggest=gap
            winner=m['home_name'] if win==h else m['away_name']
            other=m['away_name'] if win==h else m['home_name']
    if biggest:
        add("Największa niespodzianka",f"−{biggest} ELO",f"{winner} pokonuje {other} mimo straty w rankingu przed meczem")
    belt=db.belt_state(history)
    tids={str(m['tournament_id']) for m in games}
    swaps=sum(m['result']=='transfer' and str(m['tournament_id']) in tids for m in belt['history'])
    if belt.get('holder_name'):
        add("Zmiany właściciela pasa",swaps,"Pas na koniec zestawienia  •  "+belt['holder_name'])
    titles=Counter(c['name'] for c in champions)
    names=[f"{name} ×{count}" if count>1 else name for name,count in titles.items()]
    for i in range(0,len(names),4):
        add("Zwycięzcy turniejów","Mistrzowie","   /   ".join(names[i:i+4]))
    add(f"Sezon {season['season_no']}","Czas na galę","FIFA NIGHT AWARDS")
    return dict(season_no=int(season['season_no']),slides=slides)
