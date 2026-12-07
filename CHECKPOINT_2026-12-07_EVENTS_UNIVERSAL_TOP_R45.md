# FIFA NIGHT FLEX — R45 / Android V16

Baza R44, wersja 1.1.3, 2026-12-07. Etapy A+B+C połączone w jedno wydanie. Szczegóły A i B: `CHECKPOINT_2026-12-07_R45_A_ROBOCZY.md` i `CHECKPOINT_2026-12-07_R45_B_ROBOCZY.md`.

## Zmiany
- AI: niepełna kadra nie blokuje pewnego odczytu nazwiska, jawne korekty uczą aliasów, niezależny równoległy odczyt ikon kartek, bez kolejnego okna potwierdzenia. Większe zużycie API; niejednoznaczne odczyty nadal wymagają potwierdzenia.
- Events: edytor rozegranych meczów (także archiwum, 1v1, dwumecz) tylko dla kontrolera; ponowny skan jest podglądem. Zabezpieczony wynik, ELO, pas, finanse, Summary, rozstrzygnięcia i zapisane zawieszenia; bieżące statystyki zależne od Events odświeżane. Raport spójności wskazuje możliwe problemy, bez automatycznych korekt historycznych. Przy zmianie goli wymagamy pełnej listy zgodnej z wynikiem.
- Uniwersalny Gracz: główny FINAL/RESET_FINAL lub tytuł, Final Three ukończone miejsca 1–2 z faktycznej tabeli i zapisanych rozstrzygnięć. SF/WB_FINAL/LB_FINAL nie kwalifikują się. Unikalne drużyny, 55% odsetek skutecznych drużyn, 30% różnorodność (5 pkt/drużynę, maks. 6), 15% wygrane. Minimum 5 oficjalnych meczów turniejowych i 2 kluby/reprezentacje. Walkowery nie są meczami liczonymi; ukończony tytuł może kwalifikować drużynę, jeżeli ma przynajmniej jeden liczony mecz. Testy i 1v1 wykluczone. Zamkniętych sezonów nie nadpisujemy.
- FC27 kluby: Barcelona ma mnożniki PSG (0,40 po poprzednim mistrzostwie, 0,60 po poprzednim drugim miejscu, 1,00 dla innych). Real zachowuje 0,25/0,45 i indywidualny handicap. Przy banie Realu nadal PSG i Barcelona w TOP, City neutralne. FC26 i reprezentacje bez zmian.

## Weryfikacja
- 86/86 skryptów *_smoke.py PASS, uruchomione w izolowanych katalogach (partie po maks. 24 skrypty). Raport: R45_TEST_STATUS.txt. Nowy test sprawdza główny finał, Final Three, wagi, różne drużyny oraz mnożniki FC27. Testy A/B na symulowanym AI.
- Składnia Python, transpilacja 20/20 TS/TSX, weryfikacja 14 herbów i cache klienta PASS. Weryfikacja ZIP/patch na czystym R44.
- Nie wykonano pełnego tsc z zależnościami Expo, Expo Doctor, buildu EAS, testu wizualnego, produkcyjnego PostgreSQL ani analizy rzeczywistych zdjęć/backupów. GitHub Actions zachowuje pełne sprawdzenie typów i PostgreSQL; skrypt Windows nie omija tsc.

## Wdrożenie
Backup przed wdrożeniem. Nałożyć zbiorczy ZIP patch R44→R45 na repozytorium R44, sprawdzić Actions, wdrożyć API, PWA i Streamlit. APK budować z osobnego ZIP, ZBUDUJ_APK_1_KLIK.cmd. Zachować podpis aplikacji. Test poprawy kartki i nazwiska w archiwalnym meczu, raport spójności, Uniwersalny Gracz i losowanie FC27. Żadna produkcyjna baza nie była zmieniana podczas przygotowania wydania.
