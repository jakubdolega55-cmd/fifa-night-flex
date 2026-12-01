# R37 — ELO + Player DNA (2026-12-01)

Base: R36, app/API 1.1.3, Android versionCode 16 (user reported not yet building V16; retain release version). No new main tabs, no Hall of Fame, no draft, no changes to Awards, badge or draw rules.

## ELO
- Stats > Ranking > Classic / ELO on mobile/PWA and Streamlit. Profile includes current/peak/rank/last delta; existing tournament development chart has ELO; recent matches include delta.
- Replayed from the canonical `_official_matches_conn` chronological match stream (played_at, fallback completed_at/created_at; tournament_id and match_no for ties). Includes official 1v1, played active and abandoned events, excludes tests, pending and forfeits. All new players start at 1000 before first official match; players with no official played match do not enter ranking.
- Expected score = 1/(1+10^((opponent-rating)/400)); delta=K*(S-E); S=1/0.5/0 for official win/draw/loss. K=32, K=16 for actual decisive shootout. Equal and opposite deltas; no goal difference or final multipliers. DE uses official player result, as elsewhere in player history. No reset at season close. Full float replay, displayed integer ELO; displayed ties share rank. Peak includes initial 1000. No rating table, migration, writes or manual initialization; corrections/deletions automatically reflected on read. Tournament chart is after the player's final played match of each archived FIFA Night (also reflects earlier 1v1); no fabricated values for unplayed tournaments.
- API: additive `elo_ranking` in GET /api/v1/stats/players; `elo` and `player_dna` in player profile, `elo` in tournament_history and recent match records. No new required client arguments.

## DNA
Fixed 0–100 scales, descriptive heuristic (not an objective skill rating), not AI, not relative to other players. Minimum 5 valid samples per axis, no zero imputation. On-pitch score excludes synthetic DE goal. Summary-based dimensions use only usable_for_awards rows and valid nonnegative values. Discipline uses same-match fouls and recorded Events (derived second yellow red as in existing counters); absent Events never means zero cards. Missing/insufficient values = null; style only when all six axes available. All official played matches, including 1v1, no tests/forfeits. Formulas per observation (clamp 0..100 then average, round for display):
- attack: mean of goals/4*100, xG/4*100, shots/16*100 (clamped individually)
- finishing: mean of goals/shots*200 and 50+25*(goals-xG), clamped individually, shots>0
- defense: mean of 100-20*goals against, 100-20*xGA, clean sheet indicator*100, clamped individually
- discipline: 100-8*fouls-12*yellows-30*reds
- possession: (possession-25)*2, both sides total 99–101
- consistency: 100-20*population standard deviation of on-pitch goal differential; consistency is stability, not strength
- style rules in player_ratings.py; radar displays gaps for missing axes. These are first-pass scales, to calibrate on actual player data if desired.

## Deployment
Deploy API + Streamlit + PWA together; no database reset. R37 is built on R36. Android V16 retained because no V16 APK was built yet per user. If V16 has since been distributed and a store update is needed, bump versionCode before that build. No actual Expo build, full TypeScript typecheck, live Neon or real-device visual testing performed here.

## Validation
Full backend regression: 73/74 passed, including new R37 and R35 profile smoke and mobile API smoke. Existing `public_schedule_next_invariant_smoke.py` fails intermittently with `groups6 missing current`: unmodified R36 recheck 1/3 pass, 2/3 same failure; R37 recheck 0/3 pass. Scheduler code not changed; not claimed resolved. TS/TSX syntax transpilation 16 files, zero diagnostics (not full typecheck); Streamlit charts drawn via harness. See TEST_STATUS.txt.
