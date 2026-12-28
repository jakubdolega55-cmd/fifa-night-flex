# Handoff FIFA Night Flex R49 — 2026-12-28

R49 to hotfix stabilności na pełnym R48 (17.12.2026), wersja 1.1.3, Android V16. Szczegóły przyczyny, modyfikacji i bezpiecznego wdrożenia: CHECKPOINT_2026-12-28_GALA_WRAPPED_STABILITY_R49.md.

## Kod

- database.py: cache w statusie idle Gali, mniej odczytów i wspólna lista aliasów/rosterów w Awards, brak zagnieżdżonego połączenia przy pustym sezonie.
- mobile_api.py: łączenie równoległych odczytów Gali, szybki niezależny health, znacznik R49 i log czasu Wrapped.
- night_wrapped.py: zabezpieczenie niespójnego rekordu ELO.
- ui.py: sekwencyjny polling telewizora, z timeoutem.
- mobile/App.tsx, mobile/src/AwardsScreen.tsx, mobile/src/api.ts: dostępność zakładek, ograniczenie zapytań i timeouty, komunikaty błędów.
- tests/gala_poll_r49_smoke.py: regresja współbieżności, cache i health.

## Publikacja

Patch nakładać na kod R48. Pełny ZIP służy jako kopia projektu, nie jako kopia danych Neon. Wdrożyć najpierw API i zweryfikować revision=R49 w health, następnie PWA i Streamlit. APK build na Windows zgodnie z APK_BUILD_WINDOWS_R49.md. Nie zmieniać ustawień bazy, hasła sterowania, token secret, identyfikatora Androida ani klucza EAS.

Status testów: TEST_STATUS.txt. Rzeczywistej wydajności produkcyjnej bazy i urządzeń nie zweryfikowano; nie ma dostępu do produkcyjnego Render/Neon. Nie wykonywano zamykania sezonu w rzeczywistych danych.
