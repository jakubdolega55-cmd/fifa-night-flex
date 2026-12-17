# Handoff FIFA Night Flex R48 — 2026-12-17

## Stan projektu

R48 opiera się na pełnym R47. Wersja aplikacji to 1.1.3, Android V16. Zmiany obejmują ciekawostki przedmeczowe, sezonowe Wrapped na TV, scenariusze awansu oraz symulowane szanse na finał i tytuł. APK nie zostało zbudowane w tej sesji.

## Najważniejsze pliki

- `night_live.py` oblicza ciekawostki oraz scenariusze na podstawie zapisanej historii i zasad formatu.
- `night_sim.py` liczy prognozę przez 10 000 symulacji i udostępnia ją bez blokowania obsługi meczu.
- `night_wrapped.py` buduje podsumowanie sezonu bez pokazywania laureatów Awards.
- `database.py`, `mobile_api.py`, `app.py` i `ui.py` łączą funkcje z bazą, API, panelem i TV.
- `mobile/src/NightLive.tsx`, `FifaScreen.tsx`, `AwardsScreen.tsx`, `api.ts` i `types.ts` zawierają widoki oraz obsługę mobilną.
- `tests/night_formats_r48_smoke.py`, `tests/night_live_r48_smoke.py` sprawdzają logikę R48.

## Uruchomienie i publikacja

Patch należy nałożyć na R47. Pełny ZIP można rozpakować jako oddzielny projekt. Migracja bazy nie jest wymagana. Po wdrożeniu Streamlit i API sprawdź najpierw aktywny mecz oraz ostatni mecz grupy. PWA można odświeżyć bez budowania APK.

Build Androida uruchom w Windows z `ZBUDUJ_APK_1_KLIK.cmd`. Skrypt korzysta z EAS i wymaga dotychczasowego konta oraz klucza podpisującego. Nie zmieniaj package ID `pl.fifanight.flex` ani EAS project ID. Android `versionCode` wynosi 16. Nie wykonano logowania do EAS ani builda APK.

## Testy i ograniczenia

Regresja backendu przeszła 90/90, TypeScript i build PWA przeszły. Lokalny test w przeglądarce pokrył karty, próbne wyniki, szanse oraz sekwencję Wrapped/Gala. Nie testowano produkcyjnej bazy ani wdrożenia.

Procenty są przybliżeniami z symulacji. Różnica względem wcześniejszej prognozy może nie być dostępna zaraz po restarcie API. Podsumowania korzystają z zapisanych oficjalnych wyników.
