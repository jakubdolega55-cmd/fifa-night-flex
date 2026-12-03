# R41 — checkpoint roboczy B (2026-12-03)
Baza R40 (1.1.3, V16). Cumulative R41-A+B. NIE WDRAŻAĆ na GitHuba ani do produkcji.

## Zakończony zakres B
- Trzy klasyfikacje: Pogromca faworytów (wygrane z przeciwnikiem >=75 ELO wyższym PRZED meczem), Gracz w gazie (suma ostatnich 10 zmian ELO w obrębie sezonu, wymagane 10), Król tronu (zwycięskie obrony pasa w sezonie). ELO historyczne liczone od początku, bez walkowerów i testów. 13 klasyfikacji, nie zmieniono katalogu 18 Awards. Debiut może być niewyświetlany bez uprawnionych graczy.
- Kandydaci nowych klasyfikacji mają wyłącznie konkretne liczby, nie komentarze AI.
- Podgląd ELO przed meczem z pełnej precyzji, bez fikcyjnego podglądu dla pustych, zakończonych, pominiętych, walkowerowych lub nieprawidłowych par.
- Porównanie API: 68 pozycji, 9 sekcji (Wyniki, ELO, Summary, DNA, Events, Trofea, Finanse, Drużyny, Rywale). Brak danych Summary/Events/DNA pozostaje null; rzeczywiste zero liczników jest zerem. Nie powstaje osobna zakładka H2H.
- Historia pasa: dodane dane poprzedniego/nowego posiadacza, drużyny, etap, format i kontekst numeru oficjalnego FIFA Night lub 1 VS 1/dwumeczu. Nazwa mistrza nie jest podmieniana na nazwę pierwszego mistrza przy braku danych.

## Testy faktycznie wykonane
11/11 skryptów celowanej regresji PASS (izolowane lokalne SQLite, bez produkcji), w tym Mobile API 52/52. Nowy test B niezależnie odtwarza ELO i weryfikuje ograniczenie do sezonu, przypadek 9 vs 10 spotkań, wykluczenie testów/walkowerów, historię pasa, podgląd ELO oraz 68 wartości porównania, w tym brak pomiarów i nieprawidłowe żądania API.
- PASS awards_season_close_smoke.py
- PASS competition_r41_b_smoke.py
- PASS competition_r41_smoke.py
- PASS gala_counters_smoke.py
- PASS mobile_api_smoke.py
- PASS mobile_awards_season_smoke.py
- PASS player_dna_r39_smoke.py
- PASS player_dna_r40_smoke.py
- PASS player_ratings_r37_smoke.py
- PASS player_recent_matches_r33_smoke.py
- PASS summary_classifications_r26_smoke.py

## Następny etap C
- Weryfikacja rzeczywistych widoków PWA/APK i Streamlit: historia pasa z nowym kontekstem, przycisk porównania, grupowanie 68 pozycji (bez jednej długiej listy), czytelny wykres DNA, klasyfikacje, ELO na kartach, oznaczenia mistrza, obsługa dwumeczu i rewanżu/karne/walidacja/undo.
- Szczególnie sprawdzić zgodność rozstrzygnięcia całego dwumeczu z osobnymi wynikami nóg, licznikami karnych, zapisami Events/Summary, stanami LIVE oraz starszym klientem.
- Następnie D: pełna regresja w porcjach, typy i build według dostępnych narzędzi, zbiorczy patch R40→R41, pełna baza oraz ZIP do budowania APK.
- Nie zweryfikowano jeszcze pełnej regresji, rzeczywistego UI, produkcyjnego Postgresa/Neon ani buildu APK. Nie wdrażano żadnych plików.

## Odtworzenie
Nałożyć ZIP wyłącznie na lokalną kopię czystego R40 (zastępuje roboczy A). Nie wgrywać na GitHub. Zawiera wszystkie pliki A+B różniące się od R40, bez danych i sekretów.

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
- `tests/competition_r41_b_smoke.py`
- `tests/competition_r41_smoke.py`
