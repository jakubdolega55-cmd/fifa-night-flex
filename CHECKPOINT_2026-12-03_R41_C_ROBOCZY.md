# R41 — checkpoint roboczy C (2026-12-03)
Baza R40 (1.1.3, V16). Cumulative R41-A+B+C. NIE WDRAŻAĆ do produkcji.

## Zmiany C
- Porównanie 68 pozycji: wybór jednej z 9 kategorii, radar dwóch graczy tylko w kategorii DNA; brakujące wartości wyświetlane jako kreski. W PWA/APK osobny modal otwierany przyciskiem z profilu, w Streamlit expander.
- Historia pasa: data, numer FIFA Night lub 1 VS 1 / Dwumecz, wynik, zmiana mistrza i drużyny w pojedynczych meczach; ograniczenie początkowej listy do 10, dalsza historia dostępna na żądanie. W profilu liczniki zdobyć, obron, rekordu serii i walk.
- Dwumecz: rzeczywisty wynik pierwszego meczu oraz wynik łączny w edytorze i na kartach; wynik rewanżu pozostaje niezależny. Karne opisane jako karne całego dwumeczu. Poprawiona prezentacja końca dwumeczu w aplikacji mobilnej, Streamlit i TV oraz archiwum. Nazwy w historii i szczegółach gracza rozróżniają dwumecz od zwykłego 1 VS 1.
- ELO i pas na kartach TERAZ/NEXT, także Streamlit TV. Prognoza ELO dotyczy zwycięstwa w pojedynczym meczu; pas w dwumeczu rozstrzyga się po rewanżu.
- Naprawiono przypisanie wygranych serii karnych i Ice Cold: zwycięzca serii rozstrzygającej dwumecz nie musi być zwycięzcą rewanżu. Brak nowych odznak.
- Istniejąca pomoc Real Madryt nie jest dostępna w dwumeczu, bo gracze zamieniają drużyny; backend odrzuca ten wybór. W UI mobilnym usunięto ją z dodatkowych sugestii dla dwumeczu. Bez zmian systemu zwykłego 1 VS 1.
- Nowe pola API są addytywne; stary klient może nadal obsługiwać pojedyncze mecze, ale nie ma UI potrzebnego do poprawnego rozstrzygnięcia dwumeczu. Po wdrożeniu nowego API używać nowej PWA/APK do dwumeczów.

## Testy faktycznie wykonane
9/9 skryptów PASS: competition_r41_c_smoke, competition_r41_b_smoke, mobile_api_smoke (52/52), summary_stability_r34_smoke, achievement_badges_r27_smoke, achievement_badge_context_r30_smoke, player_recent_matches_r33_smoke, streamlit_auto_tournament_compact_tv_smoke, team_visuals_live_form_smoke. C uruchamia również test A i sprawdza zamianę drużyn w kontekście AI i strzelców, niezależne Summary/Events obu meczów, błędne karne, wynik łączny, prawidłowe naliczenie wygranej serii, archiwum, undo rewanżu oraz kompatybilny format pojedynczy. Uruchomiono wyizolowaną funkcję prezentacji wyniku Streamlit ze stubem. Python py_compile czterech zmienionych modułów PASS (istniejące ostrzeżenie o escape w ui.py). Transpilacja wszystkich 16 TS/TSX w mobile/src PASS, nie jest to pełna kontrola typów.

## Pozostałe ograniczenia / D
Nie uruchomiono rzeczywistego UI (brak Streamlit i zależności Expo w tym środowisku), pełnej regresji, pełnego TypeScript check, buildu APK, prawdziwego odczytu AI ani Postgres/Neon. Testy na izolowanej lokalnej SQLite. Na etapie D sprawdzić pełną regresję porcjami, pakiety i dokumentację, uwzględnić ograniczenia builda i przed wdrożeniem sprawdzić nową PWA. ELO na kartach przed meczem działa; dodatkowy widok zmiany ELO bezpośrednio po meczu nie został jeszcze dodany (zmiana pozostaje w historii gracza). Nie wykonywać wdrożenia checkpointu C.

## Odtworzenie
ZIP zawiera tylko pliki różniące się od czystego R40 (A+B+C) oraz dokumentację. Nałożyć na lokalną kopię R40; zastępuje checkpoint B. Nie zawiera danych, sekretów ani zduplikowanego katalogu bazowego.
