# R40 — clean UI + descriptive DNA styles (2026-12-01)

Base R39, app 1.1.3, Android versionCode 16 unchanged. No database migration. No change to numerical DNA formulas, ELO, Awards criteria, badges, gameplay, drawing rules or Summary/Events processing.

## DNA
Added six styles: Pragmatyk bez piłki, Bezradny pod presją, Bezzębny atak, Dziurawa obrona, Pęka pod presją, Nieskuteczny finalizator. The specific low-attack/defense/mentality/consistency style takes precedence over its broader Poszukujący rytmu ancestor. Existing tier/margin ranking otherwise retained. Fallback on full data is Styl mieszany, not a claim that data is missing. Incomplete profiles remain unclassified. Thresholds are common to everyone, not player-specific. Existing scores unchanged; R39 reference and coverage untouched.

R39 screenshot vectors in order attack, finishing, defense, mentality, possession, consistency:
- Kubsi 91,65,82,74,70,73 -> Kompletny zawodnik
- Golbi 70,63,70,60,45,66 -> Pragmatyk bez piłki
- Jaro 65,67,61,66,59,66 -> Zrównoważony taktyk
- Beniu 47,54,67,52,63,55 -> Kontrola bez zagrożenia
- Maks 32,43,42,22,58,33 -> Bezradny pod presją

## UI
Streamlit, mobile/PWA: removed visible DNA style_reason under title; kept machine-readable API field and optional methodology. Removed static match banter and Awards/Classification quips, removed or shortened decorative copy in ranking, records, teams, finances, milestones, match entry, tournament/live/TV and settings. Kept factual counts, warning/empty states, admin safeguards, operational guidance, award criteria and cinematic gala scripts (intentional content). No runtime AI used for the removed DNA descriptions. No wholesale deletion of useful labels.

## Validation
Targeted tests: R38/R39/R40 DNA incl reachability, ELO/profile integration, R35/R33, awards admin/mobile season, gala intros/payload, Streamlit compact TV; API 52/52; Python compilation; TSX syntax transpilation for five changed mobile files. No full regression, full TypeScript typecheck, EAS build, physical device, real production Neon or screenshot replay beyond classification of displayed vectors. Existing intermittent groups6 test not addressed here.
