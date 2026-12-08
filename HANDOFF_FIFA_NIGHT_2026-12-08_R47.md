# Handoff R47

# R47 — zbiorczy zapis laureatów Awards (1.1.3 V16)
Baza: pełne R46. Zmiany tylko w panelu organizatora Streamlit i database.py.

- Cztery istniejące grupy Awards mają po jednym formularzu i przycisku ZAPISZ PULĘ. Do wyboru TOP 3 jak wcześniej, z opcją pustą (bez wyboru / usuń zapisany wybór). Nieprzyznane nagrody nie są automatycznie przyznawane. Istniejący laureat poza aktualnym TOP 3 jest zachowywany domyślnie.
- Zapis puli jest jedną transakcją i jednym upsertem ustawienia wyborów; pozostawia pozostałe pule i timestampy niezmienionych wyborów. Brak zmian nie powoduje zapisu. Sprawdza sezon i stan zapisanych wyborów, odrzuca błędną pulę i przestarzałe dane. Klucze formularzy zależą od zapisanych wyborów, aby po resecie nie odtworzyć starych wartości widżetów. Liczniki statuetek pokazują zapisane wybory, odświeżane po zapisie puli; nie liczą roboczych wyborów w formularzu.
- Nie zmieniono zasad Awards, TOP 3, przebiegu Gali, resetu, zamykania sezonu, meczów ani klienta PWA/APK. Dotychczasowy klient kompatybilny; brak potrzeby nowego APK. Wystarczy aktualizacja Streamlit po nałożeniu patcha na R46. Render API może zostać wdrożone normalnie z tego samego repozytorium.

Testy lokalne SQLite: awards_pool_r47_smoke.py, awards_admin_controls_r32_smoke.py, awards_season_close_smoke.py, awards_cache_r43_smoke.py, gala_backend_smoke.py, gala_closeout_smoke.py, gala_counters_smoke.py, mobile_awards_season_smoke.py, py_compile app.py/database.py: PASS. Nowy test sprawdza realny zapis DB, rollback, konflikt, sezon, jedno wywołanie zapisu, zachowanie innych pul i wykonanie dokładnego fragmentu interfejsu ze stubem Streamlit. Nie wykonano testu w rzeczywistym Streamlit (brak biblioteki), PostgreSQL ani pełnej regresji. Nie modyfikowano produkcyjnej bazy.

Weryfikacja użytkownika: odblokować wybór laureatów w Streamlit, wybrać kilka kategorii w jednej puli, zapisać, sprawdzić licznik i zachowanie innych pul. Sprawdzić również usunięcie wyboru przez opcję pustą i ponowne wejście. Próbę Gali wykonywać wyłącznie w trybie testowym.

Poprzedni checkpoint: HANDOFF_FIFA_NIGHT_2026-12-07_R46.md.
