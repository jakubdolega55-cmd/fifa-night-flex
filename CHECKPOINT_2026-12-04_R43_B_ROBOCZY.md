# R43-B — checkpoint roboczy, NIE WDRAŻAĆ
Baza: pełny zapis R43-A, wersja 1.1.3 V16. R43-A pozostaje częścią tej paczki.

## Zmiany B
- `mobile/src/readCache.ts`: 10 s świeży odczyt, snapshot do 120 s dla ponownego otwarcia; maks. 40 wpisów, deduplikacja, invalidacja po zapisie i ręcznym odświeżeniu, blokada zapisu spóźnionych odpowiedzi do cache. Brak trwałego zapisu na urządzeniu.
- `api.ts` i `useStatsRead.ts`: jawna lista publicznych GET; cache rozdzielony według ścieżki (sezon, gracz, para), brak cache LIVE/Gala/finanse/sterowanie. Nawigacja sezonów zawsze ponownie pobiera gate Gali; snapshot służy wyłącznie do szybkiego pokazania sezonu. 
- Awards/Klasyfikacje, ranking, odznaki, rekordy, profil, porównanie i pas korzystają z snapshotu. Przy braku snapshotu normalne pobieranie; przy zmianie sezonu/gracza brak wyświetlania danych pod innym kluczem. Ręczne odświeżanie czyści cache. Nie wprowadzono nowych statystyk.
- `App.tsx`: jednokrotne opcjonalne podgrzanie Awards, rankingu po uruchomieniu, tylko poza aktywnym turniejem na ekranie FIFA; żadnego cyklicznego prefetchu. Nie blokuje ekranu startowego.
- `database.py`: 2 zbiorcze SELECT dla istniejących seedów zamiast 90 pojedynczych; zachowanie istniejących wpisów, ON CONFLICT dla nowych, indeks Events (tournament_id,match_no,event_order). Blokada migracji PostgreSQL i sprawdzanie kolumn w bieżącym schemacie.
- `mobile_api.py`: dodatkowa kontrola numeru sezonu przy równoczesnym zamykaniu sezonu (nie zapisuj nowego sezonu pod starym kluczem).
- `tests/postgres_revision_r43.py` + GitHub Actions: osobny test na jednorazowej bazie PostgreSQL 16; nie uruchomiono lokalnie. Dotyczy migracji, invalidacji z drugiego połączenia i rollbacku.

## Wyniki w tej sesji
PASS: awards_cache_r43_smoke, performance_r43_b_smoke, performance_comparison_r42_smoke, mobile_awards_season_smoke, mobile_api_smoke; verify-read-cache.mjs; składnia Python oraz 19 plików TS/TSX (transpilacja, nie pełna kontrola typów).
Test seedów: 80 pozycji team_scorers + 10 footballer_rosters, identyczne dane przed i po, 2 SELECT zamiast 90. SQLite używa nowego indeksu w testowym zapytaniu. Testy SQLite korzystały z lokalnych stubów brakujących zależności tam, gdzie skrypty je przewidują. Nie mierzono czasu produkcyjnego, nie wykonano prawdziwego testu UI ani pełnej regresji/Expo/PG.

## R43-C
Pełna regresja, weryfikacja PG jeśli dostępny (CI po wdrożeniu), kontrola wersji/paczek i zbiorczy patch R42→R43, pełna baza oraz APK Windows. Sprawdzić również powtórne otwarcia po zmianach z drugiego urządzenia w realnej PWA. Nie wdrażać paczki roboczej B.
