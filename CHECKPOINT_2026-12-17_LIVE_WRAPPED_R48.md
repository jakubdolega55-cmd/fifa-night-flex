# Checkpoint FIFA Night Flex R48 — 2026-12-17

## Zakres

Baza R47, aplikacja 1.1.3, Android V16. R48 dodaje przedmeczowe ciekawostki, sezonowe Wrapped, scenariusze awansu i prognozy szans na finał oraz tytuł.

## Zmiany

- Karta przedmeczowa pokazuje do trzech ciekawostek z oficjalnej historii danej pary, na przykład bilans spotkań, serię, wcześniejszy finał lub odrobienie strat.
- Podgląd scenariuszy awansu pojawia się przy ostatnim nierozstrzygniętym meczu grupy, ligi lub Swiss. Próbny wynik nie zapisuje meczu. Warianty uwzględniają istotną różnicę bramek, zdobyte bramki, kartki, Buchholz, rzuty karne, losowanie oraz zależność od innej grupy, kiedy format tego wymaga.
- Prognoza symuluje 10 000 możliwych przebiegów, korzystając z ELO, siły zespołu, dotychczasowych wyników oraz aktualnej drabinki. Wyniki są szacunkami. Ekran pokazuje oczekiwanie na obliczenia i nie blokuje zapisywania meczu.
- Sezonowe Wrapped prezentuje podsumowanie przed Galą na ekranie TV. Organizator uruchamia je z telefonu. Pokazuje rekordy sezonu, powroty, zaskoczenie ELO, zmiany pasa i mistrzów turniejów. Nie odsłania zapisanych laureatów Awards. Po wznowieniu Gali TV wraca do jej właściwego przebiegu.
- API zwraca kontekst meczu oraz analizę live dla aktywnego meczu, a sterowanie Wrapped jest chronione uprawnieniami organizatora. Bez zmian schematu bazy.

## Weryfikacja wykonana lokalnie

- Regresja backendu: 90 testów PASS, 0 FAIL, w tym dwa testy R48.
- TypeScript: `npm run check` PASS.
- PWA: build web oraz weryfikacja PWA PASS.
- Przeglądarka lokalna: sprawdzono przedmeczową kartę, scenariusze i kalkulator próbnego wyniku, rozwijane szanse oraz przejście Wrapped → koniec → powtórka → Gala. PASS.
- Nie wykonano APK EAS, wdrożenia ani testu na produkcyjnym Render/Neon.

## Ograniczenia i decyzje

- Procenty są estymacją z modelu symulacyjnego, nie gwarancją wyniku.
- Zmiana procentów po poprzednim wyniku jest widoczna, gdy proces ma wcześniejszą prognozę do porównania. Po restarcie serwera porównanie może być niedostępne.
- Ciekawostki, Wrapped i prognoza bazują na zapisanej historii. Podgląd nie aktualizuje zegara meczu ani nie przewiduje bieżącego wyniku w grze.
- Android pozostaje na `versionCode 16`, zgodnie z zachowaniem identyfikatora istniejącej instalacji. Wersja aplikacji pozostaje 1.1.3.

## Pliki

- `FIFA-NIGHT-1.1.3-V16-R48-PATCH-R47-TO-R48-2026-12-17.zip` — nakładka na R47.
- `FIFA-NIGHT-1.1.3-V16-R48-HANDOFF-FULL-2026-12-17.zip` — pełne źródła R48.
- `FIFA-NIGHT-1.1.3-V16-R48-APK-BUILD-WINDOWS.zip` — pliki do lokalnego builda EAS APK.
