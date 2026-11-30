# R35 — rozwój gracza, historia turniejowa i odznaki (R34 → R35)

1.1.3 / Android versionCode 15. 30.11.2026. Wspólny pakiet trzech zaakceptowanych funkcji. Bez zmian zasad losowań, Summary/Events, klasyfikacji, Awards, kamieni milowych i 53 odznak.

## Profil i statystyki
- `Database.player_profile` zwraca `tournament_history`: wszystkie archiwalne oficjalne FIFA Night z uczestnictwem gracza, od najnowszego. Nie jest ograniczone do 15 meczów R33. Numeracja wspólna z Historią, uwzględnia pominięte przez danego gracza turnieje. Testy, 1v1 i aktywny turniej nie wchodzą do tej historii. Niedokończone oficjalne turnieje są widoczne, ale nie mają miejsca. Nie liczymy walkowerów do meczowych statystyk.
- Wykres czterech statystyk (procent wygranych, gole/mecz, xG/mecz, miejsce). 5, 10, wszystkie; najnowszy turniej wyróżniony domyślnie, można wybrać inny, pokazujemy najlepszy wynik w zakresie. Na mobilnym/PWA przewijany wykres z zaznaczanymi punktami, bez nowych zależności npm. Streamlit: wykres matplotlib, wybór turnieju z selektora.
- Brak zaufanego xG oznacza null i przerwę linii. Gole bez technicznego +1 finału DE; W/R/P zgodnie z wynikiem oficjalnego meczu, wygrana serii karnych jest W w tej historii (jak w historii meczów R33, nie zmienia dotychczasowych statystyk all-time). Miejsca bazują na istniejącej klasyfikacji końcowej `_placement_order_conn`; KO8 ze wspólnym trzecim miejscem pozostaje wspólne. Gdy brak mistrza, miejsca nie wyznaczamy.
- Historia turniejowa na osobnym przycisku, drużyna, data, miejsce, bilans, gole i liczba meczów; używa istniejących szczegółów archiwum (tylko odczyt z profilu). Dokładne wyszukanie archiwum po ID, również poza limitem listy.

## Odznaki
- Osobna zakładka Statystyki → Odznaki, nie kolejna klasyfikacja. Ranking malejąco po liczbie zdobytych odznak, remisy dzielą miejsce. Licznik i pasek postępu; katalog nadal 53, bez zmiany progów. Osoby z oficjalną historią bez odznak też wchodzą do mianownika. Uczestnik archiwum bez rozegranego meczu może być w rankingu, ale nie ma linku do profilu, którego jeszcze nie ma.
- Rzadkość przy każdej odznace (zdobyte przez X z Y graczy, procent) z tego samego przeliczenia historii co achievement center. Brak nowych trwałych liczników i zmian schematu bazy. `GET /api/v1/stats/badges`; pole `rarity` w `achievement` profilu. Stare klienty mogą ignorować dodatkowe pola.

## Weryfikacja
- `player_development_badges_r35_smoke.py`: PASS — API, cały przebieg kariery, numeracja, wykluczenia testów/1v1/aktywnego, Summary, karne, DE, wspólne 3. miejsce KO8, ranking i procenty; render czterech wykresów matplotlib na kontrolowanym harnessie (nie realny Streamlit).
- 15/15 uruchomionych skryptów celowanej regresji PASS: R35, R34, R33, R32, R31, R30, R29, R28, R27, R26, mobile API, zamknięcie sezonu, mobile Awards season, KO8, walkower. Python compile + transpilacja TS/TSX PASS. Nie oznaczać pełnej regresji projektu jako PASS (R36).
- Bez dostępu do produkcyjnej bazy Neon i realnego Streamlit/Expo UI; nie wykonano `npm run check` (brak node_modules), pełnego buildu APK ani testu na urządzeniu. Do wizualnej akceptacji sprawdzić w PWA/telefonie szerokość wykresu i przejście z kariery do archiwum. Dane testowe syntetyczne w SQLite.

## Wdrożenie
Z R34 zaktualizować backend/API + Streamlit + PWA. Nadal obowiązuje uwaga R34 o zgodności starego APK i zapisie Summary. Nie zwiększano versionCode ani wersji aplikacji. Odrzucone funkcje: rozszerzone H2H, dodatkowe alerty, Wrapped. Kolejny R36: backup/odtwarzanie, pełna regresja, przygotowanie finalnego wydania po testach fizycznych.
