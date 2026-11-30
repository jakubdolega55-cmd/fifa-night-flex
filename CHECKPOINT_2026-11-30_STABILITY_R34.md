# R34 — pakiet stabilizacji (R33 → R34)

Android versionCode 15, aplikacja 1.1.3. Data: 2026-11-30.

## Zmiany
- Summary: automatyczna weryfikacja wartości, znaków, zakresów i sumy posiadania (99–101%). Nie dodano okna zatwierdzania ani edytora Summary; Events bez zmian w zakresie ręcznej korekty. Niewiarygodne wartości są pomijane, nie zastępowane zerami. Nie wyliczamy SOT z celności.
- Gdy odczyt wykazuje niespójność lub niską pewność, dodatkowa próba AI (maks. jedna; bez blokowania zapisu po niepowodzeniu ponownej próby). Nie zgadujemy mapowania stron, jeśli nadal ma niską pewność. Wybrany odczyt jest walidowany jeszcze przed zapisem.
- Skan Summary jest wyłącznie podglądem. Mobile/PWA przesyła summary_preview przy zwykłym zapisie wyniku, Streamlit przekazuje je do tej samej operacji DB. Wynik, Events i Summary zapisują się w jednej transakcji. Summary poprzedniej próby nie jest ponownie używane. Zakończonego meczu nie można ponownie skanować standardowym endpointem.
- Undo, pominięcie meczu i usuwanie archiwalnego turnieju czyszczą jego Summary; usuwanie/reset turniejów czyści również powiązane flex_live_events. Brak automatycznej migracji/masowego usuwania wcześniejszych danych w produkcji.
- Walkower i pominięcie meczu uzyskują warunkowy zapis z kontrolą wyścigu. Zamykanie sezonu: compare-and-set numeru sezonu, by równoczesne wywołania nie zapisały tego samego sezonu dwa razy. Polling LIVE nie nakłada kolejnych zapytań; po operacji ręczne odświeżenie czeka na bieżący request i pobiera świeży stan.
- Nie ruszano zasad losowania, formatów, odznak, Awards, statystyk ani wyglądu profili.

## Testy
- summary_stability_r34_smoke.py: PASS (walidacja, symulowane API AI, recheck, preview bez zapisu, wspólny zapis, blokada ponownego skanowania, Undo, czyszczenie archiwum).
- mobile_api_smoke.py: 52/52 PASS.
- awards_season_close_smoke.py, forfeit_smoke.py: PASS.
- Regresja: 65/71 skryptów zaliczonych po ponownym uruchomieniu testów z poprawnym PYTHONPATH i trybem testowym Gali. Pozostałe 6: trzy oczekują V14, dwa oczekują starych zasad ostatniego losowania, jeden wymaga Streamlit. Nie oznaczać pełnej regresji jako PASS.
- Python compile i transpilacja zmienionych TSX: PASS. Nie wykonano pełnego npm check ani buildu APK.
- Testy na SQLite i symulowanej odpowiedzi AI. Nie testowano produkcyjnego Neon, rzeczywistego odczytu zdjęć przez AI, dwóch fizycznych urządzeń ani wyścigów równoległych w Postgres. Nie obejmuje wszystkich operacji losowania/konkurencyjnych operacji Gali.

## Wdrożenie
WAŻNE: zaktualizować FastAPI + Streamlit + PWA razem. Starszy klient APK R33 nie przekazuje summary_preview i przy nowym API zapisze wynik bez Summary. Do nowego APK potrzebny jest późniejszy build; nie używać starego APK do zapisu Summary po aktualizacji API. Wersja APK nadal 15.
Próba praktyczna: rozegrać testowe spotkanie, zeskanować normalne Events i Summary; sprawdzić profil/rekordy po zapisie. Anulować skan i sprawdzić, że Summary się nie pojawia. Cofnąć mecz i zapisać ponownie bez Summary.

## Następne pakiety
- R35: wykresy rozwoju gracza + historia turniejowa + ranking/rozpowszechnienie odznak. Bez rozbudowanego H2H, powiadomień i Wrapped.
- R36: backup i test odtworzenia, uporządkowanie pełnej regresji i dokumentacji, testy integracyjne, finalny build po testach fizycznych.
