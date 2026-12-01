# R38 — Player DNA 2.0 (2026-12-01)

Base R37 / FIFA NIGHT FLEX 1.1.3 / Android versionCode 16. Scope: DNA calculation, labels, style priority, explanations, tests. ELO, tournaments, draw, badges, Awards, Summary parser, and other statistics unchanged. No new tabs, no migrations. All data recalculated from existing official played matches on read; no AI or production writes.

## Fixed scales
The user observed five R37 profiles with low attack/defense, high discipline, and misleading balanced fallback. R38 is a **provisional calibration**, not a fit to real data: no production JSON backup was supplied. Anchors use plausible FIFA match values and are fixed across players and time; no forced ranking from 0 to 100. All scores interpolate linearly between anchors, saturating at end points. See `player_ratings.py` for exact implementation.
- Attack = 40% goals, 35% xG, 25% shots; reference anchors for 65 points are 2.5 goals, 2.2 xG, 9 shots. Same-match trusted Summary required.
- Finishing = 50% aggregate goals/shots, 50% goals/xG ratio; 20% conversion and goals/xG=1 correspond to 65. Add 0.5 to goals and xG totals in ratio to stabilize very small denominators; use same-match data, shots>0.
- Defense = 45% actual goals against, 40% xGA, 15% clean-sheet rate (formerly 1/3). 2.5 goals against and 2.2 xGA correspond to 65 on component scales, clean sheet rate 15% corresponds to 65. No synthetic DE goals.
- Mentality replaces discipline on radar only (discipline statistics unchanged). Pressure categories: actual shootout win/loss; otherwise close matches (on-pitch difference <=1); decisive tournament stages; comeback/lead retention based on complete credited actual-goal timeline only. Each category scores actual result 1/0.5/0 (for actual shootout use win/loss, no synthetic DE advantage). Each match contributes the average of available categories once. Add two neutral observations for sample stabilization; score 20/60/100 at rates 0/0.5/1. No pressure opportunity = no sample. Missing/partial events never invented. On-pitch draw receives half credit for comeback/lead retention even if shootout decided the player result. Stage list excludes ordinary 1v1; close matches and shootouts still count in 1v1.
- Possession: raw 40/50/60% corresponds to 35/60/85 points. Descriptive style axis, not proof of quality. Both sides must sum to 99–101.
- Consistency = 60% stability of goal difference (population stddev), 40% on-pitch result quality; 0/2/5 stddev maps to 100/65/0, 0/0.5/1 result rate to 20/65/100. Stable losses no longer score perfect.
- Five valid matches required independently for each axis. Missing = null, not zero. Style requires all six axes. Existing radar layout preserved; explanatory text below title; expanded help explains rules. `pressure_counts`, `style_reason`, `style_tier`, `version:2` additive profile fields; fourth axis key changes from discipline to mentality. Old mobile UI renders axis labels from payload, but help text outdated until rebuilt.

## Style decision ladder
Tier 1: specific combinations (Ofensywny dominator, Mistrz kontrataku, Twierdza nie do zdobycia, Mentalny wojownik, Ofensywny ryzykant, Nieskuteczny kreator, Defensywny pragmatyk, Kontroler tempa, Nieprzewidywalny rywal).
Tier 2: broader styles (Skuteczny bez piłki, Kliniczny egzekutor, Mistrz kontroli, Ofensywny motor, Defensywny specjalista, Gracz wielkich momentów, Regularny zawodnik, Nieprzewidywalny rywal with broader condition). All conditions required; within first eligible tier, greatest mean threshold surplus wins, then fixed declaration order for exact ties. Counterattack title describes statistical profile, not verified counterattacks.
Tier 3: Zrównoważony taktyk only if all six >=50 and spread <=22; otherwise Styl w trakcie kształtowania. 16 distinct named threshold styles + balanced = 17 named styles, plus fallback state. No artificial balanced label. Partial data = Profil w budowie.

## Tests / limits
- New DNA smoke: monotonic scales, per-axis coverage, goal sequence/pressure, style overlap, all named styles reachable in seeded synthetic score vectors.
- Updated R37 integration smoke: unchanged ELO chronology and zero-sum assertions, API profile, orientation of own goals, missing Events, DE synthetic goal excluded, Streamlit plotting harness. PASS.
- Targeted R35 career, R33 recent matches, R34 Summary, R28 records PASS. Mobile API smoke PASS. TS/TSX syntax transpilation 16/16, crest verification PASS.
- Full suite interrupted by environment time limit after 17 PASS, no failures observed in that partial run. Not claimed full green. R37 already had intermittent `groups6 missing current`; scheduler untouched.
- No production Neon, full TypeScript check, EAS build or device visual test. No production-data calibration. Deploy backend/API and Streamlit/PWA together; use R38 APK package if V16 not yet built/distributed. If V16 already distributed, increment versionCode for store update.
