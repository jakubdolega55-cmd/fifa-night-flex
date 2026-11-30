# R36 — backup i wdrożenie (1.1.3 / Android V16)

## Kopia danych z aplikacji
Streamlit → Ustawienia dostępu → włącz sterowanie → Kopia zapasowa danych → wpisz hasło administratora → Przygotuj kopię → Pobierz kopię JSON. Plik zawiera dane wszystkich 15 tabel aplikacji, w tym historię, graczy, Events, Summary, finanse i stan Awards/Gali. Nie zawiera plików zdjęć, zmiennych środowiskowych ani haseł serwera. To poufne dane: przechowuj poza repozytorium, najlepiej w zaszyfrowanym miejscu. Wykonuj kopię przed większym wdrożeniem i zamknięciem sezonu. Eksport jest spójny transakcyjnie i nie zmienia danych.

## Sprawdzenie / odzyskanie danych offline
Zainstaluj zależności Pythona. W katalogu projektu:

```
python backup_data.py restore-sqlite fifa-night-backup-YYYYMMDD-HHMMSS.json recovered.db
```

Plik `recovered.db` musi nie istnieć. Narzędzie sprawdza SHA-256, kompletność tabel, schemat, integralność i porównuje wiersze po zapisie; nie nadpisuje istniejącego pliku. Żeby obejrzeć dane w aplikacji, użyj osobnej lokalnej kopii projektu, bez DATABASE_URL w env lub Secrets, i skopiuj odzyskaną bazę do `.local/fifa_night_shared.db` w tej kopii. Nie podłączaj jej do produkcji. Alternatywny eksport z CLI: `python backup_data.py export fifa-night-backup-manual.json` (korzysta z aktualnej konfiguracji połączenia; nie inicjalizuje źródłowej bazy). JSON nie jest pełnym dumpem PostgreSQL: nie obejmuje ról, uprawnień, dodatkowych tabel ani konfiguracji Neon. Nie ma przycisku przywracania produkcji.

## Pełny backup i odzyskanie Neona
Przed deployem wykonaj również natywną kopię PostgreSQL. Użyj narzędzi PostgreSQL zgodnych z wersją serwera i bezpośredniego (non-pooled) połączenia Neon. Ustaw prywatnie zmienne PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD, PGSSLMODE=require (nie zapisuj ich w repozytorium). Na źródle:

```
pg_dump --format=custom --no-owner --no-acl --file=fifa-night-backup.dump
pg_restore --list fifa-night-backup.dump
```

Do prób utwórz NOWĄ, pustą, odizolowaną bazę/branch w Neon; ustaw zmienne PG* dla tego celu, sprawdź host i nazwę bazy (muszą różnić się od produkcji). Przywróć bez `--clean` i bez `--create`:

```
pg_restore --exit-on-error --single-transaction --no-owner --no-acl --dbname="$PGDATABASE" fifa-night-backup.dump
```

Powyższa składnia zmiennej dotyczy bash; w PowerShell użyj `$env:PGDATABASE`. Zweryfikuj liczbę graczy, turniejów, meczów, Summary i Awards w odzyskanej bazie. Nie kieruj produkcyjnych usług na testową bazę. Jeśli potrzebne będzie rzeczywiste odzyskanie, przełącz usługi na sprawdzoną odtworzoną bazę dopiero po świadomej decyzji administratora. W tym środowisku nie testowano pg_dump/pg_restore ani Neona.

## Wdrożenie zbiorcze R33 → R36
1. Wykonaj kopię produkcji przed zmianą. Patch nakładaj na czyste R33. Nie zastępuj sekretów, `.local` ani danych na Neon.
2. Wdróż FastAPI/Render, Streamlit i PWA z tego samego commita; R34 zmienia kontrakt zapisu Summary. Stary APK R33 nie przekazuje `summary_preview`; do czasu aktualizacji używaj nowej PWA do zapisywania wyników z Summary.
3. W GitHub Actions sprawdź oba joby (backend i mobile). Lokalnie `VALIDATE_BACKEND.cmd` / `./VALIDATE_BACKEND.sh` uruchamia całą regresję; w `mobile` uruchom `npm install`, `npm run check`, `npm run build:web` oraz `npx expo-doctor`.
4. Sprawdź na PWA/telefonie: prawdziwe zdjęcia Summary + Events, cofnięcie wyniku, wykresy, historię, odznaki, zapis PNG, dwa urządzenia LIVE. Na osobnej bazie testowej przejdź pełny turniej i zamknięcie sezonu. Sprawdź eksport backupu w Streamlit.
5. Zbuduj APK: `BUILD_APK_WINDOWS.cmd` (EAS preview). Kandydat ma versionCode 16, package ID, projectId i wersja 1.1.3 pozostają bez zmian. Nie zmieniaj klucza podpisującego. Sprawdź aktualizację istniejącego APK i test na fizycznym urządzeniu. Dopiero po tych próbach traktuj R36 jako wydanie produkcyjne.

## Gala
`FIFA_GALA_TEST_MODE=0` w produkcji. Administrator ma niezależny reset laureatów bieżącego sezonu (R32), wymagający potwierdzenia; nie klikaj go na prawdziwych laureatach. Zakończenie sezonu to osobna operacja po formalnym zamknięciu Gali.
