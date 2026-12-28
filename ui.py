from __future__ import annotations

import hashlib
import html
import math
import random

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from logic import structure_match_preview, is_wildcard_slot
from team_visuals import team_visual_html, team_logo_data_uri, team_flag_data_uri

TEAM_SHORT = {
    "Bayern Monachium":"BAYERN", "FC Barcelona":"BARCA", "PSG":"PSG", "Liverpool":"LIVERPOOL", "Manchester City":"MAN CITY", "Real Madryt":"REAL", "Arsenal":"ARSENAL", "Atletico":"ATLETICO", "Man United":"MAN UTD", "Inter":"INTER", "BVB":"BVB",
    "Hiszpania":"HISZPANIA", "Anglia":"ANGLIA", "Brazylia":"BRAZYLIA", "Niemcy":"NIEMCY", "Portugalia":"PORTUGALIA",
    "Dowolna drużyna (Real Madryt banned)":"DZIKA KARTA",
    "Dowolna drużyna #1 (Real Madryt banned)":"WC 1",
    "Dowolna drużyna #2 (Real Madryt banned)":"WC 2",
    "Dowolna drużyna #3 (Real Madryt banned)":"WC 3",
    "Dowolna drużyna #4 (Real Madryt banned)":"WC 4",
    "Dowolna drużyna #5 (Real Madryt banned)":"WC 5",
}
COLORS=["#2563EB","#DB2777","#0891B2","#EA580C","#16A34A","#7C3AED","#CA8A04"]
FIT_SCRIPT = """
<script>
(function(){
  function fit(){
    const body=document.body, doc=document.documentElement;
    const h=Math.max(body?body.scrollHeight:0, doc?doc.scrollHeight:0)+8;
    window.parent.postMessage({isStreamlitMessage:true,type:"streamlit:setFrameHeight",height:h},"*");
  }
  window.addEventListener("load",fit);
  window.addEventListener("resize",fit);
  if(window.ResizeObserver) new ResizeObserver(fit).observe(document.body);
  [50,250,800,1800,3500,7000,11000].forEach(ms=>setTimeout(fit,ms));
})();
</script>
"""

JOKES={
    "Bayern Monachium":["Bundesliga tax activated.","Harry Kane pyta, czy za to też jest trofeum."],
    "FC Barcelona":["Dźwignia finansowa odpalona.","Laporta sprzedał przyszły grill, żeby to sfinansować."],
    "PSG":["Projekt Champions League, kolejny sezon.","Budżet bez limitu. Wymówki też."],
    "Liverpool":["You'll Never Walk Alone. Chyba że odpadniesz.","Anfield mode: ON."],
    "Manchester City":["Pep już rysuje 14 nowych pozycji.","Posiadanie piłki: przewidywane 97%."],
}


def inject_css():
    st.markdown("""<style>
    [data-testid="stAppViewContainer"] .main,[data-testid="stMain"]{max-width:none!important;width:100%!important}[data-testid="stMainBlockContainer"],[data-testid="stAppViewBlockContainer"],.stMainBlockContainer,.main .block-container,.block-container{width:calc(100vw - 24px)!important;max-width:1880px!important;margin-left:auto!important;margin-right:auto!important;padding:1rem 12px 4rem!important}.hero{padding:28px 34px;border-radius:24px;background:linear-gradient(135deg,#121d35,#16344a 56%,#145a4a);border:1px solid rgba(255,255,255,.12);margin-bottom:18px;color:#f8fafc!important;box-shadow:0 14px 34px rgba(2,8,23,.14)}.hero h1{margin:0;font-size:clamp(2.2rem,3.2vw,4.15rem);color:white!important}.hero p{margin:6px 0 0;color:#dbeafe!important;font-size:1.02rem}.match-card,.mini-card{border:1px solid rgba(148,163,184,.22);border-radius:20px;padding:22px 24px;background:linear-gradient(145deg,#111827,#162338);margin:10px 0 16px;color:#f8fafc!important;box-shadow:0 10px 28px rgba(2,8,23,.13)}.match-no{color:#94a3b8!important;text-transform:uppercase;font-size:.9rem;letter-spacing:.08em}.player-big{color:#fff!important;font-weight:850;font-size:clamp(1.45rem,2vw,2.2rem)}.team-small{color:#cbd5e1!important;font-size:1rem}.scoreline{color:#fff!important;font-size:1.55rem;font-weight:850}.winner{text-align:center;padding:32px;border-radius:26px;color:#fff!important;background:linear-gradient(145deg,#2b2108,#4b3507);border:1px solid rgba(250,204,21,.45)}div.stButton>button,div[data-testid='stFormSubmitButton']>button{min-height:48px;border-radius:14px;font-weight:800}div[data-testid='stNumberInput'] input{font-size:1.25rem;text-align:center;font-weight:800}.score-separator{text-align:center;font-size:1.9rem;font-weight:900;padding-top:34px}.status-chip{display:inline-block;border:1px solid rgba(128,128,128,.35);border-radius:999px;padding:4px 10px;font-size:.78rem}.format-card{border:1px solid rgba(148,163,184,.22);border-radius:16px;padding:12px 14px;margin:6px 0;background:rgba(15,23,42,.04)}
    @media(max-width:900px){[data-testid="stMainBlockContainer"],.main .block-container,.block-container{width:100%!important;max-width:100%!important;padding-left:.9rem!important;padding-right:.9rem!important}.hero{padding:19px 17px;border-radius:18px}.match-card,.mini-card{padding:16px;border-radius:16px}.player-big{font-size:1.45rem}.team-small{font-size:.92rem}}
    @media(max-width:640px){[data-testid="stMainBlockContainer"],.main .block-container,.block-container{padding-left:.75rem!important;padding-right:.75rem!important;padding-top:.55rem!important}.hero{padding:17px 15px;border-radius:18px}.match-card,.mini-card{padding:14px;border-radius:16px}div.stButton>button,div[data-testid='stFormSubmitButton']>button{width:100%;min-height:52px}.score-separator{padding-top:30px}}
    </style>""",unsafe_allow_html=True)


def hero(subtitle="4–8 graczy • jeden link • różne formaty"):
    st.markdown(f'<div class="hero"><h1>⚽ FIFA NIGHT FLEX</h1><p>{html.escape(subtitle)}</p></div>',unsafe_allow_html=True)


def joke_for(player,team,tid):
    if is_wildcard_slot(team):
        raw=str(team or "").casefold()
        if "francja banned" in raw:
            choices=["Wildcard. Francja ogląda z trybun 🚫","Francja złożyła protest. Odrzucony."]
        elif "real madryt banned" in raw:
            choices=["Wildcard. Real Madryt nadal banned 🚫","Florentino złożył protest. Odrzucony."]
        else:
            choices=["Wildcard. Teraz dopiero zaczyna się kombinowanie.","Dzika karta. Komisja umywa ręce."]
    else: choices=JOKES.get(team,["Los zdecydował. Pretensje do komisji."])
    d=hashlib.sha256(f"{player}|{team}|{tid}".encode()).digest(); return choices[int.from_bytes(d[:2],"big")%len(choices)]


def _sector_path(i,n,r=182,c=210):
    span=360/n; start=i*span-span/2; end=i*span+span/2
    def pt(deg):
        rad=math.radians(deg); return c+r*math.sin(rad),c-r*math.cos(rad)
    x1,y1=pt(start);x2,y2=pt(end);large=1 if span>180 else 0
    return f"M {c} {c} L {x1:.2f} {y1:.2f} A {r} {r} 0 {large} 1 {x2:.2f} {y2:.2f} Z"


def render_wheel(result,player,tid,pool,display_result=None):
    display_result = display_result or result
    wheel_result = result
    if wheel_result not in pool:
        # Po zatwierdzeniu WC `result` może być już konkretnym klubem,
        # podczas gdy koło nadal zawiera techniczny slot Wild Card.
        wildcards=[x for x in pool if is_wildcard_slot(x)]
        if wildcards:
            wheel_result=wildcards[0]
        elif pool:
            wheel_result=pool[0]
        else:
            st.error("Brak drużyn w puli losowania.")
            return
    n=len(pool); idx=pool.index(wheel_result); seed=int.from_bytes(hashlib.sha256(f"{tid}-{player}-{display_result}".encode()).digest()[:4],"big"); rng=random.Random(seed)
    span=360/n; offset=rng.uniform(-span*.24,span*.24); rotation=8*360+(360-(idx*span+offset))%360

    # TV wheel: larger canvas + deliberately short labels. 8–10 player wheels
    # otherwise become unreadable, especially with five Wild Card slots in FC27.
    c=280; r=238; label_r=170
    def sector_path_tv(i:int)->str:
        start_deg=i*span-span/2; end_deg=i*span+span/2
        def pt(deg):
            rad=math.radians(deg); return c+r*math.sin(rad),c-r*math.cos(rad)
        x1,y1=pt(start_deg); x2,y2=pt(end_deg); large=1 if span>180 else 0
        return f"M {c} {c} L {x1:.2f} {y1:.2f} A {r} {r} 0 {large} 1 {x2:.2f} {y2:.2f} Z"

    sectors=[];labels=[]
    for i,team in enumerate(pool):
        sectors.append(f'<path d="{sector_path_tv(i)}" fill="{COLORS[i%len(COLORS)]}" stroke="rgba(255,255,255,.25)" stroke-width="2"/>')
        deg=i*span;rad=math.radians(deg);x=c+label_r*math.sin(rad);y=c-label_r*math.cos(rad)
        if is_wildcard_slot(team):
            # Supports WC1–WC5 even if a future pool name is not explicitly in TEAM_SHORT.
            import re
            m=re.search(r"#(\d+)",str(team)); label=f"WC {m.group(1)}" if m else "WILD CARD"
        else:
            label=TEAM_SHORT.get(team,team[:12].upper())
        labels.append(f'<text x="{x:.1f}" y="{y:.1f}" class="wl" text-anchor="middle" dominant-baseline="middle">{html.escape(label)}</text>')
    if any(is_wildcard_slot(x) for x in pool):
        joined=" ".join(str(x) for x in pool).casefold()
        banned_note=" • Francja banned" if "francja banned" in joined else (" • Real Madryt poza kołem" if "real madryt banned" in joined else "")
        wc_note=f"<div class='legend'><b>WC</b> = Wild Card{banned_note}</div>"
    else:
        wc_note=""
    components.html(f"""<div class='card'><div class='eye'>LOSOWANIE DRUŻYNY</div><div class='who'>Teraz losujemy dla <b>{html.escape(player)}</b></div><div class='shell'><div class='pointer'><span></span></div><svg viewBox='0 0 560 560'><g class='spin'>{''.join(sectors)}{''.join(labels)}<circle cx='280' cy='280' r='56' fill='#07111f' stroke='#f8fafc' stroke-width='8'/><text x='280' y='280' text-anchor='middle' dominant-baseline='middle' class='hub'>FC</text></g></svg></div>{wc_note}<div class='land'><div class='small'>{html.escape(player)} dostaje</div><div class='crest'>{team_visual_html(display_result,72)}</div><div class='team'>{html.escape(display_result)}</div><div class='joke'>{html.escape(joke_for(player,display_result,tid))}</div></div></div>
    <style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.card{{width:100%;max-width:1400px;margin:2px auto;padding:18px 18px 16px;border-radius:26px;background:radial-gradient(circle at 50% 28%,#1e3a5f,#111c30 48%,#0b1220);border:1px solid rgba(148,163,184,.22);color:#f8fafc;text-align:center;overflow:hidden}}.eye{{font-size:12px;font-weight:950;letter-spacing:.19em;color:#7dd3fc}}.who{{font-size:20px;color:#dbeafe;margin:5px 0 2px}}.shell{{position:relative;width:min(74vw,560px);margin:0 auto}}svg{{display:block;width:100%;filter:drop-shadow(0 18px 22px rgba(0,0,0,.38))}}.spin{{transform-box:view-box;transform-origin:280px 280px;animation:spin 10s cubic-bezier(.08,.72,.10,1) forwards}}@keyframes spin{{to{{transform:rotate({rotation:.2f}deg)}}}}.wl{{fill:white;font-size:{'17' if n>=9 else '18'}px;font-weight:1000;letter-spacing:.02em;paint-order:stroke;stroke:rgba(0,0,0,.58);stroke-width:4px;stroke-linejoin:round}}.hub{{fill:#fff;font-size:27px;font-weight:1000}}.pointer{{position:absolute;z-index:5;top:3px;left:50%;transform:translateX(-50%);width:52px;height:62px}}.pointer:before{{content:'';position:absolute;left:8px;top:0;width:36px;height:36px;border-radius:50%;background:#f8fafc;border:6px solid #0b1220;box-shadow:0 5px 12px rgba(0,0,0,.3)}}.pointer span{{position:absolute;left:12px;top:30px;border-left:14px solid transparent;border-right:14px solid transparent;border-top:27px solid #f8fafc}}.legend{{display:inline-block;margin:-1px auto 7px;padding:5px 11px;border-radius:999px;background:rgba(15,23,42,.75);border:1px solid rgba(148,163,184,.2);font-size:12px;color:#94a3b8}}.legend b{{color:#f8fafc}}.land{{opacity:0;transform:translateY(8px);animation:land .38s ease 9.72s forwards;min-height:78px}}@keyframes land{{to{{opacity:1;transform:none}}}}.small{{font-size:12px;color:#94a3b8;text-transform:uppercase;font-weight:850}}.crest{{display:flex;justify-content:center;align-items:center;margin:7px 0 3px}}.team{{font-size:clamp(24px,4vw,34px);font-weight:1000;color:#fff;margin:4px 0}}.joke{{font-size:14px;color:#cbd5e1}}@media(max-width:720px){{.card{{padding:14px 8px 13px}}.shell{{width:min(92vw,500px)}}.wl{{font-size:{'15' if n>=9 else '16'}px}}.who{{font-size:17px}}}}</style>{FIT_SCRIPT}""",height=760,scrolling=False)

def render_draft_order(players,redraws=0):
    ordered=sorted(players,key=lambda p:int(p.get("team_reveal_order") or 999))
    rows=[]
    for i,p in enumerate(ordered,1):
        delay=1.2+(i-1)*4.5
        rows.append(f"<li style='--d:{delay:.2f}s'><span class='num'>{i}</span><span class='wait'>losujemy...</span><b>{html.escape(str(p.get('name') or ''))}</b></li>")
    duration=1.2+(len(ordered)-1)*4.5+1.0
    paid=f"<div class='paid'>💸 Podgrzane kulki: <b>{redraws}</b></div>" if redraws else ""
    components.html(f"""<div class='draw'><div class='eye'>KOLEJNOŚĆ DRAFTU</div><div class='title'>Kto wybiera pierwszy?</div>{paid}<div class='box order'><ul>{''.join(rows)}</ul></div><div class='foot'>✅ Kolejność ustalona.</div></div><style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.draw{{max-width:680px;margin:4px auto;padding:22px;border-radius:24px;background:radial-gradient(circle at 50% 0,#19395a,#101d32 38%,#0b1220);border:1px solid rgba(148,163,184,.24);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:900;letter-spacing:.18em;color:#7dd3fc}}.title{{font-size:21px;font-weight:950;margin:5px 0 14px}}.paid{{display:inline-block;margin-bottom:8px;padding:5px 10px;border-radius:999px;background:#422006;color:#fde68a;font-size:12px}}.box{{max-width:520px;margin:auto;border-radius:18px;padding:8px 16px;text-align:left;background:#101c31;border:1px solid rgba(148,163,184,.22)}}ul{{list-style:none;padding:0;margin:0}}li{{position:relative;display:flex;align-items:center;gap:12px;min-height:54px;border-top:1px solid rgba(148,163,184,.14)}}li:first-child{{border-top:0}}.num{{width:34px;height:30px;border-radius:999px;display:grid;place-items:center;background:#1e293b;color:#7dd3fc;font-size:13px;font-weight:950}}li .wait{{position:absolute;left:46px;color:#64748b;font-size:13px;animation:hide .2s ease var(--d) forwards}}li b{{opacity:0;transform:translateX(-10px);font-size:18px;color:white;animation:show .42s ease var(--d) forwards}}@keyframes hide{{to{{opacity:0}}}}@keyframes show{{to{{opacity:1;transform:none}}}}.foot{{margin-top:14px;color:#86efac;font-size:13px;font-weight:800;opacity:0;animation:show .35s ease {duration:.2f}s forwards}}@media(max-width:620px){{.draw{{padding:16px 10px}}.title{{font-size:18px}}}}</style>{FIT_SCRIPT}""",height=max(350,170+len(ordered)*55),scrolling=False)


def _draw_layout(format_key,draw):
    s=draw["slots"]
    if format_key in ("groups6", "groups6_full"): return [("GRUPA A",[("A1",s["A1"]),("A2",s["A2"]),("A3",s["A3"])]),("GRUPA B",[("B1",s["B1"]),("B2",s["B2"]),("B3",s["B3"])])], ["A1","B1","A2","B2","A3","B3"]
    if format_key in ("groups7","groups7_sf"): return [("GRUPA A",[(f"A{i}",s[f"A{i}"]) for i in range(1,5)]),("GRUPA B",[(f"B{i}",s[f"B{i}"]) for i in range(1,4)])], ["A1","B1","A2","B2","A3","B3","A4"]
    if format_key=="league3_final": return [("KOLEJNOŚĆ LIGI",[("A",s["A"]),("B",s["B"]),("C",s["C"])])], ["A","B","C"]
    if format_key=="league4_final": return [("MECZ OTWARCIA 1",[("1",s["A"]),("2",s["B"])]),("MECZ OTWARCIA 2",[("3",s["C"]),("4",s["D"])])], ["A","B","C","D"]
    if format_key=="double5": return [("MECZ 1",[("A",s["A"]),("B",s["B"])]),("MECZ 2",[("C",s["C"]),("D",s["D"])]),("WOLNY LOS",[("E",s["E"])])], ["A","B","C","D","E"]
    if format_key=="league5_final": return [("KOLEJNOŚĆ LIGI",[("A",s["A"]),("B",s["B"]),("C",s["C"]),("D",s["D"]),("E",s["E"])])], ["A","B","C","D","E"]
    if format_key=="double7": return [("MECZ 1",[("A",s["A"]),("B",s["B"])]),("MECZ 2",[("C",s["C"]),("D",s["D"])]),("MECZ 3",[("E",s["E"]),("F",s["F"])]),("WOLNY LOS",[("G",s["G"])])], ["A","B","C","D","E","F","G"]
    if format_key in ("groups8_sf","groups8_barrage"): return [("GRUPA A",[(f"A{i}",s[f"A{i}"]) for i in range(1,5)]),("GRUPA B",[(f"B{i}",s[f"B{i}"]) for i in range(1,5)])], ["A1","B1","A2","B2","A3","B3","A4","B4"]
    if format_key in ("groups9_final4","groups9_barrage_final3","groups9_top8"): return [("GRUPA A",[(f"A{i}",s[f"A{i}"]) for i in range(1,4)]),("GRUPA B",[(f"B{i}",s[f"B{i}"]) for i in range(1,4)]),("GRUPA C",[(f"C{i}",s[f"C{i}"]) for i in range(1,4)])], ["A1","B1","C1","A2","B2","C2","A3","B3","C3"]
    if format_key=="groups10_sf": return [("GRUPA A",[(f"A{i}",s[f"A{i}"]) for i in range(1,6)]),("GRUPA B",[(f"B{i}",s[f"B{i}"]) for i in range(1,6)])], ["A1","B1","A2","B2","A3","B3","A4","B4","A5","B5"]
    if format_key=="double8": return [("MECZ 1",[("A",s["A"]),("B",s["B"])]),("MECZ 2",[("C",s["C"]),("D",s["D"])]),("MECZ 3",[("E",s["E"]),("F",s["F"])]),("MECZ 4",[("G",s["G"]),("H",s["H"])])], ["A","B","C","D","E","F","G","H"]
    return [],[]


def _render_match_structure_draw(format_key, draw, redraws=0, name_map=None):
    preview=structure_match_preview(format_key,draw)
    if not preview:
        return False
    names=name_map or {}
    cards=[]; max_order=-1
    def side_html(src,side):
        nonlocal max_order
        if not src:
            return ""
        if src.get("kind")=="player":
            order=int(src.get("reveal_order") if src.get("reveal_order") is not None else 99)
            max_order=max(max_order,order); delay=1.0+order*4.5
            nm=names.get(str(src.get("player_id") or ""),"?")
            return f"<div class='side player {side}' style='--d:{delay:.2f}s'><span>{'1. LOS' if side=='home' else '2. LOS'}</span><b>{html.escape(str(nm))}</b></div>"
        nm=str(src.get("label") or src.get("name") or "?")
        return f"<div class='side ref {side}'><span>ZALEŻNOŚĆ</span><b>{html.escape(nm)}</b></div>"
    for row in preview:
        no=row.get("match_no"); label=str(row.get("stage_label") or row.get("stage") or "MECZ")
        badge=f"M{int(no)} • {html.escape(label)}" if no else html.escape(label)
        playin=' playin' if str(row.get('stage'))=='PLAY_IN' else ''
        if row.get('away'):
            body=f"<div class='duel'>{side_html(row.get('home'),'home')}<div class='vs'>VS</div>{side_html(row.get('away'),'away')}</div>"
        else:
            body=f"<div class='duel bye'>{side_html(row.get('home'),'home')}<div class='byeMark'>🍀 WOLNY LOS</div></div>"
        cards.append(f"<div class='match{playin}'><div class='badge'>{badge}</div>{body}</div>")
    finish_delay=1.0+max(max_order,0)*4.5+1.0
    paid=f"<div class='paid'>💸 Podgrzane kulki: <b>{redraws}</b></div>" if redraws else ""
    title='Losujemy pary pierwszej fazy' if format_key.startswith('double') else 'Losujemy pary 1. rundy Swiss'
    sub='Najpierw pierwszy zawodnik pary, potem jego rywal. PLAY-IN jest oznaczony osobno.' if format_key.startswith('double') else 'Każda pokazana para jest dokładnie parą 1. rundy — po starcie nie ma ukrytego przetasowania.'
    components.html(f"""<div class='drawPairs'><div class='eye'>OFICJALNE LOSOWANIE FIFA NIGHT</div><div class='title'>{title}</div><div class='sub'>{sub}</div>{paid}<div class='matches'>{''.join(cards)}</div><div class='foot'>✅ Układ gotowy. To są pary, które trafią do terminarza.</div></div>
    <style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.drawPairs{{max-width:1040px;margin:4px auto;padding:24px;border-radius:26px;background:radial-gradient(circle at 50% 0,#183b58,#101d32 42%,#0b1220);border:1px solid rgba(148,163,184,.24);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.19em;color:#7dd3fc}}.title{{font-size:27px;font-weight:1000;margin:5px 0 2px}}.sub{{font-size:13px;color:#94a3b8;margin-bottom:15px}}.paid{{display:inline-block;margin:0 0 10px;padding:5px 10px;border-radius:999px;background:#422006;color:#fde68a;font-size:12px}}.matches{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px}}.match{{padding:15px;border-radius:19px;background:#101c31;border:1px solid #334155;text-align:left;box-shadow:0 9px 22px rgba(0,0,0,.14)}}.match.playin{{border-color:#b7791f;background:linear-gradient(145deg,#31230d,#151b29)}}.badge{{display:inline-block;margin-bottom:10px;padding:5px 9px;border-radius:999px;background:#17283c;color:#9fdcf6;font-size:11px;font-weight:1000;letter-spacing:.08em}}.playin .badge{{background:#4a3008;color:#fde68a}}.duel{{display:grid;grid-template-columns:minmax(0,1fr) 42px minmax(0,1fr);align-items:stretch;gap:8px}}.side{{min-height:76px;border-radius:15px;padding:12px 10px;display:flex;flex-direction:column;justify-content:center;text-align:center;background:#14243a;border:1px solid rgba(148,163,184,.2)}}.side span{{font-size:9px;font-weight:950;letter-spacing:.12em;color:#64748b}}.side b{{font-size:20px;line-height:1.13;overflow-wrap:anywhere}}.player{{opacity:0;transform:translateY(9px) scale(.98);animation:reveal .42s ease var(--d) forwards}}.ref{{background:#0d1726;border-style:dashed}}.ref b{{font-size:16px;color:#cbd5e1}}.vs{{display:grid;place-items:center;color:#64748b;font-size:12px;font-weight:1000}}.bye{{grid-template-columns:minmax(0,1fr) 1fr}}.byeMark{{display:grid;place-items:center;border-radius:15px;background:#26330f;border:1px solid #64791d;color:#d9f99d;font-weight:1000;font-size:16px}}.foot{{margin-top:15px;color:#86efac;font-size:13px;font-weight:850;opacity:0;animation:reveal .35s ease {finish_delay:.2f}s forwards}}@keyframes reveal{{to{{opacity:1;transform:none}}}}@media(max-width:760px){{.drawPairs{{padding:16px 9px;border-radius:18px}}.matches{{grid-template-columns:1fr;gap:9px}}.title{{font-size:22px}}.side b{{font-size:18px}}}}</style>{FIT_SCRIPT}""",height=max(470,250+((len(cards)+1)//2)*120),scrolling=True)
    return True


def render_structure_draw(format_key,draw,redraws=0,name_map=None):
    if _render_match_structure_draw(format_key,draw,redraws,name_map):
        return
    groups,seq=_draw_layout(format_key,draw)
    if not groups or not seq:
        st.error(f"Nie udało się przygotować wizualizacji losowania dla formatu: {format_key}")
        return
    pos={slot:i for i,slot in enumerate(seq)}; delay=lambda slot:1.4+pos[slot]*4.5
    cards=[]
    for title,rows in groups:
        rr=[]
        for slot,name in rows:
            if name_map: name=name_map.get(name,name)
            # slot keys A/B etc must map to actual draw keys for delay.
            dkey=slot
            if format_key=="league4_final": dkey={"1":"A","2":"B","3":"C","4":"D"}[slot]
            rr.append(f"<li style='--d:{delay(dkey):.2f}s'><span class='num'>{html.escape(slot)}</span><span class='wait'>oczekuje...</span><b>{html.escape(name)}</b></li>")
        cards.append(f"<div class='box'><div class='bt'>{html.escape(title)}</div><ul>{''.join(rr)}</ul></div>")
    duration=1.4+(len(seq)-1)*4.5+1.0
    paid=f"<div class='paid'>💸 Podgrzane kulki: <b>{redraws}</b></div>" if redraws else ""
    grid_cols=2 if len(groups)==4 else min(len(groups),3)
    components.html(f"""<div class='draw'><div class='eye'>OFICJALNE LOSOWANIE FIFA NIGHT</div><div class='title'>Losujemy po kolei. Komisja prosi o ciszę.</div>{paid}<div class='grid'>{''.join(cards)}</div><div class='foot'>✅ Losowanie zakończone. Reklamacji brak.</div></div><style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.draw{{max-width:900px;margin:4px auto;padding:22px;border-radius:24px;background:radial-gradient(circle at 50% 0,#19395a,#101d32 38%,#0b1220);border:1px solid rgba(148,163,184,.24);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:900;letter-spacing:.18em;color:#7dd3fc}}.title{{font-size:19px;font-weight:950;margin:4px 0 12px}}.paid{{display:inline-block;margin-bottom:8px;padding:5px 10px;border-radius:999px;background:#422006;color:#fde68a;font-size:12px}}.grid{{display:grid;grid-template-columns:repeat({grid_cols},1fr);gap:12px;align-items:start}}.box{{border-radius:18px;padding:14px;text-align:left;background:#101c31;border:1px solid rgba(148,163,184,.22)}}.bt{{font-size:16px;font-weight:1000;margin-bottom:5px;color:#fff}}ul{{list-style:none;padding:0;margin:0}}li{{position:relative;display:flex;align-items:center;gap:10px;min-height:52px;border-top:1px solid rgba(148,163,184,.14)}}li:first-child{{border-top:0}}.num{{width:34px;height:28px;border-radius:999px;display:grid;place-items:center;background:#1e293b;color:#94a3b8;font-size:11px;font-weight:950}}li .wait{{position:absolute;left:44px;color:#64748b;font-size:13px;animation:hide .2s ease var(--d) forwards}}li b{{opacity:0;transform:translateX(-10px);font-size:16px;color:white;animation:show .42s ease var(--d) forwards}}@keyframes hide{{to{{opacity:0}}}}@keyframes show{{to{{opacity:1;transform:none}}}}.foot{{margin-top:14px;color:#86efac;font-size:13px;font-weight:800;opacity:0;animation:show .35s ease {duration:.2f}s forwards}}@media(max-width:620px){{.draw{{padding:14px 8px;border-radius:18px}}.grid{{grid-template-columns:1fr;gap:9px}}.box{{padding:10px 12px}}.title{{font-size:16px}}li b{{overflow-wrap:anywhere;word-break:break-word}}}}</style>{FIT_SCRIPT}""",height=max(420,180+max(len(rows) for _,rows in groups)*55+(len(groups)-1)*20),scrolling=True)


def standings_df(rows):
    """Build a display table for groups, leagues, Final Three and Swiss.

    Swiss rows are already returned in ranking order, but intentionally do not
    carry ``position`` or ``d`` keys.  Keep the presentation helper tolerant
    of those format-specific omissions instead of crashing the TV/AUTO view.
    """
    out=[]
    for idx,r in enumerate(rows or [], start=1):
        out.append({
            "#":r.get("position", idx),
            "Gracz":r.get("name", "?"),
            "Drużyna":r.get("team", ""),
            "M":r.get("m", 0),
            "W":r.get("w", 0),
            "R":r.get("d", 0),
            "P":r.get("l", 0),
            "Bramki":f'{r.get("gf", 0)}:{r.get("ga", 0)}',
            "+/-":r.get("gd", 0),
            "Pkt":r.get("pts", 0),
        })
    return pd.DataFrame(out)


def result_text(m):
    if m.get("home_score") is None:return "—"
    s=f'{m["home_score"]}:{m["away_score"]}'
    if m.get("home_penalties") is not None:s+=f' ({"k. dwumeczu" if m.get("stage")=="DUEL_LEG2" else "k."} {m["home_penalties"]}:{m["away_penalties"]})'
    return s


def render_double5_mid_draw(player_name: str, candidates: list[dict], selected: dict):
    names=[html.escape(str(c.get("name") or "?")) for c in candidates]
    sel=html.escape(str((selected or {}).get("name") or "?"))
    cand_html="".join(f"<div class='cand' style='--d:{0.8+i*4.5:.2f}s'>{n}</div>" for i,n in enumerate(names))
    finish_delay=0.8+max(len(names)-1,0)*4.5+1.2
    components.html(f"""<div class='mid'><div class='eye'>NADZWYCZAJNE LOSOWANIE</div><div class='title'>Koniec wakacji dla <b>{html.escape(player_name)}</b></div><div class='sub'>Losujemy zwycięzcę, z którym zagra gracz ze Szczęśliwym losem.</div><div class='cands'>{cand_html}</div><div class='arrow'>↓</div><div class='selected'><span>PRZECIWNIK</span><b>{sel}</b></div><div class='j'>Szczęśliwy los dobiegł końca. Prosimy zejść z leżaka.</div></div>
    <style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.mid{{max-width:720px;margin:auto;padding:24px;border-radius:24px;background:radial-gradient(circle at 50% 0,#233b63,#111c30 44%,#0b1220);border:1px solid rgba(148,163,184,.22);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.18em;color:#7dd3fc}}.title{{font-size:23px;font-weight:950;margin:5px 0}}.sub{{color:#94a3b8;font-size:14px}}.cands{{display:grid;grid-template-columns:repeat({max(1,len(names))},1fr);gap:10px;margin:18px auto 8px;max-width:560px}}.cand{{padding:15px 8px;border-radius:15px;background:#17233a;border:1px solid #334155;font-weight:900;opacity:.45;animation:pulse .65s ease var(--d) 2 alternate}}@keyframes pulse{{to{{opacity:1;transform:scale(1.05);border-color:#7dd3fc}}}}.arrow{{font-size:25px;color:#64748b}}.selected{{display:inline-flex;flex-direction:column;gap:2px;min-width:260px;padding:14px 24px;border-radius:18px;background:#052e2b;border:1px solid #34d399;opacity:0;animation:show .35s ease {finish_delay:.2f}s forwards}}.selected span{{font-size:10px;letter-spacing:.15em;color:#6ee7b7;font-weight:950}}.selected b{{font-size:25px}}.j{{margin-top:14px;color:#cbd5e1;opacity:0;animation:show .35s ease {finish_delay+0.4:.2f}s forwards}}@keyframes show{{to{{opacity:1}}}}@media(max-width:560px){{.mid{{padding:16px 8px;border-radius:18px}}.cands{{grid-template-columns:1fr;gap:8px}}.selected{{min-width:0;width:100%}}.selected b{{overflow-wrap:anywhere}}}}</style>{FIT_SCRIPT}""",height=410,scrolling=True)



def render_double_wb_pairing_draw(format_key: str, pairs: list[dict]):
    cards=[]
    for i,p in enumerate(pairs):
        cards.append(f"<div class='pair' style='--d:{0.9+i*4.5:.2f}s'><span>WINNERS BRACKET • M{int(p.get('match_no') or 0)}</span><b>{html.escape(str(p.get('home_name') or '?'))}</b><i>VS</i><b>{html.escape(str(p.get('away_name') or '?'))}</b></div>")
    subtitle='Po pierwszej rundzie losujemy pary następnej rundy Winners Bracket.'
    finish_delay=0.9+max(len(pairs)-1,0)*4.5+1.0
    components.html(f"""<div class='wb'><div class='eye'>LOSOWANIE WINNERS BRACKET</div><div class='title'>Kto gra z kim?</div><div class='sub'>{subtitle}</div><div class='pairs'>{''.join(cards)}</div><div class='foot'>Pary wylosowane.</div></div><style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.wb{{max-width:820px;margin:auto;padding:24px;border-radius:24px;background:radial-gradient(circle at 50% 0,#19395a,#101d32 44%,#0b1220);border:1px solid rgba(148,163,184,.22);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.18em;color:#7dd3fc}}.title{{font-size:26px;font-weight:1000;margin:5px 0}}.sub{{color:#94a3b8;font-size:14px}}.pairs{{display:grid;grid-template-columns:repeat(2,1fr);gap:12px;margin-top:18px}}.pair{{padding:18px 12px;border-radius:18px;background:#111c31;border:1px solid #334155;display:grid;gap:5px;opacity:0;transform:translateY(10px);animation:reveal .45s ease var(--d) forwards}}.pair span{{font-size:10px;letter-spacing:.1em;color:#94a3b8;font-weight:900}}.pair b{{font-size:20px}}.pair i{{font-style:normal;color:#64748b;font-size:12px;font-weight:900}}.foot{{margin-top:14px;color:#86efac;opacity:0;animation:reveal .35s ease {finish_delay:.2f}s forwards}}@keyframes reveal{{to{{opacity:1;transform:none}}}}@media(max-width:620px){{.wb{{padding:16px 8px;border-radius:18px}}.pairs{{grid-template-columns:1fr;gap:8px}}.pair b{{font-size:18px;overflow-wrap:anywhere;word-break:break-word}}.title{{font-size:22px}}}}</style>{FIT_SCRIPT}""",height=340,scrolling=True)

def render_double7_combined_draw(pairs: list[dict], candidates: list[dict], selected_lucky: dict):
    sel_id=(selected_lucky or {}).get("player_id")
    pair_cards=[]
    for i,p in enumerate(pairs):
        pair_cards.append(f"<div class='pair' style='--d:{0.9+i*4.5:.2f}s'><span>WINNERS • M{int(p.get('match_no') or 0)}</span><b>{html.escape(str(p.get('home_name') or '?'))}</b><i>VS</i><b>{html.escape(str(p.get('away_name') or '?'))}</b></div>")
    lucky_cards=[]
    for i,c in enumerate(candidates):
        chosen=str(c.get("player_id"))==str(sel_id)
        lucky_cards.append(f"<div class='loser {'win' if chosen else ''}' style='--d:{0.9+(len(pairs)+i)*4.5:.2f}s'><span>PRZEGRANY M{int(c.get('match_no') or 0)}</span><b>{html.escape(str(c.get('name') or '?'))}</b><em>{'🍀 SZCZĘŚLIWY LOS' if chosen else 'GRA DALEJ'}</em></div>")
    total_steps=len(pairs)+len(candidates)
    finish_delay=0.9+max(total_steps-1,0)*4.5+1.0
    components.html(f"""<div class='combo'><div class='eye'>LOSOWANIE DOUBLE ELIMINATION</div><div class='title'>Winners + Losers</div><div class='sub'>Jedno losowanie ustala pary Winners Bracket i Szczęśliwy los w Losers Bracket.</div><div class='label'>WINNERS BRACKET</div><div class='pairs'>{''.join(pair_cards)}</div><div class='label lucky'>LOSERS BRACKET • SZCZĘŚLIWY LOS</div><div class='losers'>{''.join(lucky_cards)}</div><div class='foot'>Losowanie zakończone. Drabinka gotowa.</div></div><style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.combo{{max-width:850px;margin:auto;padding:22px;border-radius:24px;background:radial-gradient(circle at 50% 0,#203d5c,#111a2d 45%,#0b1220);border:1px solid rgba(148,163,184,.22);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.18em;color:#7dd3fc}}.title{{font-size:27px;font-weight:1000;margin:5px 0}}.sub{{color:#94a3b8;font-size:14px;margin-bottom:16px}}.label{{font-size:11px;font-weight:950;letter-spacing:.14em;color:#7dd3fc;margin:8px 0}}.label.lucky{{color:#fde68a;margin-top:17px}}.pairs{{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}}.pair{{padding:15px 10px;border-radius:17px;background:#111c31;border:1px solid #334155;display:grid;gap:3px;opacity:0;transform:translateY(8px);animation:reveal .38s ease var(--d) forwards}}.pair span,.loser span{{font-size:10px;letter-spacing:.1em;color:#94a3b8;font-weight:900}}.pair b,.loser b{{font-size:18px}}.pair i{{font-style:normal;color:#64748b;font-size:11px;font-weight:900}}.losers{{display:grid;grid-template-columns:repeat(3,1fr);gap:9px}}.loser{{padding:13px 8px;border-radius:16px;background:#171827;border:1px solid #334155;display:flex;flex-direction:column;gap:4px;opacity:0;transform:translateY(8px);animation:reveal .35s ease var(--d) forwards}}.loser em{{font-style:normal;font-size:10px;color:#cbd5e1;font-weight:950}}.loser.win{{border-color:#fbbf24;background:#422006;box-shadow:0 0 0 1px rgba(251,191,36,.2)}}.loser.win em{{color:#fde68a}}.foot{{margin-top:14px;color:#86efac;opacity:0;animation:reveal .35s ease {finish_delay:.2f}s forwards}}@keyframes reveal{{to{{opacity:1;transform:none}}}}@media(max-width:620px){{.combo{{padding:15px 8px;border-radius:18px}}.pairs{{grid-template-columns:1fr}}.losers{{grid-template-columns:1fr;gap:7px}}.pair,.loser{{padding:11px 7px}}.pair b,.loser b{{font-size:17px;overflow-wrap:anywhere;word-break:break-word}}.title{{font-size:22px}}}}</style>{FIT_SCRIPT}""",height=575,scrolling=True)


def render_double7_lb_bye(candidates: list[dict], selected: dict):
    sel_id=(selected or {}).get("player_id")
    cards=[]
    for i,c in enumerate(candidates):
        chosen=str(c.get("player_id"))==str(sel_id)
        cards.append(f"<div class='loser {'win' if chosen else ''}' style='--d:{0.9+i*4.5:.2f}s'><span>PRZEGRANY M{int(c.get('match_no') or 0)}</span><b>{html.escape(str(c.get('name') or '?'))}</b><em>{'🍀 SZCZĘŚLIWY LOS' if chosen else '💀 GRA DALEJ'}</em></div>")
    finish_delay=0.9+max(len(candidates)-1,0)*4.5+1.0
    components.html(f"""<div class='mid'><div class='eye'>LOSERS BRACKET LOTTERY</div><div class='title'>Trzy porażki. Tylko jedna nagroda.</div><div class='sub'>Losujemy szczęście w nieszczęściu.</div><div class='grid'>{''.join(cards)}</div><div class='j'>Przegrał mecz, wygrał losowanie. Bilans się zgadza.</div></div><style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.mid{{max-width:820px;margin:auto;padding:24px;border-radius:24px;background:radial-gradient(circle at 50% 0,#3b1d48,#151326 44%,#0b1220);border:1px solid rgba(148,163,184,.22);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.18em;color:#f0abfc}}.title{{font-size:23px;font-weight:950;margin:5px 0}}.sub{{color:#94a3b8}}.grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:20px}}.loser{{display:flex;flex-direction:column;gap:5px;padding:18px 10px;border-radius:18px;background:#171827;border:1px solid #334155;opacity:0;transform:translateY(8px);animation:reveal .4s ease var(--d) forwards}}.loser span{{font-size:10px;letter-spacing:.11em;color:#94a3b8;font-weight:900}}.loser b{{font-size:20px}}.loser em{{font-style:normal;font-size:12px;color:#fda4af;font-weight:900;opacity:0;animation:show .25s ease {finish_delay:.2f}s forwards}}.loser.win{{border-color:#fbbf24;box-shadow:0 0 0 1px rgba(251,191,36,.25);animation:reveal .4s ease var(--d) forwards, winner .45s ease {finish_delay:.2f}s forwards}}.loser.win em{{color:#fde68a}}@keyframes reveal{{to{{opacity:1;transform:none}}}}@keyframes winner{{to{{background:#422006;transform:scale(1.04)}}}}@keyframes show{{to{{opacity:1}}}}.j{{margin-top:15px;color:#cbd5e1;opacity:0;animation:show .3s ease {finish_delay+0.4:.2f}s forwards}}@media(max-width:620px){{.mid{{padding:16px 8px;border-radius:18px}}.grid{{grid-template-columns:1fr;gap:8px}}.loser{{padding:13px 8px}}.loser b{{font-size:18px;overflow-wrap:anywhere}}}}</style>{FIT_SCRIPT}""",height=410,scrolling=True)


def render_playoff_reveal(format_key: str, pairs: list[dict], direct: list[dict] | None = None):
    direct=direct or []
    direct_html=""
    if direct:
        d="".join(f"<div class='bye'><span>GRUPA {html.escape(str(x.get('group')))}</span><b>{html.escape(str(x.get('name') or '?'))}</b><em>🎟️ PROSTO DO PÓŁFINAŁU</em></div>" for x in direct)
        direct_html=f"<div class='direct'>{d}</div>"
    cards=[]
    for i,p in enumerate(pairs):
        stage={"SF":"PÓŁFINAŁ","BARRAGE":"BARAŻ"}.get(p.get("stage"),"ĆWIERĆFINAŁ")
        cards.append(f"<div class='pair' style='--d:{1.0+i*4.5:.2f}s'><span>{stage} • M{int(p.get('match_no') or 0)}</span><b>{html.escape(str(p.get('home_name') or '?'))}</b><i>VS</i><b>{html.escape(str(p.get('away_name') or '?'))}</b></div>")
    finish_delay=1.0+max(len(pairs)-1,0)*4.5+1.0
    headline="FAZA PUCHAROWA" if format_key!="groups6" else "PÓŁFINAŁY"
    components.html(f"""<div class='po'><div class='eye'>FAZA GRUPOWA ZAKOŃCZONA</div><div class='title'>{headline}</div>{direct_html}<div class='pairs'>{''.join(cards)}</div><div class='foot'>VAR przeliczył tabelę. Reklamacji brak.</div></div><style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.po{{max-width:850px;margin:auto;padding:24px;border-radius:24px;background:radial-gradient(circle at 50% 0,#163b46,#101d32 45%,#0b1220);border:1px solid rgba(148,163,184,.22);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.18em;color:#67e8f9}}.title{{font-size:27px;font-weight:1000;margin:5px 0 16px}}.direct{{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-bottom:12px}}.bye{{padding:14px;border-radius:16px;background:#052e2b;border:1px solid #10b981;display:flex;flex-direction:column}}.bye span{{font-size:10px;color:#6ee7b7;font-weight:900}}.bye b{{font-size:18px}}.bye em{{font-style:normal;font-size:10px;color:#a7f3d0;font-weight:900}}.pairs{{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}}.pair{{padding:17px 12px;border-radius:18px;background:#111c31;border:1px solid #334155;display:grid;gap:4px;opacity:0;transform:translateY(8px);animation:reveal .42s ease var(--d) forwards}}.pair span{{font-size:10px;letter-spacing:.1em;color:#94a3b8;font-weight:900}}.pair b{{font-size:18px}}.pair i{{font-style:normal;color:#64748b;font-size:11px;font-weight:900}}.foot{{margin-top:14px;color:#86efac;opacity:0;animation:reveal .35s ease {finish_delay:.2f}s forwards}}@keyframes reveal{{to{{opacity:1;transform:none}}}}@media(max-width:620px){{.po{{padding:16px 8px;border-radius:18px}}.direct,.pairs{{grid-template-columns:1fr;gap:8px}}.pair b,.bye b{{overflow-wrap:anywhere;word-break:break-word}}.title{{font-size:22px}}}}</style>{FIT_SCRIPT}""",height=430 if direct else 330,scrolling=True)


def render_synced_setup_tv(tid: str, api_url: str, compact: bool = False):
    """Browser-side TV view for pre-tournament draws controlled from the phone.

    JavaScript polls the lightweight API feed directly.  This avoids Streamlit's
    multi-second rerun cadence and keeps a queue of draw events, so rapid phone actions
    are animated one by one instead of collapsing into the final state.
    """
    import json as _json
    feed_url=f"{str(api_url).rstrip('/')}/api/v1/tv/feed/{tid}"
    url_js=_json.dumps(feed_url)
    compact_class=" compact" if compact else ""
    iframe_height=600 if compact else 680
    _club_names=["Real Madryt","PSG","Bayern Monachium","FC Barcelona","Arsenal","Manchester City","Liverpool","Atletico","Inter","Man United","BVB","Tottenham","AC Milan","Bayer Leverkusen"]
    _flag_names=["Hiszpania","Anglia","Brazylia","Niemcy","Portugalia","Włochy","Argentyna","Holandia","Belgia","Chorwacja","Dania","Maroko","Turcja","Szwajcaria"]
    club_visual_js=_json.dumps({x.casefold():team_logo_data_uri(x) for x in _club_names if team_logo_data_uri(x)},ensure_ascii=False)
    flag_visual_js=_json.dumps({x.casefold():team_flag_data_uri(x) for x in _flag_names if team_flag_data_uri(x)},ensure_ascii=False)
    components.html(f"""
    <div id="tvroot" class="tvroot{compact_class}">
      <div class="top"><div><div class="eyebrow">FIFA NIGHT • TV SYNC</div><div id="headline" class="headline">Łączę ekran z losowaniem…</div></div><div class="live"><i></i> TELEFON STERUJE</div></div>
      <div id="stage" class="stage"><div class="loader"></div><div class="muted">Czekam na stan turnieju.</div></div>
      <div class="foot">Losowania są kolejkowane — ekran nie pomija szybkich akcji z telefonu.</div>
    </div>
    <style>
    html,body{{margin:0;background:transparent;font-family:Inter,Segoe UI,system-ui;color:#f8fafc}}*{{box-sizing:border-box}}
    .tvroot{{width:100%;max-width:none;margin:0 auto;padding:28px 34px 22px;border-radius:26px;background:radial-gradient(circle at 50% 0,#173853 0,#0f1d31 43%,#091321 100%);border:1px solid rgba(148,163,184,.22);min-height:590px;box-shadow:0 18px 55px rgba(2,8,23,.25)}}
.tvroot.compact{{padding:14px 20px 12px;border-radius:22px;min-height:500px}}.tvroot.compact .top{{margin-bottom:8px}}.tvroot.compact .headline{{font-size:clamp(22px,3vw,32px)}}.tvroot.compact .stage{{min-height:400px}}.tvroot.compact .wheelWrap{{grid-template-columns:minmax(460px,600px) minmax(330px,1fr);gap:32px}}.tvroot.compact .wheelBox{{width:min(38vw,540px)}}.tvroot.compact .foot{{margin-top:2px;font-size:10px}}
    .top{{display:flex;justify-content:space-between;gap:18px;align-items:center;margin-bottom:18px}}.eyebrow{{font-size:11px;letter-spacing:.18em;font-weight:950;color:#7dd3fc}}.headline{{font-size:clamp(25px,4vw,38px);font-weight:1000;margin-top:3px}}
    .live{{font-size:11px;font-weight:950;letter-spacing:.08em;color:#86efac;background:#062c25;border:1px solid #145c48;border-radius:999px;padding:8px 12px;white-space:nowrap}}.live i{{display:inline-block;width:8px;height:8px;border-radius:50%;background:#34d399;margin-right:6px;box-shadow:0 0 0 4px rgba(52,211,153,.12)}}
    .stage{{min-height:450px;display:grid;place-items:center}}.muted{{color:#94a3b8}}.foot{{text-align:center;color:#64748b;font-size:12px;margin-top:8px}}
    .grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;width:100%}}.card{{padding:17px;border-radius:18px;background:#101c31;border:1px solid #2a4059}}.card b{{font-size:20px}}.card small{{display:block;color:#94a3b8;font-weight:850;letter-spacing:.08em;margin-bottom:4px}}
    .order{{width:min(720px,100%);display:grid;gap:8px}}.row{{padding:13px 16px;border-radius:15px;background:#101c31;border:1px solid #2a4059;display:flex;align-items:center;gap:14px;opacity:0;transform:translateY(9px);animation:reveal .42s ease var(--d) forwards}}.num{{width:34px;height:34px;border-radius:999px;background:#18324b;color:#7dd3fc;display:grid;place-items:center;font-weight:950}}.row b{{font-size:21px}}
    .wheelWrap{{width:100%;display:grid;grid-template-columns:minmax(560px,760px) minmax(420px,1fr);gap:68px;align-items:center;justify-content:center}}.wheelBox{{position:relative;width:min(46vw,720px);aspect-ratio:1;margin:auto}}.wheel{{position:absolute;inset:12px;border-radius:50%;border:8px solid #e8f1fa;box-shadow:0 20px 30px rgba(0,0,0,.35);transform:rotate(0deg)}}.wheel.spin{{animation:spin 10s cubic-bezier(.08,.72,.10,1) forwards}}.pointer{{position:absolute;z-index:5;top:-2px;left:50%;transform:translateX(-50%);width:0;height:0;border-left:18px solid transparent;border-right:18px solid transparent;border-top:36px solid #f8fafc;filter:drop-shadow(0 3px 3px rgba(0,0,0,.4))}}.hub{{position:absolute;z-index:4;left:50%;top:50%;transform:translate(-50%,-50%);width:84px;height:84px;border-radius:50%;background:#081421;border:7px solid #f8fafc;display:grid;place-items:center;font-weight:1000;font-size:22px}}.wlabel{{position:absolute;left:50%;top:50%;width:116px;margin-left:-58px;text-align:center;font-size:12px;font-weight:1000;color:white;text-shadow:0 2px 3px #000;transform-origin:50% 50%}}
    .result{{text-align:left}}.result .who{{color:#94a3b8;font-size:15px}}.result .name{{font-size:30px;font-weight:1000;margin:4px 0 8px}}.result .finalTeam{{opacity:0;transform:translateY(8px);animation:reveal .4s ease 10.05s forwards}}.result .team{{font-size:clamp(26px,4vw,42px);font-weight:1000;color:#86efac}}.result .idleTeam{{font-size:16px;color:#94a3b8;opacity:1;transform:none;animation:none}}.chips{{display:flex;flex-wrap:wrap;gap:7px;margin-top:15px}}.chip{{padding:5px 8px;border-radius:999px;background:#14283e;color:#a8bed3;font-size:10px;font-weight:850}}
    .drawGrid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;width:100%}}.drawItem{{padding:15px;border-radius:17px;background:#101c31;border:1px solid #334155;opacity:0;transform:translateY(8px);animation:reveal .4s ease var(--d) forwards}}.drawItem span{{display:block;color:#7dd3fc;font-size:11px;font-weight:950;letter-spacing:.1em}}.drawItem b{{font-size:20px}}
    .matchDrawGrid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px;width:100%}}.matchDraw{{padding:15px;border-radius:19px;background:#101c31;border:1px solid #334155;text-align:left}}.matchDraw.playin{{border-color:#b7791f;background:linear-gradient(145deg,#31230d,#151b29)}}.matchBadge{{display:inline-block;margin-bottom:10px;padding:5px 9px;border-radius:999px;background:#17283c;color:#9fdcf6;font-size:11px;font-weight:1000;letter-spacing:.08em}}.playin .matchBadge{{background:#4a3008;color:#fde68a}}.matchDuel{{display:grid;grid-template-columns:minmax(0,1fr) 42px minmax(0,1fr);gap:8px;align-items:stretch}}.drawSide{{min-height:76px;padding:12px 10px;border-radius:15px;background:#14243a;border:1px solid rgba(148,163,184,.2);display:flex;flex-direction:column;justify-content:center;text-align:center}}.drawSide.player{{opacity:0;transform:translateY(8px);animation:reveal .42s ease var(--d) forwards}}.drawSide.ref{{background:#0d1726;border-style:dashed}}.drawSide small{{color:#64748b;font-size:9px;font-weight:950;letter-spacing:.1em}}.drawSide b{{font-size:20px;overflow-wrap:anywhere}}.drawSide.ref b{{font-size:16px;color:#cbd5e1}}.matchVs{{display:grid;place-items:center;color:#64748b;font-size:12px;font-weight:1000}}.byeDraw{{grid-template-columns:minmax(0,1fr) 1fr}}.byeTag{{display:grid;place-items:center;border-radius:15px;background:#26330f;border:1px solid #64791d;color:#d9f99d;font-weight:1000}}
    .specialTitle{{font-size:30px;font-weight:1000;text-align:center;margin-bottom:16px}}.specialGrid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;width:100%}}.pair{{padding:15px;border-radius:18px;background:#151c31;border:1px solid #4a5568;text-align:center}}.pair>small{{display:block;color:#94a3b8;font-weight:900;margin-bottom:9px}}.pairDuel{{display:grid;grid-template-columns:minmax(0,1fr) 38px minmax(0,1fr);gap:7px;align-items:center}}.pairSide{{min-height:68px;padding:10px 8px;border-radius:14px;background:#10263a;border:1px solid #29465e;display:flex;flex-direction:column;justify-content:center}}.pairSide.anim{{opacity:0;transform:translateY(8px);animation:reveal .4s ease var(--d) forwards}}.pairSide em{{font-style:normal;color:#64748b;font-size:9px;font-weight:950;letter-spacing:.1em}}.pairSide b{{font-size:19px;line-height:1.12;overflow-wrap:anywhere}}.pairVs{{color:#64748b;font-size:11px;font-weight:1000}}.lucky{{margin-top:18px;padding:16px 22px;border-radius:18px;border:1px solid #fbbf24;background:#422006;color:#fde68a;font-size:22px;font-weight:1000;text-align:center;opacity:0;animation:reveal .4s ease 4.2s forwards}}
    .bigReveal{{text-align:center;padding:36px 24px;border-radius:24px;background:linear-gradient(145deg,#10293b,#101827);border:1px solid #31536f;min-width:min(720px,100%)}}.bigReveal .icon{{font-size:54px}}.bigReveal h2{{font-size:34px;margin:8px 0}}.bigReveal p{{font-size:22px;color:#86efac;font-weight:900}}
    .loader{{width:45px;height:45px;border-radius:50%;border:4px solid #25405d;border-top-color:#34d399;animation:rot .8s linear infinite;margin:auto auto 12px}}
    @keyframes reveal{{to{{opacity:1;transform:none}}}}@keyframes rot{{to{{transform:rotate(360deg)}}}}@keyframes spin{{to{{transform:rotate(var(--rot))}}}}
    @media(max-width:1250px){{.tvroot.compact .wheelWrap{{grid-template-columns:minmax(400px,520px) minmax(260px,1fr);gap:20px}}.tvroot.compact .wheelBox{{width:min(42vw,480px)}}}}
    @media(max-width:760px){{.tvroot{{padding:16px 12px;min-height:520px}}.top{{align-items:flex-start}}.live{{font-size:9px}}.wheelWrap{{grid-template-columns:1fr;gap:10px}}.result{{text-align:center}}.wheelBox{{width:min(78vw,400px)}}.drawGrid,.matchDrawGrid,.specialGrid,.grid{{grid-template-columns:1fr}}.stage{{min-height:400px}}}}
    </style>
    <script>
    (()=>{{
      const FEED={url_js}; const root=document.getElementById('stage'); const headline=document.getElementById('headline');
      const seen=new Set(); const queue=[]; let initialized=false, playing=false, latest=null, timer=null;
      const esc=s=>String(s??'').replace(/[&<>"']/g,m=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));
      const short=s=>{{s=String(s||'');const wc=s.match(/Dowolna (?:drużyna|reprezentacja)(?: #(\\d+))?/i);if(wc)return wc[1]?`WC ${{wc[1]}}`:'WILD CARD';return s.replace('Manchester City','MAN CITY').replace('Bayern Monachium','BAYERN').replace('FC Barcelona','BARCA').replace('Real Madryt','REAL').slice(0,15).toUpperCase()}};
      const clubVisual={club_visual_js};
      const flagVisual={flag_visual_js};
      const initials=s=>{{const a=String(s||'').replace(/-/g,' ').trim().split(/\s+/).filter(Boolean);return (a.length>1?a.slice(0,3).map(x=>x[0]).join(''):(a[0]||'FC').slice(0,3)).toUpperCase()}};
      const visual=s=>{{const k=String(s||'').trim().toLowerCase();const uri=flagVisual[k]||clubVisual[k];if(uri)return `<img src="${{uri}}" style="width:76px;height:76px;object-fit:contain;filter:drop-shadow(0 4px 7px rgba(0,0,0,.25))">`;return `<div style="width:68px;height:68px;border-radius:50%;display:grid;place-items:center;background:#14263a;border:1px solid #31506b;color:#dbeafe;font-weight:1000">${{initials(s)}}</div>`}};
      function phaseName(p){{return ({{draft_order:'Losowanie kolejności draftu',team_draft:'Draft drużyn',team_draw:'Koło drużyn',structure_draw:'Losowanie struktury'}})[p]||'Przygotowanie FIFA Night'}}
      function wheelMarkup(pool,player,spinning,target,result){{
        pool=pool||[]; const n=Math.max(pool.length,1); const idx=Math.max(0,pool.indexOf(target)); const colors=['#2563EB','#DB2777','#0891B2','#EA580C','#16A34A','#7C3AED','#CA8A04','#DC2626'];
        const parts=pool.length?pool.map((_,i)=>`${{colors[i%colors.length]}} ${{i*360/n}}deg ${{(i+1)*360/n}}deg`).join(','):'#10283b 0deg 360deg';
        const labels=pool.map((x,i)=>{{const a=i*360/n+180/n;return `<span class="wlabel" style="transform:translate(-50%,-50%) rotate(${{a}}deg) translateY(-184px) rotate(${{-a}}deg)">${{esc(short(x))}}</span>`}}).join('');
        const rot=2880+(360-(idx*360/n+180/n)); const spinClass=spinning?' spin':''; const rotStyle=spinning?`;--rot:${{rot}}deg`:'';
        const resultHtml=result?`<div class="finalTeam"><div style="display:flex;justify-content:flex-start;margin:8px 0 2px">${{visual(result)}}</div><div class="team">${{esc(result)}}</div></div>`:'<div class="team idleTeam">Kliknij „Zakręć kołem” na telefonie</div>';
        return `<div class="wheelWrap"><div class="wheelBox">${{spinning?'<div class="pointer"></div>':''}}<div class="wheel${{spinClass}}" style="background:conic-gradient(${{parts}})${{rotStyle}}">${{labels}}</div><div class="hub">FC</div></div><div class="result"><div class="who">${{spinning?'Losujemy dla':'Następny los'}}</div><div class="name">${{esc(player||'—')}}</div>${{resultHtml}}<div class="chips">${{pool.map(x=>`<span class="chip">${{esc(short(x))}}</span>`).join('')}}</div></div></div>`;
      }}
      function idle(feed){{if(playing)return; const t=feed?.tournament||{{}}, ps=feed?.players||[], meta=feed?.meta||{{}}; headline.textContent=phaseName(t.phase); let body='';
        if(t.phase==='team_draw'){{
          const waitingPlayers=ps.filter(p=>!Number(p.team_revealed)); const assignedFallback=waitingPlayers.map(p=>String(p.team||'')).filter(Boolean); const livePool=(meta.remaining_wheel_pool||[]); const waiting=waitingPlayers[0]; const player=waiting?.name||'Losowanie drużyn zakończone';
          body=wheelMarkup(livePool.length?livePool:(assignedFallback.length?assignedFallback:(meta.team_pool||[])),player,false,'','');
        }} else if(!ps.length) body='<div class="muted">Czekam na uczestników…</div>'; else body='<div class="grid">'+ps.map((p,i)=>`<div class="card"><small>${{i+1}}. GRACZ</small><b>${{esc(p.name)}}</b><div class="muted">${{p.team_revealed?esc(p.team||'—'):'oczekuje na losowanie'}}</div></div>`).join('')+'</div>';
        root.innerHTML=body;
      }}
      function finish(ms){{clearTimeout(timer);timer=setTimeout(()=>{{playing=false;idle(latest);playNext()}},ms)}}
      function play(ev){{playing=true; const p=ev.payload||{{}};
        if(ev.kind==='team_wheel'){{
          headline.textContent='🎡 Koło drużyn'; const pool=(p.pool||[]); root.innerHTML=wheelMarkup(pool,p.name,true,p.wheel_team,p.team||p.wheel_team||''); finish(12250); return;
        }}
        if(ev.kind==='team_auto_assign'||ev.kind==='team_auto_wildcard'){{headline.textContent=ev.kind==='team_auto_wildcard'?'🃏 Ostatni przydział':'⚽ Ostatnia drużyna';root.innerHTML=`<div class="bigReveal"><div class="icon">${{ev.kind==='team_auto_wildcard'?'🃏':'⚽'}}</div><h2>${{esc(p.name)}}</h2>${{ev.kind==='team_auto_wildcard'?'':visual(p.team)}}<p>${{esc(ev.kind==='team_auto_wildcard'?'Wild Card — wybór na telefonie':p.team)}}</p></div>`;finish(1800);return}}
        if(ev.kind==='draft_order'){{headline.textContent='🎱 Kto wybiera pierwszy?'; const rows=(p.players||[]).map((x,i)=>`<div class="row" style="--d:${{.9+i*4.5}}s"><span class="num">${{i+1}}</span><b>${{esc(x.name)}}</b></div>`).join(''); root.innerHTML=`<div class="order">${{rows}}</div>`;finish(2300+Math.max((p.players||[]).length-1,0)*4500);return}}
        if(ev.kind==='structure_draw'){{headline.textContent='🎲 Oficjalne losowanie turnieju';const preview=p.preview||[];if(preview.length){{let maxOrder=0;const side=(x,pos)=>{{if(!x)return '';if(x.kind==='player'){{const ord=Number(x.reveal_order||0);maxOrder=Math.max(maxOrder,ord);return `<div class="drawSide player" style="--d:${{1.0+ord*4.5}}s"><small>${{pos===0?'1. LOS':'2. LOS'}}</small><b>${{esc(x.name||'?')}}</b></div>`}}return `<div class="drawSide ref"><small>ZALEŻNOŚĆ</small><b>${{esc(x.name||x.label||'?')}}</b></div>`}};const cards=preview.map(x=>{{const badge=(x.match_no?`M${{x.match_no}} • `:'')+esc(x.stage_label||x.stage||'MECZ');const cls=String(x.stage||'')==='PLAY_IN'?' playin':'';const duel=x.away?`<div class="matchDuel">${{side(x.home,0)}}<div class="matchVs">VS</div>${{side(x.away,1)}}</div>`:`<div class="matchDuel byeDraw">${{side(x.home,0)}}<div class="byeTag">🍀 WOLNY LOS</div></div>`;return `<div class="matchDraw${{cls}}"><div class="matchBadge">${{badge}}</div>${{duel}}</div>`}}).join('');root.innerHTML=`<div class="matchDrawGrid">${{cards}}</div>`;finish(2500+maxOrder*4500);return}}const items=(p.items||[]).map((x,i)=>`<div class="drawItem" style="--d:${{1.0+i*4.5}}s"><span>${{esc(x.slot)}}</span><b>${{esc(x.name)}}</b></div>`).join('');root.innerHTML=`<div class="drawGrid">${{items}}</div>`;finish(2500+Math.max((p.items||[]).length-1,0)*4500);return}}
        if(ev.kind==='draft_pick'||ev.kind==='wildcard_confirm'){{headline.textContent=ev.kind==='draft_pick'?'⚽ Wybór drużyny':'🃏 Wild Card';root.innerHTML=`<div class="bigReveal"><div class="icon">${{ev.kind==='draft_pick'?'⚽':'🃏'}}</div><h2>${{esc(p.name)}}</h2>${{visual(p.team)}}<p>${{esc(p.team)}}</p></div>`;finish(2200);return}}
        if(ev.kind==='special_draw'){{const randomDraw=p.is_random_draw!==false;headline.textContent=randomDraw?'🎲 Losowanie w trakcie turnieju':'🎯 Ustalone pary fazy pucharowej';const pairs=(p.pairs||[]).map((x,i)=>{{const base=.9+i*4.5;const badge=(x.match_no?`M${{x.match_no}}`:(x.key||'PARA'))+(x.stage_label?' • '+x.stage_label:(x.stage?' • '+x.stage:''));const side=(name,pos,delay)=>`<div class="pairSide${{randomDraw?' anim':''}}"${{randomDraw?` style="--d:${{delay}}s"`:''}}><em>${{randomDraw?(pos===0?'1. LOS':'2. LOS'):'PARA'}}</em><b>${{esc(name||'?')}}</b></div>`;return `<div class="pair"><small>${{esc(badge)}}</small><div class="pairDuel">${{side(x.home_name,0,base)}}<div class="pairVs">VS</div>${{side(x.away_name,1,base+2.25)}}</div></div>`}}).join('');let lucky=p.selected_lucky?.name||p.name||'';root.innerHTML=`<div style="width:100%"><div class="specialTitle">${{p.special_kind==='group_playoffs'?'Faza pucharowa • pary z regulaminu':p.special_kind==='double7_combined'?'Winners + Szczęśliwy los':'Losowanie drabinki'}}</div><div class="specialGrid">${{pairs}}</div>${{lucky?`<div class="lucky slowLucky" style="animation-delay:${{1.2+(p.pairs||[]).length*4.5}}s">🍀 ${{esc(lucky)}}</div>`:''}}</div>`;finish(randomDraw?5200+Math.max((p.pairs||[]).length-1,0)*4500+(lucky?2800:0):1800);return}}
        if(ev.kind==='tournament_start'){{headline.textContent='✅ Losowanie zakończone';root.innerHTML='<div class="bigReveal"><div class="icon">🔥</div><h2>DRABINKA GOTOWA</h2><p>Zaczynamy FIFA Night</p></div>';finish(1800);return}}
        if(ev.kind==='stage'){{headline.textContent=esc(p.title||'Kolejny etap');root.innerHTML='<div class="bigReveal"><div class="icon">🎲</div><h2>'+esc(p.title||'Kolejny etap')+'</h2></div>';finish(1500);return}}
        finish(600);
      }}
      function playNext(){{if(playing||!queue.length)return;play(queue.shift())}}
      async function poll(){{try{{const r=await fetch(FEED,{{cache:'no-store'}});if(!r.ok)throw new Error('HTTP '+r.status);const feed=await r.json();latest=feed;const events=feed.events||[];const now=Date.now();
          if(!initialized){{events.forEach(e=>{{const age=now-Date.parse(e.created_at||0);seen.add(e.id);if(age>=0&&age<20000)queue.push(e)}});initialized=true}} else {{events.forEach(e=>{{if(!seen.has(e.id)){{seen.add(e.id);queue.push(e)}}}})}}
          if(!playing&&!queue.length)idle(feed);playNext();
        }}catch(e){{if(!playing){{headline.textContent='Czekam na połączenie…';root.innerHTML='<div><div class="loader"></div><div class="muted">Serwer TV chwilowo nie odpowiada. Próba ponownie za moment.</div></div>'}}}}}}
      poll();setInterval(poll,500);
    }})();
    </script>
    """,height=iframe_height,scrolling=False)



def render_tiebreak_draw(state: dict):
    """TV renderer for a standings/qualification lot after all sporting criteria tie."""
    candidates=list(state.get("candidates") or [])
    selected=list(state.get("selected_order") or [])
    title=html.escape(str(state.get("title") or "Losowanie rozstrzygające"))
    subtitle=html.escape(str(state.get("subtitle") or "Wszystkie kryteria są identyczne. O kolejności decyduje losowanie."))
    pool="".join(f"<span>{html.escape(str(x.get('name') or '?'))}</span>" for x in candidates)
    cards=[]
    for i,x in enumerate(selected):
        delay=.9+i*2.2
        cards.append(
            f"<div class='tbcard' style='--d:{delay:.2f}s'><small>{i+1}. LOS</small>"
            f"<b>{html.escape(str(x.get('name') or '?'))}</b></div>"
        )
    finish=.9+max(len(cards)-1,0)*2.2+1.0
    components.html(f"""<div class='tb'><div class='eye'>FIFA NIGHT • LOSOWANIE ROZSTRZYGAJĄCE</div><div class='title'>{title}</div><div class='sub'>{subtitle}</div><div class='pool'><small>KANDYDACI</small><div>{pool}</div></div><div class='grid'>{''.join(cards)}</div><div class='foot'>✅ Kolejność wylosowana — zatwierdź na telefonie.</div></div>
    <style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.tb{{max-width:1100px;margin:3px auto;padding:26px;border-radius:26px;background:radial-gradient(circle at 50% 0,#4b2a0d,#1a1b29 44%,#0b1220);border:1px solid rgba(251,191,36,.28);color:#f8fafc;text-align:center}}.eye{{font-size:11px;font-weight:950;letter-spacing:.18em;color:#fbbf24}}.title{{font-size:31px;font-weight:1000;margin:6px 0 3px}}.sub{{color:#cbd5e1;font-size:14px;max-width:850px;margin:0 auto 16px}}.pool{{padding:11px;border:1px dashed #475569;border-radius:16px;background:#101827;margin-bottom:15px}}.pool small{{display:block;color:#94a3b8;font-size:9px;font-weight:1000;letter-spacing:.15em;margin-bottom:8px}}.pool>div{{display:flex;justify-content:center;gap:8px;flex-wrap:wrap}}.pool span{{padding:7px 11px;border-radius:999px;background:#1e293b;font-size:13px;font-weight:850}}.grid{{display:grid;grid-template-columns:repeat({max(2,min(4,len(cards) or 2))},minmax(0,1fr));gap:12px}}.tbcard{{padding:20px 12px;border-radius:18px;background:#3b2a08;border:1px solid #a16207;opacity:0;transform:translateY(10px) scale(.97);animation:show .45s cubic-bezier(.16,.86,.2,1) var(--d) forwards}}.tbcard small{{display:block;color:#fde68a;font-size:10px;font-weight:1000;letter-spacing:.12em;margin-bottom:6px}}.tbcard b{{font-size:22px;overflow-wrap:anywhere}}.foot{{margin-top:15px;color:#86efac;font-weight:850;opacity:0;animation:show .35s ease {finish:.2f}s forwards}}@keyframes show{{to{{opacity:1;transform:none}}}}@media(max-width:760px){{.tb{{padding:16px 9px}}.grid{{grid-template-columns:1fr 1fr}}.title{{font-size:23px}}.tbcard b{{font-size:18px}}}}</style>{FIT_SCRIPT}""",height=max(430,320+((len(cards)+3)//4)*100),scrolling=True)

def render_visible_pair_draw(state: dict, *, title: str | None = None):
    """Large controller/TV renderer for a genuine in-tournament pairing draw.

    The public result is intentionally revealed in stages: pair 1, pair 2, ...,
    and only then the lucky BYE.  This keeps DE9/DE10 and other dynamic formats
    feeling like an actual draw instead of a raw diagnostic list.
    """
    pairs=list(state.get("pairs") or [])
    random_draw=state.get("is_random_draw") is not False
    stage_map={
        "PLAY_IN":"PLAY-IN","WB":"WINNERS BRACKET","WB_FINAL":"FINAŁ WINNERS",
        "LB":"LOSERS BRACKET","LB_BRIDGE":"LOSERS BRACKET • BRIDGE","LB_FINAL":"FINAŁ LOSERS BRACKET",
        "SF":"PÓŁFINAŁ","QF":"ĆWIERĆFINAŁ","BARRAGE":"BARAŻ","FINAL":"WIELKI FINAŁ",
        "SWISS_R2":"SWISS • RUNDA 2","SWISS_R3":"SWISS • RUNDA 3",
    }
    cards=[]
    for i,p in enumerate(pairs):
        base=.8+i*4.5
        no=p.get("match_no")
        stage=str(p.get("stage") or "")
        label=str(p.get("stage_label") or stage_map.get(stage) or stage or "MECZ")
        badge=(f"M{int(no)} • " if no else "")+label
        playin=" playin" if stage=="PLAY_IN" else ""
        def side(name, pos, delay):
            label2=("1. LOS" if pos==0 else "2. LOS") if random_draw else "PARA"
            anim=" anim" if random_draw else ""
            style=f" style='--d:{delay:.2f}s'" if random_draw else ""
            return f"<div class='vside{anim}'{style}><span>{label2}</span><b>{html.escape(str(name or '?'))}</b></div>"
        cards.append(
            f"<div class='vpair{playin}'><div class='vbadge'>{html.escape(badge)}</div>"
            f"<div class='vduel'>{side(p.get('home_name'),0,base)}<div class='vvs'>VS</div>{side(p.get('away_name'),1,base+2.25)}</div></div>"
        )

    bye_html=""
    candidates=list(state.get("bye_candidates") or [])
    bye_pid=state.get("bye_player_id")
    finish_pairs=.8+max(len(pairs)-1,0)*4.5+(2.7 if pairs else .8)
    if candidates:
        chips="".join(f"<span>{html.escape(str(x.get('name') or '?'))}</span>" for x in candidates)
        bye_html+=f"<div class='vpool'><small>KANDYDACI DO SZCZĘŚLIWEGO LOSU</small><div>{chips}</div></div>"
    if bye_pid:
        cand=next((x for x in candidates if str(x.get("player_id"))==str(bye_pid)),{})
        bye_name=html.escape(str(cand.get("name") or "?"))
        bye_html+=f"<div class='vbye' style='--bd:{finish_pairs+0.35:.2f}s'>🍀 SZCZĘŚLIWY LOS / BYE • <b>{bye_name}</b></div>"

    heading=title or ("Losowanie drabinki" if random_draw else "Ustalone pary")
    sub=("Najpierw odkrywamy pary. Jeśli format ma BYE, Szczęśliwy Los pojawi się na końcu."
         if random_draw else "Pary wynikają z regulaminu formatu — to reveal, nie losowanie.")
    finish=finish_pairs+(1.3 if bye_pid else 0)
    components.html(f"""<div class='visibleDraw'><div class='veye'>{'OFICJALNE LOSOWANIE' if random_draw else 'OFICJALNE ZESTAWIENIE'}</div><div class='vtitle'>{html.escape(heading)}</div><div class='vsub'>{html.escape(sub)}</div><div class='vgrid'>{''.join(cards)}</div>{bye_html}<div class='vfoot'>✅ {'Losowanie zakończone.' if random_draw else 'Pary potwierdzone.'}</div></div>
    <style>html,body{{margin:0;background:transparent;font-family:Inter,system-ui}}*{{box-sizing:border-box}}.visibleDraw{{max-width:1080px;margin:3px auto;padding:24px;border-radius:26px;background:radial-gradient(circle at 50% 0,#1a3f5c,#101d32 43%,#0b1220);border:1px solid rgba(148,163,184,.24);color:#f8fafc;text-align:center}}.veye{{font-size:11px;font-weight:950;letter-spacing:.2em;color:#7dd3fc}}.vtitle{{font-size:29px;font-weight:1000;margin:5px 0 2px}}.vsub{{color:#94a3b8;font-size:13px;margin-bottom:16px}}.vgrid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}}.vpair{{padding:16px;border-radius:20px;background:#101c31;border:1px solid #334155;text-align:left;box-shadow:0 10px 25px rgba(0,0,0,.16)}}.vpair.playin{{background:linear-gradient(145deg,#35250d,#151b29);border-color:#b7791f}}.vbadge{{display:inline-block;margin-bottom:10px;padding:5px 10px;border-radius:999px;background:#17283c;color:#a5def7;font-size:11px;font-weight:1000;letter-spacing:.08em}}.playin .vbadge{{background:#503609;color:#fde68a}}.vduel{{display:grid;grid-template-columns:minmax(0,1fr) 42px minmax(0,1fr);align-items:stretch;gap:8px}}.vside{{min-height:82px;padding:12px 10px;border-radius:15px;background:#14243a;border:1px solid rgba(148,163,184,.2);display:flex;flex-direction:column;justify-content:center;text-align:center}}.vside span{{font-size:9px;font-weight:1000;letter-spacing:.13em;color:#64748b}}.vside b{{font-size:21px;line-height:1.12;overflow-wrap:anywhere}}.vside.anim{{opacity:0;transform:translateY(9px) scale(.98);animation:vreveal .42s ease var(--d) forwards}}.vvs{{display:grid;place-items:center;font-size:12px;color:#64748b;font-weight:1000}}.vpool{{margin:16px auto 0;max-width:880px;padding:11px 12px;border-radius:16px;background:#0d1726;border:1px dashed #334155}}.vpool small{{display:block;margin-bottom:8px;color:#94a3b8;font-size:9px;font-weight:1000;letter-spacing:.14em}}.vpool>div{{display:flex;gap:7px;flex-wrap:wrap;justify-content:center}}.vpool span{{padding:6px 10px;border-radius:999px;background:#17283c;color:#cbd5e1;font-size:12px;font-weight:850}}.vbye{{margin:12px auto 0;max-width:560px;padding:14px;border-radius:16px;background:#3b2b08;border:1px solid #a16207;color:#fde68a;font-size:18px;opacity:0;transform:scale(.94);animation:vbye .48s cubic-bezier(.16,.86,.2,1) var(--bd) forwards;box-shadow:0 0 0 1px rgba(251,191,36,.08)}}.vfoot{{margin-top:15px;color:#86efac;font-size:13px;font-weight:850;opacity:0;animation:vreveal .35s ease {finish:.2f}s forwards}}@keyframes vreveal{{to{{opacity:1;transform:none}}}}@keyframes vbye{{70%{{opacity:1;transform:scale(1.045);box-shadow:0 0 36px rgba(251,191,36,.22)}}100%{{opacity:1;transform:none;box-shadow:0 0 0 1px rgba(251,191,36,.08)}}}}@media(max-width:760px){{.visibleDraw{{padding:16px 9px}}.vgrid{{grid-template-columns:1fr;gap:9px}}.vtitle{{font-size:23px}}.vside b{{font-size:18px}}}}</style>{FIT_SCRIPT}""",height=max(470,265+((len(cards)+1)//2)*130+(105 if candidates else 0)+(55 if bye_pid else 0)),scrolling=True)


def render_awards_gala_tv(initial_status: dict, api_url: str, year: int):
    """Fullscreen-style FIFA Night Awards TV surface.

    The iframe polls the public Gala GET endpoint itself, so phone-triggered state
    changes appear smoothly without forcing a Streamlit rerun every second.
    """
    import json
    payload=json.dumps(initial_status or {},ensure_ascii=False).replace("</","<\\/")
    endpoint=f"{str(api_url or '').rstrip('/')}/api/v1/gala/{int(year)}"
    ready_endpoint=f"{endpoint}/tv-ready"
    endpoint_json=json.dumps(endpoint,ensure_ascii=False)
    ready_endpoint_json=json.dumps(ready_endpoint,ensure_ascii=False)
    tpl=r"""
<div id="gala-root" class="gala-shell"><div class="loading">FIFA NIGHT AWARDS</div></div>
<style>
html,body{margin:0;background:transparent;font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#f8fafc}
*{box-sizing:border-box}.gala-shell{--gold:#f7c948;--gold2:#fff0a8;position:relative;min-height:760px;overflow:hidden;border-radius:30px;border:1px solid rgba(255,255,255,.10);background:radial-gradient(circle at 50% -8%,rgba(247,201,72,.20),transparent 34%),radial-gradient(circle at 8% 82%,rgba(37,99,235,.18),transparent 32%),linear-gradient(145deg,#050914 0%,#0b1220 47%,#111827 100%);box-shadow:0 28px 90px rgba(0,0,0,.38);padding:44px 54px}
.gala-shell:before{content:"";position:absolute;inset:-2px;background:linear-gradient(115deg,transparent 28%,rgba(255,255,255,.035) 48%,transparent 68%);transform:translateX(-110%);animation:sheen 8s ease-in-out infinite;pointer-events:none}@keyframes sheen{0%,55%{transform:translateX(-110%)}85%,100%{transform:translateX(110%)}}
.topline{position:relative;z-index:2;display:flex;align-items:center;justify-content:space-between;gap:20px;color:#cbd5e1;text-transform:uppercase;letter-spacing:.19em;font-weight:900;font-size:12px}.brand{color:var(--gold2)}.step{padding:8px 13px;border-radius:999px;border:1px solid rgba(247,201,72,.22);background:rgba(247,201,72,.07)}
.stage{position:relative;z-index:2;min-height:650px;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center}.eyebrow{font-size:13px;letter-spacing:.23em;text-transform:uppercase;color:#f7c948;font-weight:950;margin-bottom:16px}.category{font-size:clamp(34px,5vw,68px);font-weight:1000;line-height:1.02;letter-spacing:-.045em;margin:0;max-width:1180px;text-wrap:balance}.quote{max-width:1050px;font-size:clamp(22px,3vw,39px);line-height:1.24;color:#e2e8f0;font-weight:720;margin:28px auto 0;text-wrap:balance}.quote.second{font-size:clamp(18px,2.35vw,31px);color:#fde68a;opacity:0;animation:fadeUp .7s ease 2.6s forwards}@keyframes fadeUp{to{opacity:1;transform:none}}.intro .category{animation:introTitle .75s cubic-bezier(.2,.8,.2,1) both}.intro .quote{animation:introQuote .75s ease .35s both}@keyframes introTitle{from{opacity:0;transform:translateY(18px) scale(.98)}to{opacity:1;transform:none}}@keyframes introQuote{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:none}}
.cinematic-intro{position:relative;isolation:isolate}.cinematic-layer{position:absolute;inset:76px 18px 28px;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;opacity:0;pointer-events:none}.cinematic-fixed{position:absolute;top:92px;left:0;right:0;z-index:3}.cinematic-question{font-size:clamp(54px,8.2vw,118px);font-weight:1000;letter-spacing:-.055em;line-height:.98;text-wrap:balance}.cinematic-bigline{font-size:clamp(42px,6.2vw,88px);font-weight:1000;line-height:1.02;letter-spacing:-.045em}.accent-soft{color:#fde68a;margin-top:18px}.cinematic-final-lines{font-size:clamp(32px,5vw,66px);font-weight:950;line-height:1.18;letter-spacing:-.035em}.cinematic-final-lines strong{display:block;color:var(--gold);font-size:1.12em;margin-top:12px}.cinematic-quote{font-size:clamp(32px,4.9vw,66px)!important;max-width:1180px!important}.player-year-cinematic:after,.match-year-cinematic:after,.late-cinematic:after,.progress-cinematic:after{content:"";position:absolute;inset:0;background:#030712;opacity:0;pointer-events:none;z-index:-1;animation:cinematicDim 9s linear both}@keyframes cinematicDim{0%,30%{opacity:0}39%,43%{opacity:.62}50%,61%{opacity:.16}68%,72%{opacity:.58}80%,100%{opacity:.06}}
.py-beat-1{animation:pyBeat1 9s linear both}.py-beat-2{animation:pyBeat2 9s linear both}.py-beat-3{animation:pyBeat3 9s linear both}@keyframes pyBeat1{0%{opacity:0;transform:translateY(14px)}6%,32%{opacity:1;transform:none}39%,100%{opacity:0;transform:scale(.985)}}@keyframes pyBeat2{0%,39%{opacity:0;transform:scale(.9);filter:blur(7px)}46%,61%{opacity:1;transform:none;filter:none}68%,100%{opacity:0;transform:scale(1.04)}}@keyframes pyBeat3{0%,68%{opacity:0;transform:translateY(18px)}75%,100%{opacity:1;transform:none}}
.match-beat-1{animation:matchBeat1 9s linear both}.match-beat-2{animation:matchBeat2 9s linear both}.match-beat-3{animation:matchBeat3 9s linear both}@keyframes matchBeat1{0%{opacity:0;transform:translateY(14px)}5%,22%{opacity:1;transform:none}28%,100%{opacity:0}}@keyframes matchBeat2{0%,23%{opacity:0;transform:scale(.98)}30%,55%{opacity:1;transform:none}62%,100%{opacity:0;filter:blur(4px)}}@keyframes matchBeat3{0%,60%{opacity:0;transform:scale(.86);filter:blur(8px)}69%,100%{opacity:1;transform:none;filter:none}}
.cinematic-clock{font-size:clamp(92px,15vw,220px);font-weight:1000;letter-spacing:-.075em;font-variant-numeric:tabular-nums;color:#f8fafc;text-shadow:0 0 34px rgba(255,255,255,.08)}.cinematic-clock.danger{color:var(--gold);text-shadow:0 0 46px rgba(247,201,72,.26)}.late-beat-1{animation:lateBeat1 9s linear both}.late-beat-2{animation:lateBeat2 9s linear both}.late-beat-3{animation:lateBeat3 9s linear both}.late-beat-4{animation:lateBeat4 9s linear both}@keyframes lateBeat1{0%{opacity:0;transform:scale(.92)}4%,16%{opacity:1;transform:none}21%,100%{opacity:0;transform:scale(1.04)}}@keyframes lateBeat2{0%,18%{opacity:0;transform:scale(.92)}23%,34%{opacity:1;transform:none}39%,100%{opacity:0;transform:scale(1.04)}}@keyframes lateBeat3{0%,36%{opacity:0;transform:scale(.9)}42%,54%{opacity:1;transform:scale(1.05)}59%,100%{opacity:0;transform:scale(1.12)}}@keyframes lateBeat4{0%,57%{opacity:0;transform:translateY(16px)}65%,100%{opacity:1;transform:none}}
.progress-label{font-size:clamp(28px,4vw,54px);font-weight:1000;letter-spacing:.08em;color:#cbd5e1}.progress-meter{width:min(760px,82vw);height:34px;border-radius:999px;margin-top:28px;background:rgba(148,163,184,.14);border:1px solid rgba(148,163,184,.18);padding:5px;overflow:hidden}.progress-meter span{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,#64748b,#94a3b8)}.progress-meter .low{width:28%}.progress-meter .high{width:86%;background:linear-gradient(90deg,#d6a928,#fde68a);box-shadow:0 0 26px rgba(247,201,72,.28)}.progress-beat-1{animation:progressBeat1 9s linear both}.progress-beat-2{animation:progressBeat2 9s linear both}.progress-beat-3{animation:progressBeat3 9s linear both}@keyframes progressBeat1{0%{opacity:0;transform:translateX(-28px)}5%,31%{opacity:1;transform:none}38%,100%{opacity:0;transform:translateX(-18px)}}@keyframes progressBeat2{0%,34%{opacity:0;transform:translateX(28px)}41%,65%{opacity:1;transform:none}72%,100%{opacity:0;transform:translateX(18px)}}@keyframes progressBeat3{0%,68%{opacity:0;transform:translateY(16px)}76%,100%{opacity:1;transform:none}}
.nominees-title{font-size:clamp(30px,4vw,52px);font-weight:1000;margin:6px 0 26px}.nominee-list{width:min(1120px,96%);display:grid;gap:14px}.nominee{display:grid;grid-template-columns:minmax(280px,.9fr) minmax(320px,1.1fr);gap:24px;align-items:center;text-align:left;padding:20px 26px;border-radius:21px;background:linear-gradient(100deg,rgba(15,23,42,.92),rgba(30,41,59,.72));border:1px solid rgba(148,163,184,.22);box-shadow:0 14px 34px rgba(0,0,0,.18);animation:nomineeIn .55s cubic-bezier(.18,.84,.2,1) both}@keyframes nomineeIn{from{opacity:0;transform:translateY(16px) scale(.985)}to{opacity:1;transform:none}}.nominee-name{font-size:clamp(23px,2.7vw,36px);font-weight:1000;letter-spacing:-.025em;overflow-wrap:anywhere}.nominee-stats{display:flex;flex-wrap:wrap;gap:8px 14px;color:#cbd5e1;font-size:clamp(14px,1.5vw,19px);font-weight:750}.stat-chip{padding:8px 11px;border-radius:12px;background:rgba(148,163,184,.08);border:1px solid rgba(148,163,184,.13)}
.suspense .award-to{font-size:clamp(18px,2vw,27px);letter-spacing:.25em;color:#cbd5e1;font-weight:950;text-transform:uppercase}.suspense .dots{font-size:clamp(52px,9vw,130px);font-weight:1000;color:var(--gold);letter-spacing:.08em;animation:pulse 1.05s ease-in-out infinite}@keyframes pulse{50%{opacity:.42;transform:scale(.985)}}.suspense .line{width:min(520px,70vw);height:2px;background:linear-gradient(90deg,transparent,var(--gold),transparent);margin:30px auto;animation:lineGrow 1.4s ease-in-out infinite alternate}@keyframes lineGrow{from{transform:scaleX(.35);opacity:.35}to{transform:scaleX(1);opacity:1}}
.winner-card{width:min(1180px,97%);padding:34px 42px;border-radius:28px;background:radial-gradient(circle at 50% 0,rgba(247,201,72,.15),transparent 42%),linear-gradient(145deg,rgba(40,31,8,.72),rgba(11,18,32,.92) 46%);border:1px solid rgba(247,201,72,.42);box-shadow:0 25px 80px rgba(0,0,0,.38)}.winner-anim .winner-card{animation:winnerIn 1.05s cubic-bezier(.12,.88,.18,1) both}@keyframes winnerIn{from{opacity:0;transform:scale(.88);filter:blur(8px)}to{opacity:1;transform:none;filter:none}}.winner-label{font-size:13px;letter-spacing:.23em;text-transform:uppercase;color:#fde68a;font-weight:950}.winner-name{font-size:clamp(46px,7vw,92px);font-weight:1000;line-height:.98;letter-spacing:-.055em;margin:12px 0 20px;text-wrap:balance;overflow-wrap:anywhere}.winner-lines{display:flex;flex-wrap:wrap;justify-content:center;gap:10px 12px;max-width:1000px;margin:0 auto}.winner-line{font-size:clamp(15px,1.65vw,21px);font-weight:800;color:#e2e8f0;padding:10px 14px;border-radius:14px;background:rgba(255,255,255,.055);border:1px solid rgba(255,255,255,.085)}.hero-metric{font-size:clamp(31px,4.7vw,62px);font-weight:1000;color:#f7c948;margin:10px 0 22px;letter-spacing:-.035em}.hero-metric.anim{animation:heroPop 1.35s cubic-bezier(.12,.88,.18,1) .55s both}@keyframes heroPop{0%{opacity:0;transform:scale(.78)}70%{opacity:1;transform:scale(1.07)}100%{opacity:1;transform:scale(1)}}.hold-note{margin-top:24px;color:#64748b;font-size:11px;letter-spacing:.17em;text-transform:uppercase}
.goal-counter{font-size:clamp(54px,8vw,110px);font-weight:1000;color:#f7c948;letter-spacing:-.06em;margin:8px 0 18px}.equation{display:flex;justify-content:center;align-items:center;gap:15px;flex-wrap:wrap;font-size:clamp(22px,3.1vw,42px);font-weight:1000;margin:12px 0 24px}.equation.anim span{opacity:0;animation:eqIn .38s ease forwards}.equation.anim span:nth-child(1){animation-delay:.35s}.equation.anim span:nth-child(2){animation-delay:.75s}.equation.anim span:nth-child(3){animation-delay:1.05s}.equation.anim span:nth-child(4){animation-delay:1.45s}.equation.anim span:nth-child(5){animation-delay:1.8s}@keyframes eqIn{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}.equation .result{color:#86efac;font-size:1.25em}.vs-grid{display:grid;grid-template-columns:1fr auto 1fr;gap:26px;align-items:center;width:100%;margin:14px 0 22px}.vs-side{position:relative;padding:22px 18px;border-radius:22px;min-height:150px;display:flex;flex-direction:column;align-items:center;justify-content:center;background:rgba(255,255,255,.025);border:1px solid rgba(255,255,255,.06)}.vs-name{font-size:clamp(31px,4.5vw,61px);font-weight:1000;overflow-wrap:anywhere}.vs-mark{font-size:clamp(22px,2.5vw,34px);font-weight:1000;color:#64748b}.medal{display:inline-block;margin-top:9px;padding:7px 13px;border-radius:999px;font-size:12px;letter-spacing:.12em;font-weight:950}.gold{background:#4a3508;color:#fde68a;border:1px solid #a97c14}.transparent{background:rgba(226,232,240,.07);color:#e2e8f0;border:1px solid rgba(226,232,240,.32)}
.special-vs-card{overflow:hidden;position:relative}.special-vs-card:before,.special-vs-card:after{content:"";position:absolute;top:-20%;bottom:-20%;width:38%;filter:blur(34px);opacity:.14;pointer-events:none}.special-vs-card:before{left:-12%;background:radial-gradient(circle,#94a3b8,transparent 66%)}.special-vs-card:after{right:-12%;background:radial-gradient(circle,#f7c948,transparent 66%)}.special-vs-card .winner-label{margin-bottom:12px}.winner-anim .special-vs-card .vs-side.left{animation:vsLeftIn .85s cubic-bezier(.16,.86,.2,1) .18s both}.winner-anim .special-vs-card .vs-side.right{animation:vsRightIn .85s cubic-bezier(.16,.86,.2,1) .18s both}.winner-anim .special-vs-card .vs-mark{animation:vsMarkIn .6s cubic-bezier(.12,.9,.2,1) 1.0s both}.winner-anim .special-vs-card .medal{animation:medalPop .55s cubic-bezier(.12,.9,.2,1) 1.65s both}.winner-anim .special-vs-card .vs-side.is-winner{animation-name:vsWinnerIn}.winner-hold .special-vs-card .vs-side.is-winner{box-shadow:0 0 0 1px rgba(247,201,72,.24),0 0 38px rgba(247,201,72,.13);border-color:rgba(247,201,72,.38);background:radial-gradient(circle at 50% 0,rgba(247,201,72,.12),rgba(255,255,255,.025) 58%)}
@keyframes vsLeftIn{from{opacity:0;transform:translateX(-90px) scale(.94)}to{opacity:1;transform:none}}@keyframes vsRightIn{from{opacity:0;transform:translateX(90px) scale(.94)}to{opacity:1;transform:none}}@keyframes vsWinnerIn{0%{opacity:0;transform:translateY(28px) scale(.88)}70%{opacity:1;transform:translateY(0) scale(1.055);box-shadow:0 0 0 2px rgba(247,201,72,.38),0 0 54px rgba(247,201,72,.23)}100%{opacity:1;transform:none;box-shadow:0 0 0 1px rgba(247,201,72,.24),0 0 38px rgba(247,201,72,.13)}}@keyframes vsMarkIn{from{opacity:0;transform:scale(2.3) rotate(-8deg);filter:blur(5px)}to{opacity:1;transform:none;filter:none}}@keyframes medalPop{from{opacity:0;transform:translateY(8px) scale(.65)}to{opacity:1;transform:none}}
.match-score{font-size:clamp(48px,7vw,96px);font-weight:1000;color:#f8fafc;letter-spacing:-.055em;line-height:1;margin:2px 0 8px;font-variant-numeric:tabular-nums}.match-pen{font-size:clamp(14px,1.6vw,20px);font-weight:900;color:#fde68a;letter-spacing:.08em;text-transform:uppercase}.winner-anim .match-score{animation:scorePop .72s cubic-bezier(.12,.9,.2,1) 1.08s both}.winner-anim .match-pen{animation:fadeUp .5s ease 1.65s both;opacity:0}@keyframes scorePop{from{opacity:0;transform:scale(1.7);filter:blur(6px)}to{opacity:1;transform:none;filter:none}}
.rivalry-record{font-size:clamp(34px,5.2vw,74px);font-weight:1000;color:#fde68a;letter-spacing:-.04em;line-height:1;margin:2px 0 8px}.winner-anim .rivalry-record{animation:scorePop .72s cubic-bezier(.12,.9,.2,1) 1.08s both}.clock{font-size:clamp(58px,9vw,128px);font-variant-numeric:tabular-nums;font-weight:1000;color:#f7c948;letter-spacing:-.07em;margin:8px 0 20px}.before-after{display:grid;grid-template-columns:1fr auto 1fr;gap:18px;align-items:center;margin:12px auto 24px;max-width:980px}.ba-box{padding:18px 24px;border-radius:18px;background:rgba(255,255,255,.055);border:1px solid rgba(255,255,255,.09)}.before-after.anim .ba-box,.before-after.anim .ba-arrow{opacity:0;animation:baIn .55s ease forwards}.before-after.anim .ba-box:first-child{animation-delay:.35s}.before-after.anim .ba-arrow{animation-delay:1.0s}.before-after.anim .ba-box:last-child{animation-delay:1.45s}@keyframes baIn{from{opacity:0;transform:translateY(12px) scale(.97)}to{opacity:1;transform:none}}.ba-box span{display:block;color:#94a3b8;font-size:12px;text-transform:uppercase;letter-spacing:.12em;font-weight:900}.ba-box b{display:block;font-size:clamp(23px,2.6vw,38px);margin-top:4px}.ba-arrow{font-size:42px;color:#f7c948;font-weight:1000}.idle-title{font-size:clamp(50px,7vw,96px);font-weight:1000;letter-spacing:-.06em;color:#fff}.idle-sub{font-size:clamp(20px,2.5vw,32px);color:#cbd5e1;margin-top:16px}.ready-line{display:flex;gap:10px;flex-wrap:wrap;justify-content:center;margin-top:22px}.ready-chip{padding:8px 12px;border-radius:999px;background:rgba(148,163,184,.08);border:1px solid rgba(148,163,184,.16);color:#cbd5e1;font-size:12px;font-weight:900;letter-spacing:.06em}.ready-chip.ok{background:#083c2d;border-color:#1e7b5c;color:#a7f3d0}.test-badge{display:inline-block;margin-top:18px;padding:8px 12px;border-radius:999px;background:#3f2b0b;border:1px solid #8b6214;color:#fde68a;font-size:12px;font-weight:900;letter-spacing:.11em}.finale .idle-title{color:#f7c948}.finale-mark{font-size:clamp(74px,10vw,140px);line-height:1;margin-bottom:14px;filter:drop-shadow(0 14px 24px rgba(247,201,72,.18))}.loading{display:grid;place-items:center;min-height:700px;color:#fde68a;font-weight:1000;letter-spacing:.2em}
@media(max-width:780px){.gala-shell{padding:26px 16px;min-height:690px;border-radius:20px}.stage{min-height:610px}.nominee{grid-template-columns:1fr;gap:8px;text-align:center;padding:16px}.nominee-stats{justify-content:center}.vs-grid{grid-template-columns:1fr;gap:10px}.before-after{grid-template-columns:1fr;gap:8px}.ba-arrow{transform:rotate(90deg)}}
.recap{position:absolute;inset:0;display:grid;grid-template-rows:auto 1fr auto;gap:14px;padding:clamp(22px,4vw,60px);background:radial-gradient(ellipse at 82% 95%,#103942 0%,transparent 55%),linear-gradient(125deg,#0c1929,#060b15 70%);isolation:isolate}
.recap.alt{background:radial-gradient(ellipse at 10% 110%,#423019 0%,transparent 58%),linear-gradient(125deg,#080e1a,#172034)}
.recap:before,.recap:after{content:'';position:absolute;z-index:-1;width:90vw;height:90vw;top:50%;left:50%;border:1px solid #5ae6c32d;box-shadow:0 0 0 6vw #5ae6c308,0 0 0 12vw #5ae6c307;border-radius:50%;transform:translate(-50%,-50%) scale(.75);animation:orbitR48 7s ease-out both}
.recap:after{width:53vw;height:53vw;border-color:#ffe8b52b;box-shadow:none}
.recap-center{align-self:center;text-align:center;min-width:0;overflow-wrap:anywhere;animation:recapIn .65s cubic-bezier(.18,.7,.24,1) both;text-wrap:balance}
.recap-kicker{color:#65eed2;text-transform:uppercase;font-size:clamp(14px,1.8vw,26px);font-weight:850;letter-spacing:.14em}
.recap-value{margin:22px 0 26px;color:#ffe29c;font-size:clamp(42px,12vw,176px);font-weight:1000;line-height:1;letter-spacing:-.055em;font-variant-numeric:tabular-nums}
.recap-value.long{font-size:clamp(32px,8.6vw,122px)}
.recap-detail{color:#eef6ff;font-size:clamp(18px,2.4vw,36px);line-height:1.32;font-weight:650;max-width:1100px;margin:auto}
.recap-bars{display:flex;gap:7px}.recap-bars i{height:4px;flex:1;background:#ffffff2e;border-radius:4px}.recap-bars .done{background:#ffe29c}.recap-bars .now{background:#65eed2;transform-origin:left;animation:recapProgress 5s linear both}
@keyframes recapIn{from{transform:translateY(25px);opacity:0}to{transform:none;opacity:1}}
@keyframes orbitR48{from{transform:translate(-50%,-50%) scale(.67)}to{transform:translate(-50%,-50%) scale(.84)}}
@keyframes recapProgress{from{transform:scaleX(0)}to{transform:scaleX(1)}}
@media(prefers-reduced-motion:reduce){.recap:before,.recap:after,.recap-center,.recap-bars .now{animation:none}}
</style>
<script>
const ROOT=document.getElementById('gala-root');
const ENDPOINT=__ENDPOINT__;
const READY_ENDPOINT=__READY_ENDPOINT__;
let state=__PAYLOAD__;
let readyAckInFlight=false, readyAckKey='';
const esc=(s)=>String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[m]));
const plainTitle=(s)=>String(s||'').replace(/^\s*[^A-Za-zÀ-ž0-9]+\s*/, '').trim();
function topLine(s){return `<div class="topline"><div class="brand">FIFA NIGHT AWARDS ${esc(s.year)}</div><div class="step">${s.status==='running' ? (Number(s.current_index)+1)+' / '+s.total_categories : 'GALA'}</div></div>`}
function chips(lines){return (lines||[]).map(x=>`<span class="stat-chip">${esc(x)}</span>`).join('')}
function winnerLines(lines){return `<div class="winner-lines">${(lines||[]).map(x=>`<div class="winner-line">${esc(x)}</div>`).join('')}</div>`}
function renderIdle(s){let selected=Number(s.selected_count||0),required=Number(s.required_count||18),missing=(s.missing_selection_details||[]).length,unavailable=(s.unavailable||[]).length;let sub=s.ready?'Laureaci wybrani. Czekamy na rozpoczęcie gali z telefonu.':'Próba techniczna jest dostępna, ale finalna gala nie jest jeszcze kompletna.';let chips=`<div class="ready-line"><span class="ready-chip ${s.ready?'ok':''}">${selected} / ${required} laureatów</span>${unavailable?`<span class="ready-chip">${unavailable} kategorii bez kandydatów</span>`:''}${missing?`<span class="ready-chip">${missing} wyborów do zamknięcia</span>`:''}</div>`;return `${topLine(s)}<div class="stage"><div class="idle-title">FIFA NIGHT<br>AWARDS ${esc(s.year)}</div><div class="idle-sub">${esc(sub)}</div>${chips}${s.test_mode?'<div class="test-badge">TRYB TESTOWY • BRAKI SĄ POMIJANE / UZUPEŁNIANE LIDEREM</div>':''}</div>`}
function renderIntro(s,c){
  const idx=Number(s.current_index)+1,total=s.total_categories,key=String(c.key||'');
  if(key==='player_year')return `${topLine(s)}<div class="stage cinematic-intro player-year-cinematic"><div class="cinematic-layer py-beat-1"><div class="eyebrow">KATEGORIA ${idx} / ${total}</div><h1 class="category">${esc(c.title||'')}</h1><div class="quote">Cały rok pierdolenia, losowań, karnych, comebacków i pretensji do gry sprowadza się do jednego pytania…</div></div><div class="cinematic-layer py-beat-2"><div class="cinematic-question">Kto był najlepszy?</div></div><div class="cinematic-layer py-beat-3"><div class="cinematic-final-lines"><div>Nie za jeden mecz.</div><div>Nie za jeden turniej.</div><strong>Za cały jebany sezon.</strong></div></div></div>`;
  if(key==='match_year')return `${topLine(s)}<div class="stage cinematic-intro match-year-cinematic"><div class="eyebrow cinematic-fixed">${esc(c.title||'')}</div><div class="cinematic-layer match-beat-1"><div class="cinematic-bigline">Były mecze dobre.</div></div><div class="cinematic-layer match-beat-2"><div class="cinematic-bigline">Były mecze dobre.</div><div class="cinematic-bigline accent-soft">Były mecze pojebane.</div></div><div class="cinematic-layer match-beat-3"><div class="cinematic-question">A potem był ten.</div></div></div>`;
  if(key==='late_king')return `${topLine(s)}<div class="stage cinematic-intro late-cinematic"><div class="eyebrow cinematic-fixed">${esc(c.title||'')}</div><div class="cinematic-layer late-beat-1"><div class="cinematic-clock">84:59</div></div><div class="cinematic-layer late-beat-2"><div class="cinematic-clock">88:00</div></div><div class="cinematic-layer late-beat-3"><div class="cinematic-clock danger">90:00</div></div><div class="cinematic-layer late-beat-4"><div class="quote cinematic-quote">Najgorszy moment, żeby przeciwko niemu uwierzyć, że już po meczu.</div></div></div>`;
  if(key==='progress')return `${topLine(s)}<div class="stage cinematic-intro progress-cinematic"><div class="eyebrow cinematic-fixed">${esc(c.title||'')}</div><div class="cinematic-layer progress-beat-1"><div class="progress-label">POCZĄTEK SEZONU</div><div class="progress-meter"><span class="low"></span></div></div><div class="cinematic-layer progress-beat-2"><div class="progress-label">KONIEC SEZONU</div><div class="progress-meter"><span class="high"></span></div></div><div class="cinematic-layer progress-beat-3"><div class="quote cinematic-quote">Na początku sezonu był mięsem armatnim. Potem coś się, kurwa, zmieniło.</div></div></div>`;
  return `${topLine(s)}<div class="stage intro"><div class="eyebrow">KATEGORIA ${idx} / ${total}</div><h1 class="category">${esc(c.title||'')}</h1><div class="quote">${esc(c.opening_text||'')}</div>${c.second_opening_text?`<div class="quote second">${esc(c.second_opening_text)}</div>`:''}</div>`
}
function renderNominees(s,c){let n=(c.nominees||[]).slice(0,Number(s.nominees_revealed||0));return `${topLine(s)}<div class="stage"><div class="eyebrow">NOMINOWANI</div><div class="nominees-title">${esc(c.title||'')}</div><div class="nominee-list">${n.map((x,i)=>{let g=x.gala||{};return `<div class="nominee" style="animation-delay:${i*.05}s"><div class="nominee-name">${esc(g.display_name||x.name||'—')}</div><div class="nominee-stats">${chips(g.teaser_lines||[])}</div></div>`}).join('')}</div></div>`}
function renderSuspense(s,c){return `${topLine(s)}<div class="stage suspense"><div class="eyebrow">${esc(c.title||'')}</div><div class="award-to">FIFA NIGHT AWARD ${esc(s.year)} TRAFIA DO</div><div class="line"></div><div class="dots">…</div></div>`}
function fmtMoney(v){let n=Number(v||0);return n.toLocaleString('pl-PL',{minimumFractionDigits:2,maximumFractionDigits:2})+' zł'}
function goalCounterHtml(g,phase){let vals=(g.special?.values||[]).map(Number);let final=vals.length?vals[vals.length-1]:0;return `<div class="goal-counter" id="goal-counter">${phase==='winner_animation'?'0':final} GOLI</div>`}
function beforeAfterHtml(sp,phase){let f=(v,signed=false)=>{let n=Number(v||0);let out=n.toLocaleString('pl-PL',{minimumFractionDigits:2,maximumFractionDigits:2});return signed&&n>0?'+'+out:out};return `<div class="before-after ${phase==='winner_animation'?'anim':''}"><div class="ba-box"><span>POCZĄTEK</span><b>${f(sp.points_before)} pkt/mecz<br>${f(sp.gd_before,true)} GD/mecz</b></div><div class="ba-arrow">→</div><div class="ba-box"><span>KOŃCÓWKA</span><b>${f(sp.points_after)} pkt/mecz<br>${f(sp.gd_after,true)} GD/mecz</b></div></div>`}
function vsHtml(g,c,key){let sp=g.special||{};let a,b;if(key==='rivalry'){let names=c.participant_names||[];a=names[0]||'?';b=names[1]||'?'}else{a=c.home_name||'?';b=c.away_name||'?'}let win=sp.winner_name||'';let lose=sp.loser_name||'';let badge=(nm)=>nm===win?'<div class="medal gold">GOLD</div>':(nm===lose?'<div class="medal transparent">TRANSPARENT</div>':'');let side=(nm,pos)=>`<div class="vs-side ${pos} ${nm===win?'is-winner':''}"><div class="vs-name">${esc(nm)}</div>${badge(nm)}</div>`;let center='';if(key==='rivalry'){let wa=Number(c.wins_a||0),wb=Number(c.wins_b||0);center=`<div><div class="rivalry-record">${wa} : ${wb}</div><div class="vs-mark">H2H</div></div>`}else{let hs=Number(c.home_score||0),as=Number(c.away_score||0),pens=(c.home_penalties!==null&&c.home_penalties!==undefined&&c.away_penalties!==null&&c.away_penalties!==undefined)?`<div class="match-pen">karne ${esc(c.home_penalties)} : ${esc(c.away_penalties)}</div>`:'';center=`<div><div class="match-score">${hs} : ${as}</div>${pens}<div class="vs-mark">VS</div></div>`}return `<div class="vs-grid">${side(a,'left')}${center}${side(b,'right')}</div>`}
function renderWinner(s,c){let w=c.winner||{name:'—',gala:{}},g=w.gala||{},sp=g.special||{},phase=s.display_phase,cls=phase==='winner_animation'?'winner-anim':'winner-hold';let special='',specialVs=(sp.type==='rivalry_vs'||sp.type==='match_vs');if(sp.type==='goal_progress')special=goalCounterHtml(g,phase);else if(sp.type==='before_after')special=beforeAfterHtml(sp,phase);else if(sp.type==='finance_equation')special=`<div class="equation ${phase==='winner_animation'?'anim':''}"><span>${fmtMoney(sp.won)}</span><span>−</span><span>${fmtMoney(sp.paid)}</span><span>=</span><span class="result">${Number(sp.balance||0)>=0?'+':''}${fmtMoney(sp.balance)}</span></div>`;else if(specialVs)special=vsHtml(g,w,c.key);else if(sp.type==='late_clock')special=`<div class="clock" id="late-clock">${phase==='winner_animation'?'85:00':esc(sp.latest||'90+')}</div>`;else if(sp.type==='player_year')special=`<div class="hero-metric ${phase==='winner_animation'?'anim':''}">${esc(sp.hero_metric||'')}</div>`;let lines=(g.winner_lines||[]);if(specialVs)lines=lines.slice(1);return `${topLine(s)}<div class="stage ${cls}"><div class="winner-card ${specialVs?'special-vs-card':''}"><div class="winner-label">${esc(plainTitle(c.title||''))} • ${esc(s.year)}</div>${specialVs?'':`<div class="winner-name">${esc(g.display_name||w.name||'—')}</div>`}${special}${winnerLines(lines)}<div class="hold-note">${phase==='winner_hold'?'CZEKA NA NASTĘPNĄ KATEGORIĘ':'ODSŁANIAMY LAUREATA'}</div></div></div>`}
function renderFinale(s){let n=Number(s.total_categories||18);return `${topLine(s)}<div class="stage finale"><div class="finale-mark">🏆</div><div class="eyebrow">${s.status==='finished'?'GALA ZAKOŃCZONA':'WSZYSTKIE KATEGORIE ZA NAMI'}</div><div class="idle-title">FIFA NIGHT<br>AWARDS ${esc(s.year)}</div><div class="idle-sub">${n} kategorii. Jeden sezon. Dzięki za ten chaos.</div><div class="quote second" style="animation-delay:.65s">Do zobaczenia na następnym FIFA Night.</div></div>`}
let recapTimer;
function renderWrapped(reel,index=0){
  const slide=reel.slides[index],count=reel.slides.length,last=index===count-1;
  const bars=reel.slides.map((_,i)=>'<i class="'+(i<index||last?'done':i===index?'now':'')+'"></i>').join('');
  ROOT.innerHTML=`<section class="recap ${index%2?'alt':''}">
    <div class="topline"><span class="brand">FIFA NIGHT &nbsp; / &nbsp; SEZON ${esc(reel.season_no)}</span><span class="step">${index+1} / ${count}</span></div>
    <div class="recap-center"><div class="recap-kicker">${esc(slide.kicker)}</div>
      <div class="recap-value ${String(slide.value).length>7?'long':''}">${esc(slide.value)}</div>
      <div class="recap-detail">${esc(slide.detail)}</div></div>
    <div class="recap-bars">${bars}</div></section>`;
  if(!last)recapTimer=setTimeout(()=>renderWrapped(reel,index+1),5000);
}
function render(s){state=s||state;clearTimeout(recapTimer);
if(state.status==='idle'&&state.wrapped?.slides?.length){renderWrapped(state.wrapped);return}
let c=state.current_category||{};let html='';if(state.status==='idle')html=renderIdle(state);else if(state.status==='finale'||state.status==='finished')html=renderFinale(state);else if(state.display_phase==='intro'||state.display_phase==='intro_pending')html=renderIntro(state,c);else if(state.display_phase==='nominees')html=renderNominees(state,c);else if(state.display_phase==='suspense')html=renderSuspense(state,c);else html=renderWinner(state,c);ROOT.innerHTML=html;startSpecialAnimation(state,c);if(state.display_phase==='intro_pending')ackTvReady(state)}
async function ackTvReady(s){let key=[s.year,s.current_index].join('|');if(readyAckInFlight||readyAckKey===key)return;readyAckInFlight=true;let ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),30000);try{let r=await fetch(READY_ENDPOINT+'?current_index='+encodeURIComponent(s.current_index),{method:'POST',cache:'no-store',signal:ctrl.signal});if(r.ok)readyAckKey=key}catch(e){}finally{clearTimeout(timer);readyAckInFlight=false}}
function startSpecialAnimation(s,c){if(s.display_phase!=='winner_animation')return;let w=c.winner||{},g=w.gala||{},sp=g.special||{};if(sp.type==='goal_progress'){let el=document.getElementById('goal-counter');let vals=(sp.values||[]).map(Number);if(!el||!vals.length)return;let i=0;let duration=Math.max(2400,Number(s.timing?.winner_animation_seconds||4)*1000-250);let step=Math.max(90,duration/Math.max(vals.length,1));let timer=setInterval(()=>{if(i>=vals.length){clearInterval(timer);return}el.textContent=vals[i]+' GOLI';i++},step)}else if(sp.type==='late_clock'){let el=document.getElementById('late-clock');if(!el)return;let vals=['85:00','88:00','90:00',String(sp.latest||'90+')],i=0;let timer=setInterval(()=>{i++;if(i>=vals.length){clearInterval(timer);return}el.textContent=vals[i]},850)}}
function visualPhase(s){return s?.display_phase==='intro_pending'?'intro':(s?.display_phase||'')}
async function poll(){
 let delay=2500,ctrl=new AbortController(),timeout=setTimeout(()=>ctrl.abort(),30000);
 try{let r=await fetch(ENDPOINT,{cache:'no-store',signal:ctrl.signal});if(r.ok){let next=await r.json();let sig=[next.status,next.current_index,visualPhase(next),next.nominees_revealed,next.wrapped?.id].join('|');let old=[state.status,state.current_index,visualPhase(state),state.nominees_revealed,state.wrapped?.id].join('|');if(sig!==old)render(next);else{state=next;if(next.display_phase==='intro_pending')ackTvReady(next)}delay=next.status==='running'?500:1500;}}catch(e){}finally{clearTimeout(timeout);setTimeout(poll,delay);}
}
render(state);setTimeout(poll,500);
</script>
"""
    html_doc=tpl.replace("__ENDPOINT__",endpoint_json).replace("__READY_ENDPOINT__",ready_endpoint_json).replace("__PAYLOAD__",payload)
    components.html(html_doc,height=840,scrolling=False)
