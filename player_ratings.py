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
        shootout=m.get("stage")!="DUEL_LEG2" and hp is not None and ap is not None and hp!=ap and m['home_score']==m['away_score'] and result!='D'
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


# R39: shared match reference for attacking/finishing/defending; fixed pressure scales.
# No percentile ranking, no artificial separation of players.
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
        ('Kompletny zawodnik', [('attack','>=',70),('defense','>=',70),('mentality','>=',65),('consistency','>=',65),('finishing','>=',60)]),
        ('Ofensywny dominator', [('attack','>=',80),('possession','>=',75),('finishing','>=',65)]),
        ('Mistrz kontrataku', [('possession','<=',43),('attack','>=',70),('finishing','>=',78)]),
        ('Pragmatyk bez piłki', [('possession','<=',48),('attack','>=',62),('defense','>=',65),('finishing','>=',50)]),
        ('Skuteczny bez piłki', [('possession','<=',48),('finishing','>=',72),('attack','>=',48),('attack','<=',69)]),
        ('Twierdza nie do zdobycia', [('defense','>=',82),('mentality','>=',70)]),
        ('Mentalny wojownik', [('mentality','>=',82),('consistency','>=',65),('mentality-consistency','>=',8)]),
        ('Ofensywny ryzykant', [('attack','>=',75),('defense','<=',52),('attack-defense','>=',25)]),
        ('Nieskuteczny kreator', [('attack','>=',70),('finishing','<=',52),('attack-finishing','>=',22)]),
        ('Defensywny pragmatyk', [('defense','>=',75),('attack','<=',58),('defense-attack','>=',18)]),
        ('Kontroler tempa', [('possession','>=',78),('consistency','>=',72),('attack','<=',72)]),
        ('Nieprzewidywalny rywal', [('consistency','<=',43),('attack','>=',68)]),
        ('Kontrola bez zagrożenia', [('possession','>=',60),('attack','<=',48)]),
        ('Oszczędny finalizator', [('attack','>=',45),('attack','<=',55),('finishing','>=',80),('defense','>=',60)]),
        ('Bezradny pod presją', [('attack','<=',42),('defense','<=',52),('mentality','<=',40),('consistency','<=',40)]),
        ('Bezzębny atak', [('attack','<=',40),('finishing','<=',50),('defense','>=',58)]),
        ('Dziurawa obrona', [('defense','<=',38),('attack','>=',45),('attack-defense','>=',15)]),
        ('Pęka pod presją', [('mentality','<=',40),('consistency','>=',50),('consistency-mentality','>=',20)]),
        ('Nieskuteczny finalizator', [('finishing','<=',40),('attack','>=',45),('attack','<=',69)]),
        ('Poszukujący rytmu', [('attack','<=',45),('defense','<=',55),('consistency','<=',50)]),
    ),
    (
        ('Kliniczny egzekutor', [('finishing','>=',78),('attack','>=',58)]),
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
    # A specific weak profile must not be hidden by its broader parent.
    for tier,rules in enumerate(DNA_STYLE_TIERS,1):
        # A genuinely balanced profile is more descriptive than one generic
        # strength. Specific combinations still take priority.
        if tier==2 and min(scores[k] for k in DNA_LABELS)>=55 and max(scores[k] for k in DNA_LABELS)-min(scores[k] for k in DNA_LABELS)<=22:
            return 'Zrównoważony taktyk','Wszystkie sześć ocen wynosi co najmniej 55 i różni się najwyżej o 22 pkt.',2
        eligible=[]
        for order,(name,conditions) in enumerate(rules):
            margins=[surplus(c) for c in conditions]
            if min(margins)>=0:eligible.append((mean(min(v,25) for v in margins),-order,name,conditions))
        if eligible:
            if any(v[2]=='Bezradny pod presją' for v in eligible):
                eligible=[v for v in eligible if v[2]!='Poszukujący rytmu']
            _,_,name,conditions=max(eligible,key=lambda v:(v[0],v[1]))
            reason=evidence(conditions)
            if name=='Mistrz kontrataku':reason+=' To profil wyników bez piłki, nie pomiar samych kontrataków.'
            return name,reason,tier
    strongest=sorted(DNA_LABELS,key=lambda k:-scores[k])[:2]
    return 'Styl mieszany','Najwyższe oceny: '+', '.join(f'{DNA_LABELS[k].lower()} {scores[k]}/100' for k in strongest)+'. Brak wyraźnego stylu według progów.',3


def _finishing_sample(gf, q):
    g=_number(gf);xg=_number(q.get('xg_for'));shots=_number(q.get('shots_for'))
    if g is None or xg is None or shots is None or shots<=0:return None
    return g,xg,shots


def dna_reference(pairs):
    """Pooled reference from complete two-sided official matches.

    At least ten matches with both sides valid. Small pools use an explicit fixed
    reference. The reference includes all eligible players, not only full DNA
    profiles, and is shared by all profiles. No forced ranking or min/max scaling.
    """
    totals=[0.0,0.0,0.0];n=0;clean=0
    for gf,ga,home,away in pairs:
        a=(_number(gf),_number(home.get('xg_for')),_number(home.get('shots_for')))
        b=(_number(ga),_number(away.get('xg_for')),_number(away.get('shots_for')))
        if any(v is None for v in (*a,*b)):continue
        n+=1;clean+=int(gf==0)+int(ga==0)
        for i in range(3):totals[i]+=a[i]+b[i]
    g,x,sh=totals
    if n>=10 and g>0 and x>0 and sh>0:
        return {'source':'fifa_night','matches':n,'conversion':g/sh,'goals_per_xg':g/x,'goals':g/(2*n),'xg':x/(2*n),'shots':sh/(2*n),'clean_rate':clean/(2*n)}
    return {'source':'fixed','matches':n,'conversion':.25,'goals_per_xg':1.0,'goals':2.5,'xg':2.2,'shots':9.,'clean_rate':.15}


def player_dna(samples, reference=None):
    """R39: pooled attack/finishing/defense reference and fixed outcome scales.

    No dependency on other players' ratings, AI, or changes in ELO.
    """
    reference=reference or dna_reference([])
    attack_anchors=[(0,0),(.4,25),(.65,45),(1,70),(1.3,88),(1.65,98),(2,100)]
    defense_anchors=[(0,100),(.4,95),(.65,88),(1,70),(1.3,48),(1.65,25),(2.2,0)]
    attack=[]
    finishing_detail=None
    buckets=defaultdict(list);margins=[];results=[];finishing=[];defense=[];pressure_counts=defaultdict(int)
    for s in samples:
        gf,ga=s['gf'],s['ga'];q=s.get('summary') or {}
        xg=_number(q.get('xg_for'));xga=_number(q.get('xg_against'));shots=_number(q.get('shots_for'));pos=_number(q.get('possession_for'),100);opp_pos=_number(q.get('possession_against'),100)
        margins.append(gf-ga)
        results.append({'W':1.0,'D':0.5,'L':0.0}.get(s.get('result'), 1.0 if gf>ga else 0.0 if gf<ga else 0.5))
        if xg is not None and shots is not None:
            attack.append((gf,xg,shots))
        fin=_finishing_sample(gf,q)
        if fin is not None:finishing.append(fin)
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
    if attack:
        n=len(attack);g,x,sh=map(mean,zip(*attack))
        buckets['attack']=[.40*_scale(g/reference['goals'],attack_anchors)+.35*_scale(x/reference['xg'],attack_anchors)+.25*_scale(sh/reference['shots'],attack_anchors)]*n
    if finishing:
        # Compare actual goals to what the same chances/attempts yield in our
        # own matches. A two-goal neutral prior moderates small denominators.
        goals,xgs,shots=map(sum,zip(*finishing));n=len(finishing)
        conversion_ref=reference['conversion'];xg_ref=reference['goals_per_xg']
        anchors=[(0,0),(.5,18),(.75,38),(1,60),(1.25,80),(1.6,95),(2,100)]
        conversion=_scale((goals+2)/(shots*conversion_ref+2),anchors)
        efficiency=_scale((goals+2)/(xgs*xg_ref+2),anchors)
        # Efficiency matters most, but a tiny output should not imply elite finishing.
        production=_scale(goals/n/reference['goals'],attack_anchors)
        buckets['finishing']=[.25*conversion+.55*efficiency+.20*production]*n
        finishing_detail={'goals':int(goals),'shots':int(shots),'xg':round(xgs,2),
                          'conversion_pct':round(100*goals/shots,1),
                          'goals_per_xg':round(goals/xgs,2) if xgs>0 else None,
                          'reference_conversion_pct':round(100*conversion_ref,1),
                          'reference_goals_per_xg':round(xg_ref,2),
                          'reference_matches':reference['matches'],'reference_source':reference['source']}
    if defense:
        n=len(defense)
        goals=_scale(mean(ga for ga,_ in defense)/reference['goals'],defense_anchors)
        xga=_scale(mean(xg for _,xg in defense)/reference['xg'],defense_anchors)
        # Clean sheets are rare: avoid a discontinuity when the pool has none.
        clean_base=max(.05,reference['clean_rate'])
        clean=_scale((sum(ga==0 for ga,_ in defense)/n)/clean_base,[(0,35),(1,70),(2,90),(3,100)])
        buckets['defense']=[.45*goals+.40*xga+.15*clean]*n
    if margins:
        stability=_scale(pstdev(margins),[(0,100),(1,88),(2,65),(3,42),(5,0)])
        quality=_scale(mean(results),[(0,0),(.25,30),(.5,65),(.75,90),(1,100)])
        buckets['consistency']=[.35*stability+.65*quality]*len(margins)
    if buckets['mentality']:
        n=len(buckets['mentality'])
        # Two neutral pseudo-observations dampen extreme scores in small samples.
        rate=(sum(buckets['mentality'])+1)/(n+2)
        buckets['mentality']=[_scale(rate,[(0,0),(.25,25),(.5,60),(.75,90),(1,100)])]*n
    axes=[{'key':k,'label':label,'value':round(mean(buckets[k])) if len(buckets[k])>=DNA_MIN_MATCHES else None,'matches':len(buckets[k])} for k,label in DNA_LABELS.items()]
    scores={a['key']:a['value'] for a in axes}
    style,reason,tier=classify_dna(scores)
    return {'axes':axes,'style':style,'style_reason':reason,'style_tier':tier,'min_matches':DNA_MIN_MATCHES,'pressure_counts':dict(pressure_counts),'finishing_detail':finishing_detail,'reference':reference,'results_detail':{'matches':len(results),'wins':sum(v==1 for v in results),'draws':sum(v==.5 for v in results),'losses':sum(v==0 for v in results)},'version':3}
