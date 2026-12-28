# Checkpoint R49 – stabilność Awards, Wrapped i Gali (28.12.2026)

Baza: pełny R48 z 17.12.2026. Aplikacja 1.1.3 / Android V16.

## Objawy produkcyjne

Po zakończeniu rozgrywek sezonu 1 PWA i APK ładowały się długo. Użytkownik zgłosił brak połączenia i Failed to fetch, problem z otwieraniem /health oraz ponowne zawieszenie po wybraniu Wrapped na TV. Logi pokazywały liczne OPTIONS i opóźnione odpowiedzi GET; brak końcowego wpisu POST Wrapped w dostarczonym fragmencie nie dowodzi, że żądanie nie dotarło.

## Ustalenia i zmiany

- W stanie idle (również podczas Wrapped) każde żądanie statusu Gali przeliczało pełne annual_awards. TV wysyłało żądania co 500 ms, pilot co 1000 ms, nawet jeśli poprzednie jeszcze trwało.
- Status Gali korzysta teraz z istniejącego cache z rewizją bazy (po zapisie wyniku/wyboru laureata następuje invalidacja). Autorytatywne START GALI, START WRAPPED i zamykanie sezonu nadal posługują się świeżą kalkulacją.
- API łączy równoległe odczyty tego samego statusu w jedno trwające zadanie. Dotyczy też starszych klientów R48. Nie przechowuje zakończonych odpowiedzi statusowych.
- annual_awards pobiera aliasy i listy strzelców zbiorczo: trzy zapytania zamiast osobnych połączeń dla każdego historycznego strzelca. Zachowana kolejność rozpoznawania nazw, w tym reguły seedów i fallback. Brak wydarzeń sezonu nie wymusza drugiego połączenia w trakcie zajęcia pierwszego.
- TV i pilot Gali kolejkują następny odczyt dopiero po zakończeniu poprzedniego, z dłuższą przerwą w stanie spoczynku i po błędzie. Pilot w trakcie komendy nie inicjuje następnych odczytów i odrzuca odpowiedź odczytu rozpoczętego przed komendą.
- GET oraz żądania auth/Gala w aplikacji mobilnej mają limit 60 s; nie ma automatycznego ponawiania operacji zapisu. Błąd komendy nie jest nadpisywany udanym pollingiem.
- Start aplikacji nie czeka na weryfikację tokenu przed odczytem LIVE; brak odpowiedzi konfiguracyjnej lub LIVE nie blokuje ustawień, Awards i statystyk. Usunięto opcjonalny automatyczny preload ciężkich statystyk po starcie. Przejściowy błąd sieci nie usuwa zapisanego tokenu.
- Wrapped pomija niepełne rekordy w obliczeniu największej niespodzianki ELO, dla których replay nie dostarczył rankingu.
- /api/v1/health jest asynchronicznym sprawdzeniem życia procesu, nie używa bazy, zwraca dodatkowo revision=R49. Logi API zapisują rozpoczęcie i czas zakończenia żądania Wrapped.

Nie zmieniono logiki laureatów, zapisów meczów, formatu turniejów, prognoz R48, sposobu archiwizacji ani granicy sezonu. Brak migracji schematu. Nie wykonano żadnych operacji na produkcyjnym Render/Neon.

## Procedura bezpiecznego odzyskania

1. Zamknąć wszystkie otwarte instancje PWA/APK i stronę Gali na telewizorze.
2. Jeśli usługa nadal wisi, Render > fifa-night-api > Manual Deploy > Restart service. To restart procesu, nie reset danych w Neon.
3. Nałożyć PATCH na aktualny projekt R48 (zachować kopię R48). Wgrać zmiany do repozytorium i wdrożyć API.
4. Sprawdzić /api/v1/health: oczekiwane ok=true i revision=R49. To potwierdza wersję i działanie procesu, nie sprawdza jeszcze Neon.
5. Wdrożyć PWA, odświeżyć Streamlit/TV. Na telefonie zamknąć i ponownie uruchomić PWA. W Ustawieniach oczekiwany napis 1.1.3 / R49.
6. Sprawdzić operacyjnie: Awards sezon 1, pilot Gali, Wrapped, START GALI, zakończenie wszystkich kategorii i zamknięcie sezonu. Jeżeli Wrapped nadal nie działa, nie resetować sezonu — można ominąć Wrapped i uruchomić START GALI, kiedy pilot odpowiada. Wysłać logi R49 Wrapped oraz odpowiedź health.
7. APK zbudować później przy użyciu dotychczasowego konta Expo i klucza podpisującego. Backend działa również ze starszymi klientami.

Sezon 2 rozpoczyna się dopiero po istniejącej operacji zamknięcia sezonu (po zakończeniu Gali). Restart ani hotfix nie zamykają sezonu za użytkownika.
