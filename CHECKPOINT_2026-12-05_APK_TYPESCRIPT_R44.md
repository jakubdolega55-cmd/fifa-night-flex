# FIFA NIGHT FLEX 1.1.3 — R44 / Android V16

Hotfix kompilacji APK, baza R43. Bez zmian API, bazy, wyglądu i zasad rozgrywek.

## Zmiany
- PlayerDevelopment.tsx: bezpieczny wybór metryki, brak danych jako null, ochrona odcinka wykresu przed undefined, renderowanie punktów na podstawie istniejących wierszy.
- PlayerRatings.tsx: kontrola dostępności następnej osi DNA.
- StatsScreen.tsx: kontrola dostępności pierwszej kategorii odznak.
- Skrypt Windows: nagłówek R44, nadal obowiązkowe npm run check i Expo Doctor.
- Zachowane strict i noUncheckedIndexedAccess, wersja 1.1.3, Android versionCode 16, konfiguracja EAS i adres API.

## Weryfikacja
- Celowana kontrola typów TypeScript 5.8.3 z rzeczywistymi fragmentami kodu odpowiadającymi logowi, z zastępczymi deklaracjami interfejsu: R43 odtworzono dokładnie 25 błędów; R44: 0 błędów.
- Transpilacja wszystkich 19 plików TS/TSX: PASS.
- npm run verify:teams: PASS (14 herbów).
- npm run verify:cache: PASS.
- Pełne npm run check, Expo Doctor, EAS i build APK: nieuruchomione. Brak dostępu DNS do registry.npmjs.org i zależności Expo w środowisku testowym. Weryfikacja na komputerze użytkownika lub GitHub Actions nadal obowiązkowa. Nie uruchamiano ponownie regresji backendu (backend bez zmian).

## Wdrożenie
1. Rozpakuj nowy ZIP APK do osobnego katalogu; uruchom ZBUDUJ_APK_1_KLIK.cmd.
2. Opcjonalnie wgraj patch R43 → R44 do repozytorium (nadpisanie plików), aby źródła PWA i APK pozostały spójne.
3. API/Neon nie wymagają migracji ani aktualizacji z powodu tego hotfixa.
