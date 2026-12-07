# FIFA NIGHT FLEX – R45-A (ROBOCZY, NIE WDRAŻAĆ)

Baza: pełne R44, 1.1.3, Android V16. Data: 2026-12-07.

## Zrobione
- API: wiarygodny odczyt nazwiska nieobecnego na niepełnej liście klubu ma status `observed`. Nie wymaga ręcznego potwierdzenia tylko z powodu braku w kadrze. Nadal weryfikowane są niejednoznaczne skróty, niska pewność odczytu nieznanego nazwiska i rozpoznanie w kadrze drugiej drużyny. Kontrola zgodności bramek z wynikiem i mapowania stron pozostaje.
- Równoległy niezależny odczyt kart na zdjęciach Events (wysoka szczegółowość, osobny schemat i prompt, limit czasu 28 s). Automatyczna korekta tylko jednoznacznego wiersza, zgodne nazwisko, minuta, strona, zdjęcie i wysoka pewność. Nie dodaje brakujących wierszy, nie zmienia goli ani kontuzji. Dwie osobne żółte nadal są dwiema żółtymi, backend wyprowadza czerwoną. W razie błędu drugiej analizy pozostaje główny odczyt. Wlicza dodatkowe zużycie tokenów do odpowiedzi. Nie ma jeszcze testu na oryginalnych zdjęciach, nie gwarantuje prawidłowej klasyfikacji wszystkich kart.
- Mobile/PWA zachowuje pierwotny OCR i drużynę przy korekcie nazwiska. Streamlit nie nadpisuje ręcznej korekty wyborem ze starej listy, zachowuje też rozpoznanie schodzącego piłkarza. Alias zapamiętywany po poprawnym zapisie, nie przy podglądzie. Bez trenowania aliasu na inny klub po zmianie strony; potwierdzony nieznany zapis może zostać zapamiętany.
- Dwa istniejące testy aktualizują oczekiwania: zachowanie oryginalnego OCR oraz brak uczenia na samym podglądzie. Nowy test integracyjny `events_quality_r45a_smoke.py`.

## Sprawdzone
- `events_quality_r45a_smoke.py`: PASS (symulowana odpowiedź modelu, rzeczywiste endpointy preview/result, korekta czerwonej, zachowanie dwóch żółtych, brak wymuszonego potwierdzenia dla wiarygodnego nieznanego nazwiska, nauka korekty i potwierdzenia, brak uczenia innego klubu, fallback).
- `event_parser_r24_smoke.py`, `versioning_alias_smoke.py`, `second_yellow_red_counters_smoke.py`, `summary_stability_r34_smoke.py`, `mobile_api_smoke.py` (52/52), `awards_cache_r43_smoke.py`, `manual_event_scorer_draw_smoke.py`: PASS.
- Składnia zmienionych Python i transpilacja zmienionego FifaScreen.tsx: PASS. Brak pełnego tsc/Expo, brak rzeczywistego odczytu AI i testu produkcyjnego PostgreSQL. Brak pomiaru czasu i kosztu rzeczywistych skanów.

## Pozostałe etapy R45
B: edycja Events w każdym zakończonym oficjalnym meczu przez uprawnionego operatora (także 1v1), ponowny skan, kontrola danych historycznych, bez zmiany wyniku/ELO/pasa/finansów/Summary/archiwalnych rozstrzygnięć. Zachowanie snapshotów zamkniętych sezonów. Przeliczenie statystyk zależnych od Events i unieważnienie cache; testy wycofania transakcji, uprawnień, archiwalnych i bieżących meczów, dwumeczu, technicznego gola DE. Bez produkcyjnego backupu nie ma podstawy do automatycznej zmiany historycznych kartek.
C: Najbardziej Uniwersalny Gracz (tylko główny finał; Final Three top 2; 55% sukces, 30% różnorodność, 15% wygrane); FC Barcelona w puli mocnych klubów FC27. Real ma własny silniejszy handicap, PSG i Barcelona powinny mieć taki sam umiarkowany handicap; nie zmieniać FC26, reprezentacji i pozostałego balansu. Regresja i jeden patch R44→R45, pełne wydanie i APK ZIP.

Nie wdrażać tej paczki. To kopia kodu do kontynuacji. Zmienione pliki: app.py, database.py, mobile_api.py, mobile/src/FifaScreen.tsx, tests/event_parser_r24_smoke.py, tests/versioning_alias_smoke.py, tests/events_quality_r45a_smoke.py.
