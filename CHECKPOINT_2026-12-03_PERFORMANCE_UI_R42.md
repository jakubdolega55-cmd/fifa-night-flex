# R42 — Wydajność, porównanie i Pogromca faworytów
Baza R41; aplikacja 1.1.3 / Android versionCode 16. Zmiany w API, PWA/APK i Streamlit. Bez zmian schematu i danych produkcyjnych.

## Zmiany
- Pogromca faworytów: zwycięstwo nad rywalem o co najmniej 50 ELO wyższym PRZED meczem (wcześniej 75). Bieżące klasyfikacje są przeliczane z oficjalnej historii sezonu; zamknięte snapshoty sezonów nie są modyfikowane. Pozostałe klasyfikacje, K, DNA, pas, odznaki, finanse i zasady dwumeczu pozostają bez zmian.
- Profil DNA: usunięto przycisk i opis „Jak liczymy” w obu klientach. Wzory, radar, styl i punkty bez zmian.
- Porównanie: nazwy i liczby w pozostałych kategoriach neutralne; tylko korzystniejsza wartość na zielono. Niższe xGA, stracone gole, porażki, kartki czy pozycja ELO są lepsze. Remisy, brak danych, liczby występów, posiadanie, próbka i inne neutralne konteksty bez wyróżniania. W DNA pozostają dwa kolory identyfikujące wykresy. Pole `better` zwraca backend; HTML w Streamlit jest escapowany.
- Awards: usunięto niewykorzystywane wyliczanie miejsc turniejowych; lokalny memo cache rozpoznawania nazw strzelców tylko podczas pojedynczego obliczenia. W metadanych sezonu zwracany jest lekki warunek widoczności Gali, bez uruchamiania pełnego obliczenia Awards na potrzeby nawigacji. Pełne sprawdzenie gotowości Gali pozostaje przy uruchomieniu. W Streamlit status zamknięcia sezonu pobierany bez ponownego liczenia Awards.
- API: wspólny odczyt oficjalnych meczów dla ELO i pasa na rankingu; gablota korzysta z już wyliczonych odznak i nagród w tym samym żądaniu profilu.
- PWA/APK: pamięć RAM odczytów wyłącznie statystycznych przez 10 sekund od odpowiedzi, maksymalnie 40 wpisów, łączenie równoległych identycznych odczytów. Własne operacje modyfikujące i ręczne odświeżenie czyszczą cache; starsze odpowiedzi nie nadpisują wpisów. Zmiany z innego urządzenia mogą być widoczne dopiero po odświeżeniu albo po upływie TTL przy kolejnym wejściu. Cache nie obejmuje LIVE, Gali, finansowych rozliczeń, historii, autoryzacji i zapisu/AI. Polling LIVE pozostaje 5/10 s na ekranie FIFA; poza nim nie odpytuje w tle, powrót do FIFA od razu odświeża. Ręczne odświeżenie aktualizuje bieżącą sekcję statystyk/Awards.
- Streamlit: obliczana jest tylko wybrana sekcja statystyk, zamiast wszystkich ukrytych zakładek; istniejące sekcje zachowane.

## Weryfikacja
- Celowana regresja 21/21, w tym 52/52 testów Mobile API, nowy test R42 (granica 50, remisy/brak danych i kierunek porównania, brak nadmiarowych obliczeń, współdzielone odczyty), R41 dwumecze, pas, Awards, Gala, sezon, DNA i backup.
- Test cache JS: współdzielenie, TTL, invalidacja, odrzucenie starych odpowiedzi, ponawianie po błędzie. Ścisłe typowanie samego readCache.ts, transpilacja 18/18 TS/TSX; Python py_compile; 14/14 herbów. GitHub Actions uruchomi dodatkowo verify:cache.
- Benchmark: 8 syntetycznych oficjalnych turniejów (7 bieżącego sezonu), porównanie implementacji Database R41/R42 przy identycznej logice progu 50 ELO: 70 -> 21 SELECT, 70% mniej. Payload Awards identyczny. Lokalne czasy SQLite nie są pomiarem Render/Neon.
- Brak pełnej regresji wszystkich 81 skryptów, pełnego typecheck całego projektu Expo (brak node_modules), rzeczywistego UI, EAS/APK, prawdziwego Postgresa/Neon, produkcyjnych czasów ładowania. Znany niestabilny groups6 nie był przedmiotem R42. Nie ma gwarancji konkretnego czasu pierwszego odczytu po uśpieniu Rendera.

## Wdrożenie
Zrób backup, na R41 nałóż jeden patch R41->R42. Zaktualizuj API/Render, PWA i Streamlit. Odśwież PWA po deployu. Sprawdź Awards/klasyfikacje (w szczególności próg 50), porównanie, profil DNA, powrót do LIVE i ręczne odświeżenie. APK buduj z paczki R42 poprzez ZBUDUJ_APK_1_KLIK.cmd; nie ma gotowego APK. Zachowano V16, jak w R41.
