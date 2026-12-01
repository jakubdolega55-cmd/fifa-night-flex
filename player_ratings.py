"""R37: deterministic, read-only ratings from official played matches."""
from collections import defaultdict
from math import isfinite
from statistics import mean, pstdev

START_ELO = 1000.0


def replay_elo(matches, result_for_player):
    """Input is the canonical chronological official match stream. No rounding during replay."""
    ratings = {}
    per_match = {}
    per_tournament = {}
    for m in matches:
        h,a=m.get('home_player_id'),m.get('away_player_id')
        if not h or not a or h==a or m.get('match_status')=='forfeit' or m.get('home_score') is None or m.get('away_score') is None:
            continue
        for pid,side in ((h,'home'),(a,'away')):
            ratings.setdefault(pid,dict(player_id=pid,name=m.get(f'{side}_name') or '?',elo=START_ELO,peak=START_ELO,matches=0,last_delta=0.0))
        hr,ar=ratings[h],ratings[a]
        expected=1/(1+10**((ar['elo']-hr['elo'])/400))
        result=result_for_player(m,h)
        hp,ap=m.get('home_penalties'),m.get('away_penalties')
        shootout=hp is not None and ap is not None and hp!=ap and m['home_score']==m['away_score'] and result!='D'
        k=16 if shootout else 32
        delta=k*({'W':1.0,'D':0.5,'L':0.0}[result]-expected)
        for pid,r,d in ((h,hr,delta),(a,ar,-delta)):
            r['elo']+=d;r['peak']=max(r['peak'],r['elo']);r['matches']+=1;r['last_delta']=d
            per_match[(str(m['tournament_id']),int(m['match_no']),pid)]={'elo':r['elo'],'delta':d}
            per_tournament[(str(m['tournament_id']),pid)]=r['elo']
    ranking=sorted(ratings.values(),key=lambda r:(-r['elo'],r['name'].casefold(),str(r['player_id'])))
    previous=None;rank=0
    for i,r in enumerate(ranking,1):
        # Equal *displayed* ratings share a rank; full precision remains the replay basis.
        displayed=round(r['elo'])
        if displayed!=previous:rank=i;previous=displayed
        r['rank']=rank
    return ranking,per_match,per_tournament


# R38: fixed reference scales (not rankings/percentiles). Midrange is deliberately
# centred on plausible FIFA Night performances, not on professional football.
DNA_MIN_MATCHES = 5
DNA_LABELS = {'attack':'Ofensywa','finishing':'Skuteczność','defense':'Defensywa',
              'mentality':'Mentalność','possession':'Posiadanie','consistency':'Regularność'}


def _scale(value, anchors):
    """Piecewise linear, bounded by the outer anchors; accepts descending scores."""
    if value <= anchors[0][0]:return anchors[0][1]
    for (x0,y0),(x1,y1) in zip(anchors,anchors[1:]):
        if value <= x1:return y0+(y1-y0)*(value-x0)/(x1-x0)
    return anchors[-1][1]


def _number(x, upper=None):
    if isinstance(x,bool) or not isinstance(x,(int,float)) or not isfinite(x) or x<0 or (upper is not None and x>upper):return None
    return float(x)


def pressure_observations(gf,ga,*,shootout=None,decisive=False,goal_sides=None):
    """Return observed pressure outcomes, not inferred goal sequences.

    gf/ga exclude technical DE advantage. shootout is W/L only if actually played.
    goal_sides, if supplied, must represent a complete real-goal timeline ('for'/'against').
    Each match later contributes at most one averaged observation to the axis.
    """
    pitch=1.0 if gf>ga else 0.0 if gf<ga else 0.5
    result=({'W':1.0,'L':0.0}[shootout] if shootout in ('W','L') and gf==ga else pitch)
    observed={}
    if shootout in ('W','L') and gf==ga:observed['shootout']=result
    elif abs(gf-ga)<=1:observed['close']=pitch
    if decisive:observed['decisive']=result
    if (goal_sides is not None and all(g in ('for','against') for g in goal_sides)
            and goal_sides.count('for')==gf and goal_sides.count('against')==ga):
        balance=0;led=False;trailed=False
        for side in goal_sides:
            balance+=1 if side=='for' else -1
            led|=balance>0;trailed|=balance<0
        if trailed:observed['comeback']=pitch
        if led:observed['hold_lead']=pitch
    return observed


# Rules are grouped from distinctive combinations to more general strengths.
# Each condition is a threshold on the displayed 0–100 scale or a gap between axes.
# Inside a tier the average threshold surplus resolves overlaps; exact ties use the
# fixed declaration order. The fallback is deliberately not called balanced.
# Conditions: (axis, operator, threshold), or (axis-axis, operator, threshold).
DNA_STYLE_TIERS = (
    (
        ('Ofensywny dominator', [('attack','>=',80),('possession','>=',75),('finishing','>=',65)]),
        ('Mistrz kontrataku', [('possession','<=',43),('attack','>=',70),('finishing','>=',78)]),
        ('Twierdza nie do zdobycia', [('defense','>=',82),('mentality','>=',70)]),
        ('Mentalny wojownik', [('mentality','>=',82),('consistency','>=',65),('mentality-consistency','>=',8)]),
        ('Ofensywny ryzykant', [('attack','>=',75),('defense','<=',52),('attack-defense','>=',25)]),
        ('Nieskuteczny kreator', [('attack','>=',70),('finishing','<=',52),('attack-finishing','>=',22)]),
        ('Defensywny pragmatyk', [('defense','>=',75),('attack','<=',58),('defense-attack','>=',18)]),
        ('Kontroler tempa', [('possession','>=',78),('consistency','>=',72),('attack','<=',72)]),
        ('Nieprzewidywalny rywal', [('consistency','<=',43),('attack','>=',68)]),
    ),
    (
        ('Skuteczny bez piłki', [('possession','<=',48),('finishing','>=',72),('finishing-possession','>=',25)]),
        ('Kliniczny egzekutor', [('finishing','>=',75),('finishing-attack','>=',5)]),
        ('Mistrz kontroli', [('possession','>=',75)]),
        ('Ofensywny motor', [('attack','>=',75)]),
        ('Defensywny specjalista', [('defense','>=',75)]),
        ('Gracz wielkich momentów', [('mentality','>=',78)]),
        ('Regularny zawodnik', [('consistency','>=',78)]),
        ('Nieprzewidywalny rywal', [('consistency','<=',42),('attack','>=',48)]),
    ),
)


def classify_dna(scores):
    """Return a single style, evidence and its priority tier; no style on partial data."""
    if any(scores.get(k) is None for k in DNA_LABELS):
        return None,'Za mało danych do wyznaczenia pełnego stylu gry.',None
    def value(key):
        parts=key.split('-');return scores[parts[0]]-(scores[parts[1]] if len(parts)>1 else 0)
    def surplus(cond):
        key,op,threshold=cond;v=value(key)
        return v-threshold if op=='>=' else threshold-v
    def evidence(conditions):
        keys=list(dict.fromkeys(k for key,_,_ in conditions for k in key.split('-')))
        return 'Wyróżniające cechy: '+', '.join(f'{DNA_LABELS[k].lower()} {scores[k]}/100' for k in keys)+'.'
    for tier,rules in enumerate(DNA_STYLE_TIERS,1):
        eligible=[]
        for order,(name,conditions) in enumerate(rules):
            margins=[surplus(c) for c in conditions]
            if min(margins)>=0:eligible.append((mean(margins),-order,name,conditions))
        if eligible:
            _,_,name,conditions=max(eligible,key=lambda v:(v[0],v[1]))
            reason=evidence(conditions)
            if name=='Mistrz kontrataku':reason+=' To profil wyników bez piłki, nie pomiar samych kontrataków.'
            return name,reason,tier
    # Balanced only if all six traits are reasonably similar and at least average.
    if min(scores.values())>=50 and max(scores.values())-min(scores.values())<=22:
        return 'Zrównoważony taktyk','Wszystkie sześć ocen jest co najmniej przeciętnych i różni się najwyżej o 22 pkt.',3
    strongest=sorted(DNA_LABELS,key=lambda k:-scores[k])[:2]
    return 'Styl w trakcie kształtowania','Najwyższe oceny: '+', '.join(f'{DNA_LABELS[k].lower()} {scores[k]}/100' for k in strongest)+'. Brak wyraźnego stylu według progów.',3


def player_dna(samples):
    """R38: calibrated fixed scales, same-match coverage, no missing-as-zero.

    No dependency on other players' ratings, AI, or changes in ELO.
    """
    buckets=defaultdict(list);margins=[];results=[];finishing=[];defense=[];pressure_counts=defaultdict(int)
    for s in samples:
        gf,ga=s['gf'],s['ga'];q=s.get('summary') or {}
        xg=_number(q.get('xg_for'));xga=_number(q.get('xg_against'));shots=_number(q.get('shots_for'));pos=_number(q.get('possession_for'),100);opp_pos=_number(q.get('possession_against'),100)
        margins.append(gf-ga)
        results.append(1.0 if gf>ga else 0.0 if gf<ga else 0.5)
        if xg is not None and shots is not None:
            buckets['attack'].append(.40*_scale(gf,[(0,0),(1,35),(2.5,65),(4.5,95),(6,100)])
                +.35*_scale(xg,[(0,0),(1,35),(2.2,65),(4,95),(5,100)])
                +.25*_scale(shots,[(0,0),(4,35),(9,65),(16,95),(20,100)]))
        if xg is not None and shots is not None and shots>0:
            finishing.append((gf,xg,shots))
        if xga is not None:
            defense.append((ga,xga))
        if pos is not None and opp_pos is not None and 99<=pos+opp_pos<=101:
            # Keep raw 50% centred at 60 and increase sensitivity near the centre.
            buckets['possession'].append(_scale(pos,[(25,0),(35,20),(40,35),(50,60),(60,85),(70,100)]))
        pressure=s.get('pressure') or {}
        valid=[v for k,v in pressure.items() if k in ('shootout','close','decisive','comeback','hold_lead') and v in (0,0.5,1)]
        if valid:
            buckets['mentality'].append(mean(valid))
            for k,v in pressure.items():
                if k in ('shootout','close','decisive','comeback','hold_lead') and v in (0,0.5,1):pressure_counts[k]+=1
    if finishing:
        # Aggregate ratios reduce noise from games with very few attempts.
        goals,xgs,shots=map(sum,zip(*finishing));n=len(finishing)
        conversion=_scale(goals/shots,[(0,0),(.1,35),(.2,65),(.35,90),(.5,100)])
        # +0.5 xG and goals shrink tiny denominators towards the neutral ratio 1.
        efficiency=_scale((goals+.5)/(xgs+.5),[(0,0),(.5,35),(1,65),(1.5,90),(2,100)])
        buckets['finishing']=[.5*conversion+.5*efficiency]*n
    if defense:
        n=len(defense)
        goals=mean(_scale(ga,[(0,100),(1,85),(2.5,65),(4,35),(6,0)]) for ga,_ in defense)
        xga=mean(_scale(xg,[(0,100),(1,85),(2.2,65),(4,35),(6,0)]) for _,xg in defense)
        clean=_scale(sum(ga==0 for ga,_ in defense)/n,[(0,35),(.15,65),(.35,90),(.6,100)])
        buckets['defense']=[.45*goals+.40*xga+.15*clean]*n
    if margins:
        stability=_scale(pstdev(margins),[(0,100),(1,88),(2,65),(3,42),(5,0)])
        quality=_scale(mean(results),[(0,20),(.5,65),(1,100)])
        buckets['consistency']=[.60*stability+.40*quality]*len(margins)
    if buckets['mentality']:
        n=len(buckets['mentality'])
        # Two neutral pseudo-observations dampen extreme scores in small samples.
        rate=(sum(buckets['mentality'])+1)/(n+2)
        buckets['mentality']=[_scale(rate,[(0,20),(.5,60),(1,100)])]*n
    axes=[{'key':k,'label':label,'value':round(mean(buckets[k])) if len(buckets[k])>=DNA_MIN_MATCHES else None,'matches':len(buckets[k])} for k,label in DNA_LABELS.items()]
    scores={a['key']:a['value'] for a in axes}
    style,reason,tier=classify_dna(scores)
    return {'axes':axes,'style':style,'style_reason':reason,'style_tier':tier,'min_matches':DNA_MIN_MATCHES,'pressure_counts':dict(pressure_counts),'version':2}
