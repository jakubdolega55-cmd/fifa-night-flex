# R36 — kandydat wydania i backup (30.11.2026)

Wersja 1.1.3, Android versionCode 16. Bazą jest R35; zbiorczy patch na czyste R33 obejmuje także R34 i R35. Bez zmian reguł turniejów, losowań, odznak i Awards poza zatwierdzonymi wcześniej zmianami R34/R35.

- Streamlit: kopia danych dostępna wyłącznie po włączeniu sterowania i ponownym potwierdzeniu hasłem administratora. Spójny odczyt 15 tabel aplikacji, SHA-256, format JSON. Brak przycisku odtwarzania produkcji. Kopię należy przechowywać prywatnie, poza GitHubem.
- `backup_data.py`: eksport oraz odtworzenie do nowego pliku SQLite; kontrola kompletności, schematu, integralności i zgodności danych; nie nadpisuje istniejącego pliku. Native PostgreSQL dump/restore na oddzielnej bazie opisano w `BACKUP_AND_RELEASE_R36.md` (nie testowano na Neon).
- Pełny runner `validate_backend.py`, Windows/Linux wrappery, GitHub Actions backend + mobile. Testy uruchamiane w oddzielnych procesach, bez odziedziczonych sekretów i bez produkcyjnej bazy. Poprawiono stare testy wersji APK, ostatniego losowania (deterministyczny ostatni sektor vs niepełne koło 3–5), kontrakt wersji parsera Summary oraz jawny tryb testowy Gali. Test tabeli Swiss jest testem formatowania pandas, nie Streamlit runtime.
- Android V16: przygotowano konfigurację i skrypty EAS, nie zbudowano APK. Zachowano package ID, projectId i 1.1.3. Uporządkowano bieżącą dokumentację.

Wyniki regresji: `TEST_STATUS.txt`. W środowisku brak Streamlit i psycopg, instalacja niedostępna; testy z istniejącymi stubami, SQLite i symulowanym AI. Brak node_modules, pełnego npm check, eksportu Expo, EAS build, testów produkcyjnego PostgreSQL, rzeczywistego AI i fizycznych urządzeń. GitHub Actions dodane, nie uruchomione na zdalnym repozytorium. Dane produkcyjne nietknięte.

Wdrażaj API, Streamlit i PWA razem, zgodnie z instrukcją. Stary APK R33 nie przesyła `summary_preview` do nowego API, do czasu aktualizacji korzystaj z nowej PWA. Przed wdrożeniem wykonaj backup Neon. Po testach fizycznych można zatwierdzić wydanie. Nie dodawać odrzuconych funkcji (H2H, Wrapped, dodatkowe powiadomienia).
