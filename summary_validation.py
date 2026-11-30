"""Conservative EA FC Summary validation shared by preview and result persistence."""
import math

FIELDS = ('expected_goals','possession','shots','shots_on_target','passes','pass_accuracy',
          'tackles','tackles_won','interceptions','saves','fouls','offsides','corners')
PERCENT = {'possession','pass_accuracy'}
TRUSTED = {'expected_goals','possession','shots','fouls'}


def clean_summary(stats):
    """Return normalized snapshot + diagnostics. Never fabricate missing numbers."""
    if not isinstance(stats, dict):
        return {}, ['invalid_snapshot']
    out = {k: stats[k] for k in ('raw','source_image_indices') if k in stats}
    issues=[]
    for side in ('home','away'):
        src=stats.get(side) or {}
        if not isinstance(src,dict): src={}
        dst={}
        for key in FIELDS:
            v=src.get(key)
            if v is None:
                dst[key]=None; continue
            try:
                if isinstance(v,bool): raise ValueError()
                n=float(v)
                if not math.isfinite(n): raise ValueError()
                if n<0:
                    issues.append(f'{side}.{key}:negative'); n=abs(n)
                if key in PERCENT and n>100: raise ValueError()
                if key not in PERCENT and key!='expected_goals' and not n.is_integer(): raise ValueError()
                dst[key]=int(n) if key not in PERCENT and key!='expected_goals' else n
            except (TypeError,ValueError,OverflowError):
                dst[key]=None; issues.append(f'{side}.{key}:invalid')
        for lower,upper in [('shots_on_target','shots'),('tackles_won','tackles')]:
            if dst[lower] is not None and dst[upper] is not None and dst[lower]>dst[upper]:
                dst[lower]=None;issues.append(f'{side}.{lower}:inconsistent')
        out[side]=dst
    hp,ap=out['home']['possession'],out['away']['possession']
    if hp is not None and ap is not None and not 99-1e-9<=hp+ap<=101+1e-9:
        out['home']['possession']=out['away']['possession']=None
        issues.append('possession:sum')
    out['usable_for_awards']=bool(stats.get('usable_for_awards')) and any(
        out[s][k] is not None for s in ('home','away') for k in TRUSTED)
    return out,issues
