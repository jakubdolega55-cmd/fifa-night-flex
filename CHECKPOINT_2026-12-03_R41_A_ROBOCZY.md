# R41 — checkpoint roboczy A (2026-12-03)
Baza: pełne R40 (1.1.3, V16). NIE WDRAŻAĆ tego checkpointu — to zapis stanu prac, nie wydanie.

Zakres uzgodniony: pas mistrzowski od pierwszego ukończonego oficjalnego FIFA Night, historia pasa w Awards i profilach; Pogromca faworytów, Gracz w gazie, Król tronu; ELO na kartach meczów; pełne porównanie graczy z DNA; dwumecz 1 vs 1. Bez Underdogs, Quick Cup, Hall of Fame i draftu.

Stan: zmiany backendu, API i interfejsów są w roboczych plikach. Ponownie uruchomiono `python tests/competition_r41_smoke.py` z katalogu projektu. Wynik:
- PASS R41 API: two legs, swapped teams, aggregate penalties, finance, belt, ELO, comparison, undo
- PASS R41 belt chronology, draw, transfer, exclusion of forfeit

Następne krótkie etapy: B — weryfikacja klasyfikacji, ELO, historii i porównania, w tym brak danych; C — kontrola widoków PWA/Streamlit i typów oraz przypadków brzegowych dwumeczu; D — regresja w małych porcjach i finalny zbiorczy patch R40→R41, pełna baza oraz ZIP do budowania APK. Nie potwierdzono jeszcze kompletnej regresji, rzeczywistego UI, Neona ani buildu APK.

Odtworzenie roboczego stanu: nałożyć pliki ZIP na czystą lokalną kopię R40; nie na produkcję. Pliki:
- `app.py`
- `database.py`
- `logic.py`
- `mobile/src/AwardsScreen.tsx`
- `mobile/src/Competition.tsx`
- `mobile/src/FifaScreen.tsx`
- `mobile/src/StatsScreen.tsx`
- `mobile/src/api.ts`
- `mobile/src/types.ts`
- `mobile_api.py`
- `player_ratings.py`
- `rivalry.py`
- `tests/competition_r41_smoke.py`
