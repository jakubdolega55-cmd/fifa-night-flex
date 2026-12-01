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


def player_dna(samples):
    """Transparent fixed scales, not percentiles; at least five valid observations per axis.
    Inputs are same-match, on-pitch goals and trusted Summary, plus known event coverage.
    """
    def number(x, upper=None):
        if isinstance(x,bool) or not isinstance(x,(int,float)) or not isfinite(x) or x<0 or (upper is not None and x>upper):return None
        return float(x)
    def clamp(v):return max(0,min(100,v))
    def avg_score(xs):return round(clamp(mean(xs))) if len(xs)>=5 else None
    buckets=defaultdict(list);margins=[]
    for s in samples:
        gf,ga=s['gf'],s['ga'];q=s.get('summary') or {}
        xg=number(q.get('xg_for'));xga=number(q.get('xg_against'));shots=number(q.get('shots_for'));pos=number(q.get('possession_for'),100);opp_pos=number(q.get('possession_against'),100);fouls=number(q.get('fouls_for'))
        margins.append(gf-ga)
        # Require the same fields for every observation of an axis.
        if xg is not None and shots is not None:
            buckets['attack'].append(mean([clamp(gf/4*100),clamp(xg/4*100),clamp(shots/16*100)]))
        if xg is not None and shots is not None and shots>0:
            # Conversion and finishing above/below xG, bounded per match.
            buckets['finishing'].append(mean([clamp(gf/shots*200),clamp(50+25*(gf-xg))]))
        if xga is not None:
            buckets['defense'].append(mean([clamp(100-20*ga),clamp(100-20*xga),100 if ga==0 else 0]))
        if pos is not None and opp_pos is not None and 99<=pos+opp_pos<=101:buckets['possession'].append(clamp((pos-25)*2))
        if fouls is not None and s.get('cards') is not None:
            buckets['discipline'].append(clamp(100-8*fouls-12*s['cards'][0]-30*s['cards'][1]))
    if len(margins)>=5:
        # Consistency is stability, not strength; a consistently losing player can score high.
        buckets['consistency']=[clamp(100-20*pstdev(margins))]*len(margins)
    labels={'attack':'Ofensywa','finishing':'Skuteczność','defense':'Defensywa','discipline':'Dyscyplina','possession':'Posiadanie','consistency':'Regularność'}
    axes=[{'key':k,'label':label,'value':avg_score(buckets[k]),'matches':len(buckets[k])} for k,label in labels.items()]
    scores={a['key']:a['value'] for a in axes}
    style=None
    if all(v is not None for v in scores.values()):
        a,f,d,di,p,c=(scores[k] for k in labels)
        if a>=65 and p>=60:style='Ofensywny dominator'
        elif f>=65 and p<45:style='Skuteczny bez piłki'
        elif d>=70 and a<55:style='Defensywny pragmatyk'
        elif f>=65 and f>=a:style='Kliniczny egzekutor'
        elif p>=65:style='Mistrz kontroli'
        elif c<40:style='Nieprzewidywalny rywal'
        else:style='Zrównoważony taktyk'
    return {'axes':axes,'style':style,'min_matches':5}
