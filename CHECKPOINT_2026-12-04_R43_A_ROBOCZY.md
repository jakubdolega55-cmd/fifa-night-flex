# R43-A — roboczy checkpoint, NIE WDRAŻAĆ
Baza: pełny R42, 1.1.3 V16. Odtworzono etap po przerwaniu poprzedniej sesji (zachowane były pliki dokumentacji, nie zmieniony kod R43).

## Wykonane
- `awards_cache.py`: ograniczony do 16 wpisów cache procesu, kopie zwracanych danych, blokada równoległych przeliczeń. Klucz: baza, rok żądania, bieżący rok UTC. Transakcyjna rewizja danych z własną tabelą `flex_stats_revision`, epoką i triggerami 13 tabel; pominięto LIVE/absences. Zmiany w drugim procesie są wykrywane po odczycie rewizji. Przeliczenie ponawiane raz przy zmianie wersji w trakcie, wynik nie jest zapisywany w cache jeśli rewizja zmienia się dalej.
- `database.py`: inicjalizacja rewizji, metoda `cached_annual_awards`; oryginalna `annual_awards` i ścieżki Gali/zamykania sezonu bez cache.
- `mobile_api.py`: dwa odczyty Awards używają cache; `app.py`: widok Awards/Klasyfikacji korzysta z cache.
- `tests/awards_cache_r43_smoke.py`: zimny/ciepły odczyt, API, kopie, rollback, druga instancja, zmiana wyniku, laureaci, zmiana rewizji podczas obliczenia.
- Format backupu 15 tabel pozostaje bez zmian; techniczna rewizja jest inicjalizowana przy odtworzeniu.

## Testy w bieżącej sesji
PASS: awards_cache_r43_smoke (w tym fixture R41-B), backup_r36_smoke, awards_season_close_smoke, mobile_awards_season_smoke; py_compile czterech zmienionych modułów.
SQLite lokalnie. Brak testu PostgreSQL/Neon, pełnej regresji, pomiaru czasu produkcyjnego i buildu APK. Nie przenosimy wyników testów z przerwanej sesji na ten odtworzony kod.

## Następny etap R43-B
Zweryfikować migrację i równoległe zapisy na PostgreSQL (jeśli brak środowiska, dodać test CI); rozważyć lekkie zapytania indeksowe i zbiorcze odczyty seedów; wczytywanie danych klienta i wyświetlanie poprzedniego wyniku przy odświeżaniu z zachowaniem granic sezonu i invalidacji. Pełna regresja i porównanie czystego R42, paczka finalna R42→R43 oraz APK Windows. Nie wdrażać paczki roboczej.
