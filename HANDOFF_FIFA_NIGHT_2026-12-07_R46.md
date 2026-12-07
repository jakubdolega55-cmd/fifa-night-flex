# Handoff R46

# R46 – hotfix zapisu historycznych Events (1.1.3, V16)
Baza: pełne R45. Zmiany tylko serwerowe oraz testy/dokumentacja; klient R45 (PWA/APK) pozostaje kompatybilny.

- API CORS zezwala na PUT. W R45 przeglądarka odrzucała preflight zapisu Events, chociaż bezpośredni test PUT przechodził.
- Przy niezmienionej liście goli walidowane są pozostałe zdarzenia niezależnie od starych rozbieżności liczby bramek. Zachowywane są dane goli z bazy (w tym przypisanie i znacznik DE) oraz lista strzelców. Zmiana listy goli nadal wymaga pełnej zgodności z wynikiem. Kontrola wersji, transakcja, fair play, wynik, ELO, pas, finanse, Summary i zawieszenia bez zmian.
- Nie usuwamy automatycznie żadnego historycznego gola ani duplikatu. Raport integralności nadal wskazuje niespójności.

Testy lokalne SQLite: events_save_r46_smoke.py (obejmuje R45-A/B, CORS OPTIONS i rzeczywisty PUT, ponowny GET, mecz z nadmiarowym golem, zachowanie strzelców i wyniku, 409 i 422, korektę nadmiarowego gola); mobile_api_smoke.py; awards_cache_r43_smoke.py; second_yellow_red_counters_smoke.py; group_tiebreak_smoke.py; competition_r41_c_smoke.py; py_compile zmienionych Python: PASS. Nie wykonano pełnej regresji, testu produkcyjnego PostgreSQL ani rzeczywistej przeglądarki. Nie dotykano bazy produkcyjnej. Brak zmian w kliencie mobilnym – nie wymaga przebudowy APK/PWA dla tego hotfixa.

Wdrożenie: nałożyć ZIP R45→R46 na repozytorium i wdrożyć API Render. Streamlit również zaktualizować, jeśli używany do korekt. Odświeżyć PWA, otworzyć ponownie edycję i zapisać tylko prawdziwą korektę. Zamknąć i ponownie otworzyć mecz, sprawdzić kartkę oraz statystyki. Jeśli błąd pozostaje, przesłać dokładny komunikat z edytora lub log API.

Pełna historia i zasady R45: HANDOFF_FIFA_NIGHT_2026-12-07_R45.md.
