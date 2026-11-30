# FIFA NIGHT FLEX — handoff R35

Baza: pełne R35 (R34 + wykresy, historia turniejowa, ranking i rzadkość odznak). 1.1.3 / Android V15. Szczegóły i ograniczenia: CHECKPOINT_2026-11-30_PLAYER_STATS_R35.md. Stabilizacja Summary i synchronizacji: CHECKPOINT_2026-11-30_STABILITY_R34.md. Zachować wcześniejsze decyzje i checkpointy.

Następny duży pakiet R36: backup i test odtworzenia, pełna regresja (w tym poprawa nieaktualnych testów), dokumentacja i finalny build po weryfikacji na realnych urządzeniach. Nie wdrażać H2H, Wrapped ani dodatkowych powiadomień. Brak migracji schematu w R35; nie modyfikować danych produkcyjnych przy testach. R34 wymaga równoczesnego wdrożenia API i klientów dla nowego zapisu Summary.
