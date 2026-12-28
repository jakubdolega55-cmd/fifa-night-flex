# FIFA Night Flex 1.1.3 — R49 HOTFIX

**Aktualna baza: R49 / Android V16 (28.12.2026).** Zacznij od `START_HERE_NEXT_CHAT.txt` i `HANDOFF_FIFA_NIGHT_2026-12-28_R49.md`. R49 naprawia przeciążenie API w trakcie Awards/Gali/Wrapped. Nie zmienia zasad przyznawania nagród ani formatów rozgrywek. Wszystkie funkcje R48 pozostają dostępne.

Paczka obejmuje panel Streamlit/TV, FastAPI, Neon PostgreSQL oraz klienta PWA/Android. Nie trzeba migrować bazy. Najpierw wdróż API, potem PWA i Streamlit. Szczegóły testów w `TEST_STATUS.txt`. APK EAS nie zostało zbudowane.

## Podsumowania i prognozy R48

- Ciekawostki przedmeczowe korzystają z zapisanej oficjalnej historii pary.
- Scenariusze awansu pozwalają sprawdzić próbny wynik bez jego zapisywania i pokazują wpływ właściwych dla formatu zasad rozstrzygania.
- Szanse na finał i tytuł wynikają z 10 000 symulacji. To estymacja, a nie gwarancja.
- Organizator może uruchomić sezonowe Wrapped na ekranie TV. Podsumowanie nie ujawnia laureatów Awards.

## Gala Awards

- 18 kategorii w ustalonej kolejności od najmniej ważnej do Gracza Roku.
- Telefon uruchamia kolejną kategorię jednym przyciskiem.
- TV automatycznie przechodzi: intro -> TOP3 -> suspense -> laureat.
- Laureat pozostaje na ekranie bez limitu czasu do kliknięcia `NASTĘPNA KATEGORIA`.
- TOP3 jest zapisywane w losowej kolejności, bez pokazywania miejsc 1/2/3.
- Tryb testowy pozwala wystartować Galę bez pełnego zestawu laureatów.
- Reset laureatów bieżącego sezonu dostępny jest dla odblokowanego administratora po potwierdzeniu (R32).
- Finalnie należy ustawić `FIFA_GALA_TEST_MODE=0`.

## Summary z ekranów EA FC

Backend ma przygotowaną obsługę mieszanych zdjęć Events + Summary i magazynowanie danych Summary bez archiwizowania zdjęć. Warstwa Summary może wpływać na wybrane Awards. Parser wymaga jeszcze praktycznej kalibracji na realnych screenach FC26/FC27.

## FC26 / FC27 — tryb drużyn

Domyślnie aplikacja działa na **klubach**.

### FC26
- tylko kluby;
- dotychczasowa logika Real Madrid helper/banned pozostaje.

### FC27 — kluby
Koło:
- Real Madrid
- PSG
- Bayern Monachium
- FC Barcelona
- Arsenal

Wild Cardy w rankingu podpowiedzi:
- Manchester City
- Atletico
- Liverpool
- Man United
- Inter
- BVB
- Napoli
- Chelsea
- Tottenham
- AC Milan

Real i PSG mają obniżoną szansę trafienia dla zwycięzcy/finalisty poprzedniego turnieju.

### FC27 — reprezentacje
Tryb włączany w ustawieniach organizatora. Francja jest banned.

Koło:
- Hiszpania
- Anglia
- Brazylia
- Niemcy
- Portugalia

Wild Cardy:
- Włochy
- Argentyna
- Holandia
- Belgia
- Chorwacja
- Dania
- Maroko
- Turcja
- Szwajcaria

Hiszpania i Brazylia mają obniżoną szansę trafienia dla zwycięzcy/finalisty poprzedniego turnieju.

## Wersje

- Mobile/PWA: `1.1.3`
- Android versionCode: `16`
- API: `1.1.3`

## Testy backendu

Aktualne testy: `python validate_backend.py` (pełna regresja) i `TEST_STATUS.txt`. Wcześniejsze testy obejmowały m.in.:
- Python compile
- Awards/Gala backend + TV + controller + closeout
- mobile API 52/52
- FC27 clubs/nationals
- FC26/FC27 versioning/aliases
- Swiss8/10
- Double Elimination
- smart scheduler
- draw policy
- forfeit
- group tiebreak
- wheel shrink 10 -> 0

Nie wykonano w tym środowisku fizycznego testu PWA na Renderze ani Streamlit TV po deployu. Nie wykonano też EAS build APK.

## Start

Najpierw przeczytaj `BACKUP_AND_RELEASE_R36.md`.
