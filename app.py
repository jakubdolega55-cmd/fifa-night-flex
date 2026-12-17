from __future__ import annotations
from night_live import live_analysis

import html
import hashlib
import json
from backup_data import snapshot as backup_snapshot
import os
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components

from database import (
    Database, AWARD_DISPLAY_ORDER, AWARD_PRIORITY_GROUPS, CLASSIFICATION_DISPLAY_ORDER, DIRECT_PLAYER_AWARD_KEYS, PLAYER_NOMINATION_KEYS, AWARD_ENGRAVINGS, PHYSICAL_TROPHY_COUNT, award_trophy_player_ids, GALA_TEST_MODE,
)
from export_utils import generate_summary_png, generate_settlement_png, generate_awards_png, generate_year_summary_png
from logic import BASE_TEAMS, FIXED_TEAMS, SIX_TEAMS, SEVEN_TEAMS, EIGHT_TEAMS, FORMAT_LABELS, FORMAT_MATCH_COUNTS, GAME_VERSIONS, normalize_game_version, normalize_team_mode, effective_team_mode, allowed_teams, fixed_teams_for_version, real_helper_available
from ui import (hero, inject_css, render_wheel, render_structure_draw, render_draft_order, standings_df, result_text,
                render_double5_mid_draw, render_double7_combined_draw, render_double_wb_pairing_draw, render_playoff_reveal, render_synced_setup_tv, render_visible_pair_draw, render_tiebreak_draw,
                render_awards_gala_tv)
from team_visuals import team_visual_html



def fmt_history_datetime(value):
    """Format stored UTC ISO timestamps for the FIFA Night history timeline in Poland time."""
    raw=str(value or "").strip()
    if not raw:
        return "—"
    try:
        dt=datetime.fromisoformat(raw.replace("Z","+00:00"))
        if dt.tzinfo is None:
            dt=dt.replace(tzinfo=timezone.utc)
        dt=dt.astimezone(ZoneInfo("Europe/Warsaw"))
        return dt.strftime("%d.%m.%Y %H:%M")
    except Exception:
        # Older/manual rows may contain only YYYY-MM-DD. Preserve them instead of failing the page.
        return raw[:16].replace("T"," ") or "—"

st.set_page_config(page_title="FIFA Night Flex",page_icon="⚽",layout="wide",initial_sidebar_state="collapsed")
inject_css(); db=Database()
MOBILE_API_PUBLIC_URL=str(os.getenv("MOBILE_API_PUBLIC_URL") or "https://fifa-night-api.onrender.com").rstrip("/")
SETUP_PHASES={"draft_order","team_draft","team_draw","structure_draw"}
if not st.session_state.get("_flex_schema_ready"):
    db.init_schema(); st.session_state._flex_schema_ready=True


def esc(x):return html.escape(str(x or ""))
def format_option(x):return f"{FORMAT_LABELS[x]} • {FORMAT_MATCH_COUNTS[x]}"
def pln_cents(cents:int)->str:
    return f"{int(cents or 0)/100:.2f}".replace(".",",")
def pln_value(value:float)->str:
    return f"{float(value or 0):.2f}".replace(".",",")
def rr():st.rerun()
def rf():st.rerun(scope="fragment")

def render_standings_block(tables:dict) -> None:
    """Render league/group/Swiss tables without assuming A/B keys."""
    if not tables:
        return
    if "L" in tables:
        st.markdown("#### 📊 Tabela ligowa")
        st.dataframe(standings_df(tables["L"]),hide_index=True,use_container_width=True)
        return
    if "S" in tables:
        st.markdown("#### 🇨🇭 Tabela Swiss")
        st.dataframe(standings_df(tables["S"]),hide_index=True,use_container_width=True)
        return
    groups=[g for g in ("A","B","C") if g in tables]
    if groups:
        cols=st.columns(len(groups))
        for col,g in zip(cols,groups):
            with col:
                st.markdown(f"#### Grupa {g}")
                st.dataframe(standings_df(tables[g]),hide_index=True,use_container_width=True)
    if "F3" in tables:
        st.markdown("#### 🏁 Final Three")
        st.dataframe(standings_df(tables["F3"]),hide_index=True,use_container_width=True)


@st.cache_data(ttl=30,show_spinner=False)
def official_player_names_cached():
    return db.official_player_names()

@st.cache_data(ttl=30,show_spinner=False)
def wildcard_team_suggestions_cached():
    return db.wildcard_team_suggestions()

@st.cache_data(show_spinner=False)
def tournament_summary_png_cached(bundle:dict, summary:dict, official_no:int|None):
    return generate_summary_png(bundle, summary, FORMAT_LABELS, official_no)

def render_tournament_status_control(t:dict, loc:str):
    is_test=bool(int(t.get("is_test") or 0))
    current="🧪 Testowy" if is_test else "🏆 Oficjalny"
    stake=float(t.get("stake_per_player") or 0)
    stake_label=f" • 💰 {pln_value(stake)} zł/os." if stake>0 else ""
    if t.get("format_key")=="duel1v1":
        with st.expander(f"⚙️ Status meczu • ⚔️ Oficjalny{stake_label}",expanded=False):
            st.caption("Mecz 1 vs 1 jest zawsze oficjalny. Stawka jest opcjonalna i nie zmienia statusu meczu.")
        return
    with st.expander(f"⚙️ Status turnieju • {current}{stake_label}",expanded=False):
        st.caption("Status można zmienić bez resetowania turnieju. Wyniki, drabinka i strzelcy zostają bez zmian. Po zakończeniu status decyduje, czy rozgrywka liczy się do oficjalnych statystyk.")
        if is_test:
            st.info("🏆 Zmiana turnieju testowego na oficjalny wymaga hasła i jednocześnie włącza sterowanie na tym urządzeniu.")
            with st.form(f"promote_official_{loc}_{t['id']}"):
                pwd=st.text_input("Hasło administratora",type="password",key=f"promote_pwd_{loc}_{t['id']}")
                go=st.form_submit_button("🏆 ZMIEŃ NA OFICJALNY",use_container_width=True)
            if go:
                if not admin_ok(pwd):
                    st.error("Nieprawidłowe hasło.")
                else:
                    db.set_test_mode(t["id"],False)
                    st.session_state._controller_access=True
                    st.session_state.awards_admin_ok=True
                    official_player_names_cached.clear()
                    tournament_summary_png_cached.clear()
                    st.success("Turniej jest oficjalny. Sterowanie na tym urządzeniu zostało włączone.")
                    rr()
        else:
            if st.button("Zmień na testowy",use_container_width=True,key=f"mode_{loc}_{t['id']}_0"):
                db.set_test_mode(t["id"],True)
                official_player_names_cached.clear()
                tournament_summary_png_cached.clear()
                rr()

def admin_password():
    value=os.getenv("ADMIN_PASSWORD")
    if value:return value
    try:return str(st.secrets.get("ADMIN_PASSWORD") or "")
    except Exception:return ""

def admin_ok(value):
    secret=admin_password()
    return bool(secret) and str(value)==secret

def controller_access() -> bool:
    """Whether this browser session may change tournament data."""
    return bool(st.session_state.get("_controller_access",False))


def fifa_night_api_url() -> str:
    """Backend address is stable; env/Secrets can still override it if we ever migrate Render."""
    value = str(os.getenv("FIFA_NIGHT_API_URL") or "").strip()
    if not value:
        try:
            value = str(st.secrets.get("FIFA_NIGHT_API_URL") or "").strip()
        except Exception:
            value = ""
    return (value or "https://fifa-night-api.onrender.com").rstrip("/")


def render_vision_ocr_test():
    st.divider()
    st.markdown("### 🧪 Test rozpoznawania EA FC — OCR / AI")
    st.caption("Prototyp: wysyła tyle screenów z zakładki Wydarzenia, ile potrzeba. Nic nie zapisuje do Neona.")
    if not controller_access():
        st.info("Włącz sterowanie na tym urządzeniu, aby korzystać z testu.")
        return
    if not admin_password():
        st.error("Brak ADMIN_PASSWORD w Streamlit Secrets.")
        return

    api_url = fifa_night_api_url()

    provider_label = st.selectbox(
        "Sposób analizy",
        [
            "Google OCR — darmowy baseline",
            "OpenAI GPT-5.6 Luna — vision",
            "Gemini 3.8 Flash — vision",
            "Gemini 3.7 Flash — vision",
            "Gemini 3.6 Flash — vision",
            "Gemini 3.5 Flash-Lite — vision",
        ],
        key="vision_test_provider",
    )
    provider_map = {
        "Google OCR — darmowy baseline": "google_ocr",
        "OpenAI GPT-5.6 Luna — vision": "openai_luna",
        "Gemini 3.8 Flash — vision": "gemini_38_flash",
        "Gemini 3.7 Flash — vision": "gemini_37_flash",
        "Gemini 3.6 Flash — vision": "gemini_36_flash",
        "Gemini 3.5 Flash-Lite — vision": "gemini_35_flash_lite",
    }
    provider = provider_map[provider_label]

    uploaded = st.file_uploader(
        "Dodaj screeny ekranu Wydarzenia EA FC (tyle, ile potrzeba)",
        type=["jpg", "jpeg", "png", "webp"],
        accept_multiple_files=True,
        key="vision_test_images",
    )
    if uploaded:
        shown = uploaded
        cols = st.columns(min(3, len(shown)))
        for idx, item in enumerate(shown):
            with cols[idx % len(cols)]:
                st.image(item, caption=f"{idx+1}. {item.name}", use_container_width=True)

    go = st.button("🔍 ANALIZUJ", type="primary", use_container_width=True, key="vision_test_go")
    if not go:
        return
    if not api_url:
        st.error("Brak skonfigurowanego adresu FastAPI.")
        return
    files = uploaded if uploaded else []
    if not files:
        st.error("Dodaj co najmniej jedno zdjęcie.")
        return

    multipart = []
    for item in files:
        mime = item.type or "image/jpeg"
        multipart.append(("images", (item.name, item.getvalue(), mime)))

    spinner = {
        "google_ocr": "Google Vision odczytuje tekst...",
        "openai_luna": "OpenAI analizuje wydarzenia i ikony...",
        "gemini_38_flash": "Gemini 3.8 Flash analizuje wydarzenia i ikony...",
        "gemini_37_flash": "Gemini 3.7 Flash analizuje wydarzenia i ikony...",
        "gemini_36_flash": "Gemini 3.6 Flash analizuje wydarzenia i ikony...",
        "gemini_35_flash_lite": "Gemini 3.5 Flash-Lite analizuje wydarzenia i ikony...",
    }[provider]
    started = time.perf_counter()
    with st.spinner(spinner):
        try:
            response = requests.post(
                f"{api_url}/api/v1/vision/test-scan",
                files=multipart,
                data={"provider": provider},
                headers={"X-Admin-Password": admin_password()},
                timeout=75,
            )
        except requests.RequestException as exc:
            st.error(f"Nie udało się połączyć z FastAPI: {exc}")
            return
    roundtrip = time.perf_counter() - started
    try:
        data = response.json()
    except Exception:
        data = None
    if not response.ok:
        detail = data.get("detail") if isinstance(data, dict) else response.text[:700]
        st.error(f"Błąd API ({response.status_code}): {detail}")
        return

    model = str(data.get("model") or data.get("provider") or "")
    provider_time = int(data.get("processing_time_ms") or 0) / 1000
    st.success(f"Gotowe • {model} • cały request: {roundtrip:.2f} s • provider: {provider_time:.2f} s")

    if provider == "google_ocr":
        st.caption("Google OCR pokazuje tylko tekst. Nie rozumie pewnie ikon gola/kartki/zmiany — traktujemy go jako darmowy punkt odniesienia.")
        for image in data.get("images") or []:
            st.markdown(f"#### Zdjęcie {image.get('image_index')} — {image.get('filename')}")
            if image.get("google_error"):
                st.error(str(image.get("google_error")))
            raw = str(image.get("raw_text") or "").strip()
            if raw:
                st.text_area(
                    "Surowy tekst OCR",
                    value=raw,
                    height=260,
                    key=f"vision_raw_{image.get('image_index')}_{len(raw)}",
                )
                st.caption(f"Wykryte elementy tekstowe: {image.get('detected_items', 0)}")
            else:
                st.warning("Google Vision nie odczytał tekstu z tego zdjęcia.")
        return

    result = data.get("result") or {}
    score_left = result.get("score_left")
    score_right = result.get("score_right")
    left_label = result.get("left_label") or "Lewa strona"
    right_label = result.get("right_label") or "Prawa strona"
    if score_left is not None and score_right is not None:
        st.markdown(f"## {left_label} **{score_left} : {score_right}** {right_label}")
    else:
        st.warning("Model nie odczytał jednoznacznie wyniku.")

    events = result.get("events") or []
    goal_types = {"normal_goal", "penalty_goal", "own_goal"}
    goals = [e for e in events if e.get("event_type") in goal_types]
    other = [e for e in events if e.get("event_type") not in goal_types]

    st.markdown("#### ⚽ Rozpoznane bramki")
    if goals:
        for e in goals:
            minute = e.get("minute_label") or (str(e.get("minute")) + "'" if e.get("minute") is not None else "?")
            credited = e.get("credited_side")
            side = "⬅️" if credited == "left" else "➡️" if credited == "right" else "❔"
            imgs = ",".join(str(x) for x in (e.get("image_indices") or []))
            typ = e.get("event_type")
            if typ == "own_goal":
                who = e.get("own_goal_by") or "nieznany zawodnik"
                label = f"**SAMOBÓJ** ({who})"
            elif typ == "penalty_goal":
                label = f"**{e.get('player') or '?'}** (karny)"
            else:
                label = f"**{e.get('player') or '?'}**"
            st.write(f"{side} {label} — {minute} • pewność: {e.get('confidence')} • zdj. {imgs}")
    else:
        st.info("Model nie rozpoznał żadnej widocznej bramki.")

    validation = result.get("goal_validation") or {}
    if validation.get("status") == "complete":
        st.success(
            f"✅ Bramki zgadzają się z wynikiem: "
            f"{validation.get('recognized_left')}:{validation.get('recognized_right')} "
            f"({validation.get('recognized_goal_events')} zdarzeń bramkowych)."
        )
    elif validation.get("status") == "missing_goals":
        st.warning(
            "⚠️ Nie mamy kompletu bramek. "
            f"Brakuje: lewa strona {validation.get('missing_left')}, "
            f"prawa strona {validation.get('missing_right')}. Dodaj kolejne zdjęcia lub sprawdź odczyt."
        )
    elif validation.get("status") == "overcount":
        st.error("⚠️ Rozpoznano więcej bramek niż wskazuje wynik — wymagany ręczny przegląd / deduplikacja.")
    elif validation.get("status") == "needs_review":
        st.warning("⚠️ Co najmniej jednej bramki nie udało się jednoznacznie przypisać do strony.")

    with st.expander("Inne rozpoznane wydarzenia", expanded=True):
        if other:
            for e in other:
                minute = e.get("minute_label") or (str(e.get("minute")) + "'" if e.get("minute") is not None else "?")
                related = f" / {e.get('related_player')}" if e.get("related_player") else ""
                st.write(f"{minute} • {e.get('event_type')} • {e.get('player') or '?'}{related} • {e.get('side')} • {e.get('confidence')}")
        else:
            st.write("Brak innych wydarzeń.")

    # Komplet wszystkich kartek/zmian jest tylko informacją diagnostyczną.
    # O tym, czy potrzebujemy kolejnych screenów do wyniku, decyduje walidacja bramek powyżej.
    if validation.get("status") != "complete":
        if result.get("needs_more_images"):
            st.caption("Model widzi, że lista wydarzeń może być przewinięta / niepełna.")
    elif not result.get("event_list_complete"):
        st.caption("Lista wszystkich kartek/zmian może być niepełna, ale komplet bramek zgadza się z wynikiem.")

    notes = result.get("notes") or []
    if notes:
        st.caption("Uwagi modelu: " + " | ".join(str(x) for x in notes))

    usage = data.get("usage") or {}
    if provider == "openai_luna":
        st.caption(
            f"Tokeny: input {usage.get('input_tokens', 0)}, output {usage.get('output_tokens', 0)} • "
            f"szacowany koszt tego wywołania: ${float(data.get('estimated_cost_usd') or 0):.6f}"
        )
    else:
        paid_cost = data.get("paid_tier_estimated_cost_usd")
        cost_text = (
            f"szacunek dla płatnego tieru: ${float(paid_cost):.6f}"
            if paid_cost is not None
            else "koszt płatnego tieru: nie liczony w tym teście"
        )
        st.caption(
            f"Tokeny: input {usage.get('input_tokens', 0)}, odpowiedź {usage.get('answer_tokens', 0)}, thinking {usage.get('thinking_tokens', 0)} • "
            f"{cost_text}; na Gemini może obowiązywać free tier."
        )

    with st.expander("Surowy JSON modelu"):
        st.json(result)

def render_team_mode_settings():
    current=db.team_mode_setting()
    st.markdown("### 🏳️ Tryb drużyn dla nowych rozgrywek")
    st.caption("Domyślnie FIFA Night zawsze działa na klubach. Reprezentacje są dostępne tylko w EA FC 27; EA FC 26 zawsze używa klubów.")
    if controller_access():
        choice=st.segmented_control(
            "Pula drużyn",
            ["Kluby","Reprezentacje"],
            default="Reprezentacje" if current=="national" else "Kluby",
            key="settings_team_mode",
        ) or ("Reprezentacje" if current=="national" else "Kluby")
        selected="national" if choice=="Reprezentacje" else "clubs"
        if selected!=current:
            db.set_team_mode(selected)
            st.success("Tryb nowych rozgrywek ustawiony na reprezentacje." if selected=="national" else "Tryb nowych rozgrywek ustawiony na kluby.")
            rr()
    else:
        st.info("Aktualnie: **Reprezentacje (tylko FC27)**." if current=="national" else "Aktualnie: **Kluby**.")
        st.caption("Zmiana jest dostępna po włączeniu sterowania.")


def render_fc27_real_ban_settings():
    st.markdown("### 🚫 Real Madryt — opcjonalny ban w EA FC 27")
    current=db.fc27_real_banned_setting()
    if current:
        st.warning("Ban jest WŁĄCZONY dla nowych turniejów FC27 (kluby): Manchester City jest na kole zamiast Realu.")
        st.caption("Koło: Manchester City • PSG • Bayern Monachium • FC Barcelona • Arsenal. Real nie może wtedy wejść również jako Wild Card. Przy tym wariancie PSG i Barcelona zachowują handicap „mocnej drużyny”.")
        action_label="✅ PRZYWRÓĆ REAL MADRYT NA KOŁO"
    else:
        st.info("Ban jest WYŁĄCZONY: Real Madryt jest na kole, a Manchester City jest pierwszym Wild Cardem.")
        action_label="🚫 ZBANUJ REAL MADRYT W FC27"
    st.caption("Zmiana dotyczy tylko nowych turniejów FC27 w trybie klubowym. Już rozpoczęte turnieje zachowują swoją pulę.")
    if not admin_password():
        st.error("Brak ADMIN_PASSWORD w Streamlit Secrets. Nie można zmienić tej opcji.")
        return
    with st.form("fc27_real_ban_settings_form"):
        pwd=st.text_input("Hasło administratora",type="password",key="settings_fc27_real_ban_pwd")
        go=st.form_submit_button(action_label,use_container_width=True,type="primary")
    if go:
        if not admin_ok(pwd):
            st.error("Nieprawidłowe hasło.")
        else:
            db.set_fc27_real_banned(not current)
            wildcard_team_suggestions_cached.clear()
            st.success("Ban Realu w FC27 włączony." if not current else "Real Madryt przywrócony na koło FC27.")
            rr()


def render_fc27_real_player_handicap_settings():
    # This is deliberately a Streamlit-controller-only administrative control.
    # Do not render even a heading until the browser has taken controller access
    # with the admin password.
    if not controller_access():
        return

    st.markdown("### 🎛️ Korekta profilu losowania")
    st.caption("Indywidualne współczynniki można dodawać, zmieniać i usuwać. Lista nie ma sztucznego limitu liczby graczy.")
    if not admin_password():
        st.error("Brak ADMIN_PASSWORD w Streamlit Secrets. Nie można zmienić tej opcji.")
        return

    candidates=db.fc27_real_handicap_candidates()
    current=db.fc27_real_player_handicaps()
    names={str(x.get("id")):str(x.get("name") or "?") for x in candidates}
    counts={str(x.get("id")):int(x.get("tournament_count") or 0) for x in candidates}

    if not candidates:
        st.caption("Brak graczy z zakończoną historią oficjalnych turniejów.")
        return

    # Existing entries: edit or remove one at a time.  Keeping the row tied to
    # player ID makes nickname changes safe and avoids duplicate selections.
    if current:
        st.caption("Aktywne korekty")
        ordered=sorted(current.items(),key=lambda kv:names.get(str(kv[0]),str(kv[0])).casefold())
        for pid,pct in ordered:
            spid=str(pid)
            c1,c2,c3,c4=st.columns([1.55,1.15,.75,.75])
            with c1:
                st.markdown(f"**{names.get(spid,spid)}**")
                st.caption(f"{counts.get(spid,0)} turn.")
            with c2:
                new_pct=st.slider(
                    "Współczynnik korekcyjny",0,90,int(pct),5,format="%d%%",
                    key=f"settings_profile_pct_{spid}",label_visibility="collapsed",
                )
            with c3:
                if st.button("💾 Zapisz",key=f"settings_profile_save_{spid}",use_container_width=True):
                    updated=dict(current)
                    if int(new_pct)>0: updated[spid]=int(new_pct)
                    else: updated.pop(spid,None)
                    try:
                        db.set_fc27_real_player_handicaps(updated)
                        st.success("Zapisano korektę profilu losowania.")
                        rr()
                    except ValueError as e:
                        st.error(str(e))
            with c4:
                if st.button("🗑️ Usuń",key=f"settings_profile_delete_{spid}",use_container_width=True):
                    updated=dict(current); updated.pop(spid,None)
                    db.set_fc27_real_player_handicaps(updated)
                    st.success("Usunięto korektę profilu.")
                    rr()
    else:
        st.info("Brak indywidualnych korekt profilu.")

    available=[str(x.get("id")) for x in candidates if str(x.get("id")) not in current]
    if available:
        with st.form("fc27_real_player_handicap_add_form",clear_on_submit=False):
            st.caption("Dodaj kolejną korektę")
            c1,c2=st.columns([1.55,1])
            with c1:
                pid=st.selectbox(
                    "Gracz",available,
                    format_func=lambda x:f"{names.get(str(x),str(x))} ({counts.get(str(x),0)} turn.)",
                    key="settings_profile_add_pid",
                )
            with c2:
                pct=st.slider(
                    "Współczynnik korekcyjny",5,90,50,5,format="%d%%",
                    key="settings_profile_add_pct",
                )
            go=st.form_submit_button("➕ DODAJ KOREKTĘ",use_container_width=True,type="primary")
        if go:
            try:
                updated=dict(current); updated[str(pid)]=int(pct)
                db.set_fc27_real_player_handicaps(updated)
                st.success("Dodano korektę profilu losowania.")
                rr()
            except ValueError as e:
                st.error(str(e))
    else:
        st.caption("Wszyscy gracze z historią oficjalnych turniejów mają już przypisaną korektę.")


def render_access_settings():
    st.subheader("⚙️ Ustawienia dostępu")
    if controller_access():
        st.success("🎮 To urządzenie ma włączone sterowanie FIFA Night.")
        st.caption("Możesz tworzyć oficjalne FIFA Night, losować, wpisywać wyniki oraz korzystać z pozostałych funkcji edycyjnych. Mecz 1 vs 1 jest zawsze oficjalny i można go prowadzić także bez sterowania. Operacje szczególnie wrażliwe, takie jak kasowanie historii, nadal wymagają osobnego potwierdzenia hasłem.")
        if st.button("📺 WYŁĄCZ STEROWANIE NA TYM URZĄDZENIU",use_container_width=True,key="controller_disable"):
            st.session_state.pop("_backup_data_r36",None)
            st.session_state._controller_access=False
            st.session_state.awards_admin_ok=False
            st.session_state.start_view="stats"
            st.session_state.viewer_view="📺 LIVE"
            st.session_state.public_view="fifa"
            rr()
    else:
        st.info("📺 To urządzenie działa bez sterowania. Możesz przeglądać dane, uruchamiać i prowadzić turnieje testowe oraz grać oficjalne 1 vs 1. Do rozpoczęcia oficjalnego turnieju FIFA Night potrzebne jest sterowanie.")
        if not admin_password():
            st.error("Brak ADMIN_PASSWORD w Streamlit Secrets. Nie można włączyć sterowania.")
            return
        with st.form("controller_unlock_form"):
            pwd=st.text_input("Hasło administratora",type="password",key="controller_unlock_pwd")
            go=st.form_submit_button("🎮 WŁĄCZ STEROWANIE NA TYM URZĄDZENIU",type="primary",use_container_width=True)
        if go:
            if admin_ok(pwd):
                st.session_state._controller_access=True
                st.session_state.awards_admin_ok=True
                st.session_state.start_view="fifa"
                st.success("Sterowanie włączone.")
                rr()
            else:
                st.error("Nieprawidłowe hasło.")
        st.caption("Dostęp jest zapamiętany w bieżącej sesji przeglądarki. Po zamknięciu sesji, ponownym otwarciu aplikacji lub jej wybudzeniu może być potrzebne ponowne wpisanie hasła.")
    st.divider()
    render_team_mode_settings()
    st.divider()
    render_fc27_real_ban_settings()
    if controller_access():
        st.divider()
        render_fc27_real_player_handicap_settings()
    st.divider()
    render_player_rename_settings()
    st.divider()
    render_vision_ocr_test()
    render_backup_settings()


def render_backup_settings():
    if not controller_access() or not admin_password():
        st.session_state.pop("_backup_data_r36",None)
        return
    st.divider()
    with st.expander("💾 Kopia zapasowa danych"):
        st.caption("Prywatny eksport danych aplikacji, w tym historii, wyników, finansów i Awards. Przechowuj poza GitHubem. Odtwarzanie odbywa się poza aplikacją.")
        with st.form("backup_r36_form",clear_on_submit=True):
            pwd=st.text_input("Hasło administratora",type="password",key="backup_r36_password")
            prepare=st.form_submit_button("PRZYGOTUJ KOPIĘ",use_container_width=True)
        if prepare:
            st.session_state.pop("_backup_data_r36",None)
            if not admin_ok(pwd):
                st.error("Nieprawidłowe hasło.")
            else:
                try:
                    st.session_state["_backup_data_r36"]=backup_snapshot(db)
                except Exception:
                    st.error("Nie udało się przygotować kopii. Spróbuj ponownie.")
        data=st.session_state.get("_backup_data_r36")
        if data:
            st.download_button("⬇ POBIERZ KOPIĘ JSON",data=data,file_name=f"fifa-night-backup-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.json",mime="application/json",key="backup_r36_download")
            if st.button("WYCZYŚĆ PRZYGOTOWANĄ KOPIĘ",key="backup_r36_clear"):
                st.session_state.pop("_backup_data_r36",None);rr()


def render_player_rename_settings():
    st.markdown("### ✏️ Zmiana nazwy gracza")
    st.caption("Zmiana dotyczy całego profilu gracza, więc nowy nick pojawi się również przy historycznych turniejach, meczach, H2H, statystykach i AWARDS. To nie łączy dwóch różnych profili graczy.")
    if not admin_password():
        st.error("Brak ADMIN_PASSWORD w Streamlit Secrets. Zmiana nazwy jest wyłączona.")
        return
    admin_players=db.admin_players()
    if not admin_players:
        st.caption("Brak graczy w bazie.")
        return
    player_options={str(x["id"]):str(x["name"]) for x in admin_players}
    with st.form("rename_player_settings"):
        rename_pid=st.selectbox("Gracz",list(player_options),format_func=lambda x:player_options.get(str(x),str(x)),key="settings_rename_player_id")
        rename_new=st.text_input("Nowa nazwa",value=player_options.get(str(rename_pid),""),key="settings_rename_player_new")
        rename_pwd=st.text_input("Hasło administratora",type="password",key="settings_rename_player_pwd")
        rename_confirm=st.checkbox("Potwierdzam zmianę nazwy także w historii",key="settings_rename_player_confirm")
        rename_go=st.form_submit_button("✏️ ZMIEŃ NAZWĘ GRACZA",use_container_width=True)
    if rename_go:
        if not admin_ok(rename_pwd): st.error("Nieprawidłowe hasło.")
        elif not rename_confirm: st.error("Zaznacz potwierdzenie zmiany historycznej.")
        else:
            try:
                result=db.rename_player(rename_pid,rename_new)
                official_player_names_cached.clear(); tournament_summary_png_cached.clear()
                old_name=str(result.get("old_name") or ""); new_name=str(result.get("new_name") or "")
                for k in list(st.session_state.keys()):
                    if str(k).startswith("_lineup_init_"): st.session_state.pop(k,None)
                    elif str(k).startswith("p_") and isinstance(st.session_state.get(k),str) and st.session_state.get(k).strip().casefold()==old_name.strip().casefold():
                        st.session_state[k]=new_name
                if result.get("changed"): st.success(f"Zmieniono nazwę: {old_name} → {new_name}. Historia została zachowana pod nową nazwą.")
                else: st.info("Nazwa gracza nie wymagała zmiany.")
                rr()
            except ValueError as e: st.error(str(e))


def format_for(count:int)->str:
    if count==3:return "league3_final"
    if count==4:return st.session_state.get("format4","league4_final")
    if count==5:return st.session_state.get("format5","double5")
    if count==6:return st.session_state.get("format6","groups6")
    if count==7:return st.session_state.get("format7","double7")
    if count==8:return st.session_state.get("format8","groups8_sf")
    if count==9:return st.session_state.get("format9","groups9_final4")
    return st.session_state.get("format10","groups10_sf")

def start_defaults(count:int, official_names:list[str]):
    key=f"_lineup_init_{count}"
    if st.session_state.get(key):return
    vals=db.last_lineup(count)
    canonical={n.casefold():n for n in official_names}
    for i in range(count):
        field_key=f"p_{count}_{i}"
        remembered=vals[i] if i<len(vals) else ""
        matched=canonical.get(remembered.casefold()) if remembered else None
        if matched: st.session_state[field_key]=matched
        else: st.session_state.pop(field_key,None)
        st.session_state.setdefault(f"cash_{count}_{i}",True)
    st.session_state[key]=True


def render_duel_start(official_names:list[str], game_version:str="FC26", team_mode:str="clubs"):
    st.markdown("### ⚔️ Mecz 1 vs 1")
    st.caption("Ręczny wybór graczy i drużyn. 1v1 liczy się do H2H, formy i statystyk meczowych, ale nie do tytułów ani statystyk turniejowych.")
    team_mode=effective_team_mode(game_version,team_mode)
    real_banned=db.fc27_real_banned_setting() if normalize_game_version(game_version)=="FC27" and team_mode=="clubs" else False
    team_options=list(dict.fromkeys(
        fixed_teams_for_version(game_version,team_mode,real_banned)
        + db.wildcard_team_suggestions(game_version,team_mode,real_banned)
        
    ))
    if real_helper_available(game_version,team_mode) and "Real Madryt" not in team_options:
        team_options.append("Real Madryt")
    with st.form("create_duel_form"):
        two_leg=st.radio("Format",["Pojedynczy mecz","Dwumecz"],horizontal=True)=="Dwumecz"
        c1,c2=st.columns(2)
        with c1:
            p1=st.selectbox("Gracz 1",official_names,index=None,accept_new_options=True,placeholder="Wpisz nick lub wybierz",key="duel_p1")
            t1=st.selectbox("Drużyna gracza 1",team_options,index=None,accept_new_options=True,placeholder="Wpisz lub wybierz drużynę",key="duel_t1")
            cash1=st.checkbox("💰 Gra za kasę",value=True,key="duel_cash1")
        with c2:
            p2=st.selectbox("Gracz 2",official_names,index=None,accept_new_options=True,placeholder="Wpisz nick lub wybierz",key="duel_p2")
            t2=st.selectbox("Drużyna gracza 2",team_options,index=None,accept_new_options=True,placeholder="Wpisz lub wybierz drużynę",key="duel_t2")
            cash2=st.checkbox("💰 Gra za kasę",value=True,key="duel_cash2")
        stake=st.number_input("💰 Stawka na osobę (zł)",min_value=0.0,step=5.0,format="%.2f",value=float(db.last_stake()),key="duel_stake")
        st.caption("Stawka za cały pojedynek (także dwumecz). Jeśli choć jedna osoba odznaczy „Gra za kasę”, pojedynek będzie bezpłatny.")
        st.info("⚔️ Każdy mecz 1 vs 1 jest oficjalny. Może być grany za kasę albo bez stawki i nie wymaga przejęcia sterowania.")
        go=st.form_submit_button("⚔️ UTWÓRZ MECZ 1 VS 1",type="primary",use_container_width=True)
    if go:
        try:
            db.create_duel([p1,p2],[t1,t2],False,stake,[cash1,cash2],game_version,team_mode,two_leg=two_leg)
            st.session_state.pop("last_spin",None);rr()
        except ValueError as e:st.error(str(e))



def render_pending_goal_milestones(compact:bool=False):
    data=db.global_milestones();pending=data.get("pending_goal_scorers") or []
    if not pending:return
    item=pending[0];m=item.get("match") or {};key=str(item.get("key") or "")
    title=str(item.get("title") or "Jubileuszowy gol")
    exp_label=f"⚽ Do uzupełnienia: {title}" if len(pending)==1 else f"⚽ Do uzupełnienia: {len(pending)} jubileuszowe gole"
    with st.expander(exp_label,expanded=not compact):
        st.warning(f"**{title}** padł w meczu **{item.get('detail','—')}**. W bazie znamy liczbę goli strzelców, ale nie kolejność bramek — wskaż autora jubileuszowego gola.")
        candidates=item.get("candidates") or []
        cand_map={}
        for i,c in enumerate(candidates):
            cid=f"cand_{i}"
            cand_map[cid]=c
        with st.form(f"goal_milestone_{key}"):
            if cand_map:
                choice=st.selectbox("Strzelec",list(cand_map),format_func=lambda x:f"{cand_map[x].get('scorer_name')} — {cand_map[x].get('player_name')} • {cand_map[x].get('team') or '—'} ({cand_map[x].get('goals')} goli w tym meczu)",key=f"gm_choice_{key}")
                manual=st.text_input("Jeśli nie ma go na liście, wpisz ręcznie",key=f"gm_manual_{key}")
                sides={str(m.get('home_player_id') or ''):str(m.get('home_name') or '?'),str(m.get('away_player_id') or ''):str(m.get('away_name') or '?')}
                manual_pid=st.selectbox("Jeśli wpisujesz ręcznie — dla którego gracza strzelał?",list(sides),format_func=lambda x:sides.get(x,x),key=f"gm_manual_pid_{key}") if sides else None
            else:
                st.caption("W tym historycznym meczu nie zapisano strzelców. Możesz wpisać autora ręcznie, jeśli go pamiętasz.")
                manual=st.text_input("Strzelec jubileuszowego gola",key=f"gm_manual_{key}")
                sides={str(m.get('home_player_id') or ''):str(m.get('home_name') or '?'),str(m.get('away_player_id') or ''):str(m.get('away_name') or '?')}
                manual_pid=st.selectbox("Dla którego gracza strzelał?",list(sides),format_func=lambda x:sides.get(x,x),key=f"gm_manual_pid_{key}") if sides else None
                choice=None
            pwd=st.text_input("Hasło administratora",type="password",key=f"gm_pwd_{key}")
            go=st.form_submit_button("💾 ZAPISZ STRZELCA",use_container_width=True)
        if go:
            if not admin_ok(pwd):st.error("Nieprawidłowe hasło.")
            else:
                try:
                    if str(manual or "").strip():
                        pid=str(manual_pid or "");pname=sides.get(pid,"")
                        db.set_goal_milestone_scorer(key,manual,pid,pname)
                    elif cand_map and choice:
                        c=cand_map[choice];db.set_goal_milestone_scorer(key,c.get("scorer_name"),c.get("player_id"),c.get("player_name"))
                    else:raise ValueError("Wybierz lub wpisz strzelca.")
                    st.success("Jubileuszowy strzelec zapisany.");rr()
                except ValueError as e:st.error(str(e))
        if len(pending)>1:st.caption(f"Po zapisaniu pojawi się kolejny brakujący jubileuszowy gol ({len(pending)-1} pozostałych).")

def render_fifa_night_setup(official_names:list[str], force_test:bool=False):
    if force_test:
        st.info("🧪 Bez sterowania możesz uruchamiać turnieje testowe oraz oficjalne 1 vs 1. Aby rozpocząć oficjalny turniej FIFA Night dla 3–10 graczy, włącz sterowanie w Ustawieniach.")

    # 1 vs 1 jest zwykłym wariantem FIFA Night, obok turniejów 3–10 osobowych.
    # Nie dokładamy osobnej warstwy nawigacji tylko po to, żeby wybrać liczbę graczy.
    game_version=st.segmented_control("Wersja gry",list(GAME_VERSIONS),default="FC27",key=f"game_version_{int(force_test)}") or "FC27"
    game_version=normalize_game_version(game_version)
    configured_team_mode=db.team_mode_setting()
    team_mode=effective_team_mode(game_version,configured_team_mode)
    if configured_team_mode=="national" and game_version=="FC26":
        st.caption("🏳️ Reprezentacje są dostępne tylko w EA FC 27. Dla EA FC 26 używamy klubów.")
    default_count=db.last_player_count()
    if default_count not in (3,4,5,6,7,8,9,10):default_count=6
    variant_key=f"fifa_variant_{int(force_test)}"
    variant_default=str(default_count)
    main_variants=["1 vs 1","3","4","5","6","7"]
    more=st.toggle("Więcej zawodników",value=str(st.session_state.get(variant_key) or variant_default) in ("8","9","10"),key=f"more_players_{int(force_test)}")
    if not more and str(st.session_state.get(variant_key) or "") in ("8","9","10"):
        # Do not leave a hidden 8/9/10 selection in a segmented control that now
        # exposes only 1v1 + 3..7; Streamlit rejects values outside current options.
        st.session_state[variant_key]="7"
    variant=st.segmented_control(
        "Wariant",
        main_variants + (["8","9","10"] if more else []),
        default=None if variant_key in st.session_state else variant_default,
        key=variant_key,
    ) or str(st.session_state.get(variant_key) or variant_default)
    if variant=="1 vs 1":
        render_duel_start(official_names,game_version,team_mode)
        return

    if not db.is_postgres:st.warning("Tryb lokalny SQLite. Na Streamlit Cloud podłącz DATABASE_URL z Neon.")
    count=int(variant)
    start_defaults(count,official_names)
    if count==4:
        st.session_state.format4=st.radio("Format dla 4 graczy",["league4_final","double4"],format_func=format_option,horizontal=False,key="format4_radio")
    elif count==5:
        st.session_state.format5=st.radio("Format dla 5 graczy",["double5","league5_final"],format_func=format_option,horizontal=False,key="format5_radio")
    elif count==6:
        st.session_state.format6=st.radio("Format dla 6 graczy",["groups6","groups6_full","double6"],format_func=format_option,horizontal=False,key="format6_radio")
    elif count==7:
        st.session_state.format7=st.radio("Format dla 7 graczy",["double7","groups7","groups7_sf"],format_func=format_option,horizontal=False,key="format7_radio")
    elif count==8:
        st.session_state.format8=st.radio("Format dla 8 graczy",["groups8_sf","knockout8","double8","groups8_barrage","swiss8"],format_func=format_option,horizontal=False,key="format8_radio")
    elif count==9:
        st.session_state.format9=st.radio("Format dla 9 graczy",["groups9_final4","groups9_barrage_final3","groups9_top8","double9"],format_func=format_option,horizontal=False,key="format9_radio")
    elif count==10:
        st.session_state.format10=st.radio("Format dla 10 graczy",["groups10_sf","swiss10","double10"],format_func=format_option,horizontal=False,key="format10_radio")
    fmt=format_for(count)
    st.markdown(f"**Format:** {FORMAT_LABELS[fmt]}  \n**Łącznie:** {FORMAT_MATCH_COUNTS[fmt]}")
    if "stake_per_player" not in st.session_state:st.session_state.stake_per_player=float(db.last_stake())
    with st.form(f"create_{count}_{fmt}_{int(force_test)}"):
        st.caption("Nicki z oficjalnych statystyk są podpowiadane. Przy każdym graczu możesz wyłączyć udział w puli pieniężnej.")
        names=[];cash_flags=[]
        for i in range(count):
            c_name,c_cash=st.columns([3.4,1.35],vertical_alignment="bottom")
            with c_name:
                names.append(st.selectbox(f"Gracz {i+1}",official_names,index=None,key=f"p_{count}_{i}",placeholder="Wpisz nick lub wybierz z listy",accept_new_options=True))
            with c_cash:
                cash_flags.append(st.checkbox("💰 Gra za kasę",value=True,key=f"cash_{count}_{i}"))
        real_banned=db.fc27_real_banned_setting() if game_version=="FC27" and team_mode=="clubs" else False
        teams=allowed_teams(count,game_version,team_mode,real_banned)
        fixed=fixed_teams_for_version(game_version,team_mode,real_banned)
        mode_label="reprezentacje" if team_mode=="national" else "kluby"
        if count in (3,4) and game_version!="FC27":
            st.markdown(f"**Wybór drużyn:** losujemy kolejność, potem każdy wybiera {'reprezentację' if team_mode=='national' else 'klub'} z puli normalnej albo dostępny Wild Card.")
        else:
            wc=max(0,len(teams)-len(fixed))
            st.markdown(f"**Koło fortuny:** {len(fixed)} normalnych {mode_label}" + (f" + {wc} Wild Card" if wc else " • bez Wild Cardów"))
            if game_version=="FC27" and count in (3,4,5):
                st.caption(f"Losujemy tylko {count} razy. Niewylosowane pola z 6-polowej puli nie biorą udziału w turnieju.")
        if team_mode=="national":
            st.caption(f"{game_version} • Reprezentacje: " + " • ".join(fixed) + ". Francja jest banned i nie trafia na koło ani Wild Card.")
        elif game_version=="FC26":
            st.caption(f"{game_version} • Kluby: " + " • ".join(fixed) + ". Real Madryt jest poza kołem/Wild Cardem i może być pomocą wyłącznie dla osoby grającej bez kasy.")
        else:
            if real_banned:
                st.caption(f"{game_version} • Kluby: " + " • ".join(fixed) + ". Real Madryt jest zbanowany; Manchester City zajmuje jego miejsce na kole.")
            else:
                st.caption(f"{game_version} • Kluby: " + " • ".join(fixed) + ". Real Madryt jest normalnie na kole; Manchester City jest Wild Cardem.")
        stake=st.number_input("💰 Stawka na osobę (zł)",min_value=0.0,step=5.0,format="%.2f",key="stake_per_player")
        jackpot=db.current_jackpot_cents()
        if jackpot>0:st.warning(f"🎰 Aktualny jackpot do przejęcia przez kolejnego uprawnionego mistrza: **{pln_cents(jackpot)} zł**")
        st.caption("Gracz z wyłączonym „Gra za kasę” gra normalnie sportowo, ale nie wpłaca i nie może odebrać puli. Jeśli wygra — pula przechodzi do jackpotu.")
        if force_test:
            test=True
            st.caption("🧪 Ten turniej zostanie utworzony jako testowy.")
        else:
            test=st.toggle("🧪 Tryb testowy",value=True,key=f"test_{count}")
        go=st.form_submit_button("🎮 UTWÓRZ TURNIEJ",type="primary",use_container_width=True)
    if go:
        try:
            db.create_tournament(names,count,fmt,teams,test,stake,cash_flags,game_version,team_mode)
            st.session_state.pop("last_spin",None);rr()
        except ValueError as e:st.error(str(e))


def gala_nav_visible(year:int|None=None) -> bool:
    try:return bool(db.awards_gala_nav_visible(int(year or datetime.now().year)))
    except Exception:return False

def render_start(public_mode:bool=False):
    state_key="public_view" if public_mode else "start_view"
    current=st.session_state.get(state_key,"fifa")
    gala_visible=gala_nav_visible()
    if current=="gala" and not gala_visible:
        current="awards";st.session_state[state_key]=current
    subtitles={
        "fifa":"Wybierz wariant FIFA Night i rozpocznij rozgrywkę.",
        "stats":"Ranking, profile, drużyny, strzelcy, rozliczenia i historia.",
        "awards":"FIFA Night Awards i kamienie milowe.",
        "gala":"FIFA Night Awards — telewizyjna gala laureatów.",
        "settings":"Sterowanie i ustawienia dostępu.",
    }
    hero(subtitles.get(current,subtitles["fifa"]))
    nav=[("fifa","🎮 FIFA NIGHT"),("stats","📊 STATYSTYKI"),("awards","🏆 AWARDS")]
    if gala_visible:nav.append(("gala","🎬 GALA"))
    nav.append(("settings","⚙️ USTAWIENIA"))
    cols=st.columns(len(nav))
    for col,(key,label) in zip(cols,nav):
        with col:
            if st.button(label,type="primary" if current==key else "secondary",use_container_width=True,key=f"{'public' if public_mode else 'start'}_nav_{key}"):
                st.session_state[state_key]=key;rr()
    if public_mode:
        st.caption("🧪 Turnieje testowe oraz ⚔️ oficjalne 1 vs 1 są dostępne bez hasła. Do rozpoczęcia oficjalnego turnieju FIFA Night potrzebne jest sterowanie w Ustawieniach.")
    render_pending_goal_milestones(compact=current not in ("fifa","stats"))
    if current=="stats":render_stats(readonly=public_mode);return
    if current=="awards":render_awards(readonly=public_mode);return
    if current=="gala":render_gala_mode(readonly=public_mode);return
    if current=="settings":render_access_settings();return
    render_fifa_night_setup(official_player_names_cached(),force_test=public_mode)


@st.fragment
def draft_order(tid:str):
    b=db.setup_bundle(tid); players=b["players"]; meta=b["meta"]; extra=meta["extra"]
    revealed=bool(extra.get("draft_order_revealed",False))
    draw_slot=st.empty()
    if not revealed:
        reveal_slot=st.empty()
        with reveal_slot.container():
            reveal=st.button("🎱 LOSUJ KOLEJNOŚĆ WYBORU",type="primary",use_container_width=True,key=f"draft_reveal_{tid}")
        if not reveal:
            return
        reveal_slot.empty()
        # The order already exists in DB; revealing it doesn't require another rerun/read.
        db.reveal_draft_order(tid)
        revealed=True
    with draw_slot.container():
        render_draft_order(players,int(extra.get("draft_redraw_count",0)))
    c1,c2=st.columns(2)
    with c1:
        if st.button("✅ ZATWIERDŹ KOLEJNOŚĆ",type="primary",use_container_width=True,key=f"draft_accept_{tid}"):
            db.confirm_draft_order(tid);rr()
    with c2:
        if st.button("💸 ZAPŁAĆ I WYLOSUJ PONOWNIE",use_container_width=True,key=f"draft_reroll_{tid}"):
            refreshed=db.reroll_draft_order(tid)
            draw_slot.empty()
            with draw_slot.container():
                render_draft_order(refreshed.get("players",players),int(refreshed.get("redraw_count",0)))


@st.fragment(run_every="1s")
def render_setup_tv_watch(tid:str):
    fresh=db.current_tournament()
    if not fresh or str(fresh.get("id"))!=str(tid):
        st.info("Brak aktywnego turnieju.")
        return
    phase=str(fresh.get("phase") or "")
    exit_key=f"_setup_tv_exit_{tid}"
    if phase not in SETUP_PHASES:
        # Keep the synchronized browser animation alive long enough to play the
        # final tournament_start event.  Without this grace period Streamlit could
        # swap to normal LIVE before the phone-controlled reveal had finished.
        started=st.session_state.get(exit_key)
        if not started:
            st.session_state[exit_key]=time.time(); started=st.session_state[exit_key]
        if time.time()-float(started)>=4.2:
            st.session_state.pop(exit_key,None)
            # After the synchronized setup/draw finishes, the TV should enter
            # normal tournament coverage in AUTO mode without an extra click.
            # Keep LIVE during setup (1 s watcher); AUTO starts only after the
            # final reveal grace period has completed.
            st.session_state[f"tv_display_mode_{tid}"]="🔄 AUTO"
            st.session_state.pop(f"_tv_auto_started_{tid}",None)
            st.session_state.pop(f"_tv_display_prev_{tid}",None)
            st.session_state["view"]="📺 TV"
            st.rerun()
    else:
        st.session_state.pop(exit_key,None)
    render_synced_setup_tv(tid,MOBILE_API_PUBLIC_URL,compact=True)


def setup_tv_gate(t) -> bool:
    mode=st.segmented_control(
        "Widok przygotowania",["🎮 STEROWANIE","📺 TV"],default="🎮 STEROWANIE",
        key=f"setup_display_mode_{t['id']}",label_visibility="collapsed"
    ) or "🎮 STEROWANIE"
    if mode=="📺 TV":
        st.caption("📺 TV SYNC • steruj losowaniem z telefonu — ten ekran pokazuje każde losowanie w kolejce.")
        render_setup_tv_watch(t["id"])
        return True
    return False


def render_draft_order_stage(t):
    hero(f"Etap 1/3 • losowanie kolejności wyboru • {t['player_count']} graczy")
    if setup_tv_gate(t): return
    render_tournament_status_control(t,"draft_order")
    draft_order(t["id"]);reset_controls(t,"draft_order")


@st.fragment
def team_draft(tid:str):
    b=db.setup_bundle(tid); players=b["players"]; pool=b["meta"]["team_pool"]
    picked=[p for p in players if int(p.get("team_revealed") or 0)]
    waiting=[p for p in players if not int(p.get("team_revealed") or 0)]
    if not waiting:
        if st.button("🎲 PRZEJDŹ DO LOSOWANIA TURNIEJU",type="primary",use_container_width=True,key=f"draft_done_{tid}"):
            db.start_structure_draw(tid);rr()
        return
    current=waiting[0]; remaining=db.available_draft_teams(tid)
    st.markdown(f"### {len(picked)+1}. wybór — {esc(current['name'])}")
    if picked:
        st.markdown("**Wybrane:** " + " • ".join(f"{esc(p['name'])}: {esc(p['team'])}" for p in picked))
    with st.form(f"pick_team_{tid}_{current['player_id']}"):
        slot=st.selectbox("Drużyna",remaining,key=f"pick_slot_{tid}_{current['player_id']}")
        wildcard=st.selectbox("Wild Card — wpisz lub wybierz drużynę",options=db.available_wildcard_suggestions(tid),index=None,
                              placeholder="np. Arsenal",accept_new_options=True,key=f"wild_{tid}_{current['player_id']}")
        ok=st.form_submit_button("✅ WYBIERAM",type="primary",use_container_width=True)
    draft_extra=b["meta"].get("extra") or {}
    cash_ids=set(str(x) for x in (draft_extra.get("cash_player_ids") or []))
    if real_helper_available(draft_extra.get("game_version") or "FC26",draft_extra.get("team_mode") or "clubs") and str(current["player_id"]) not in cash_ids:
        if st.button("🤍 REAL MADRYT — POMOC",use_container_width=True,key=f"real_draft_{tid}_{current['player_id']}"):
            try: db.assign_real_helper(tid,current["player_id"]);rf()
            except ValueError as e: st.error(str(e))
    if ok:
        try:
            finished=db.draft_pick(tid,current["player_id"],slot,wildcard)
            wildcard_team_suggestions_cached.clear()
            if finished:rr()
            rf()
        except ValueError as e:st.error(str(e))


def render_team_draft(t):
    hero(f"Etap 2/3 • draft drużyn • {t['player_count']} graczy")
    if setup_tv_gate(t): return
    render_tournament_status_control(t,"team_draft")
    team_draft(t["id"]);reset_controls(t,"team_draft")


@st.fragment
def team_draw(tid:str):
    # Setup screens don't need match rows. One lightweight state read is enough.
    bundle=db.setup_bundle(tid);players=bundle["players"];meta=bundle["meta"];pool=meta["team_pool"]
    hidden=[p for p in players if not p["team_revealed"]]
    extra=meta.get("extra") or {}
    # Normal wheels have exactly one slot per player. FC27 3–5 keeps the full
    # six-sector pool; already drawn technical slots disappear, while unused
    # sectors remain visible until all real players have received a team.
    if extra.get("partial_wheel_pool"):
        slot_map={str(k):str(v) for k,v in (extra.get("wheel_slot_by_player_id") or {}).items()}
        consumed=[slot_map.get(str(p.get("player_id") or "")) for p in players if p.get("team_revealed")]
        remaining_pool=list(pool)
        for slot in [x for x in consumed if x]:
            try: remaining_pool.remove(slot)
            except ValueError: pass
    else:
        remaining_pool=[str(p.get("team") or "") for p in sorted(hidden,key=lambda x:int(x.get("team_reveal_order") or 999)) if str(p.get("team") or "").strip()]
    last=st.session_state.get("last_spin")
    pending=(meta.get("extra") or {}).get("pending_wildcard")
    if pending: pending={**pending,"wildcard":True}
    done=len(players)-len(hidden)
    progress_slot=st.empty()
    progress_slot.progress(done/len(players),text=f"Wylosowano {done}/{len(players)} drużyn")
    wheel_slot=st.empty()

    def show_wheel(result:dict, display_result:str|None=None):
        wheel_slot.empty()
        with wheel_slot.container():
            spin_pool=result.get("pool") or remaining_pool or pool
            render_wheel(result.get("wheel_team",result.get("team")),result["name"],tid,spin_pool,display_result=display_result or result.get("team"))

    def next_after(result:dict, previous_hidden:list[dict], slot=None):
        remaining=[p for p in previous_hidden if str(p.get("player_id"))!=str(result.get("player_id"))]
        new_done=len(players)-len(remaining)
        progress_slot.progress(new_done/len(players),text=f"Wylosowano {new_done}/{len(players)} drużyn")
        target=slot if slot is not None else st.empty()
        target.empty()
        with target.container():
            result_pool=list(result.get("pool") or remaining_pool or pool)
            chosen_slot=str(result.get("wheel_team") or result.get("team") or "")
            after_pool=result_pool.copy()
            if chosen_slot:
                try: after_pool.remove(chosen_slot)
                except ValueError: pass
            if len(remaining)==1 and len(after_pool)==1:
                # Only a truly deterministic final sector skips the wheel. FC27
                # 3–5 still has several unused sectors at the last real player.
                st.button("➡️ POKAŻ OSTATNI PRZYDZIAŁ",type="primary",use_container_width=True,key=f"show_final_{tid}_{new_done}")
            elif remaining:
                nxt=sorted(remaining,key=lambda x:x["team_reveal_order"])[0]
                st.button(f"🎰 ZAKRĘĆ DLA {nxt['name']}",type="primary",use_container_width=True,key=f"next_spin_{tid}_{new_done}")
            else:
                st.button("🎲 PRZEJDŹ DO KOLEJNEGO LOSOWANIA",type="primary",use_container_width=True,key=f"next_stage_{tid}_{new_done}")

    def show_pending_wildcard(result:dict):
        st.markdown(f"### 🃏 Wild Card — {esc(result['name'])}")
        with st.form(f"wildcard_draw_{tid}_{result['player_id']}"):
            st.selectbox("Wpisz lub wybierz drużynę",options=db.available_wildcard_suggestions(tid),index=None,
                         placeholder="np. Arsenal",accept_new_options=True,key=f"wheel_wc_{tid}_{result['player_id']}")
            st.form_submit_button("✅ ZATWIERDŹ DRUŻYNĘ",type="primary",use_container_width=True)

    if pending:
        # The final Wild Card is not a wheel spin. Go straight to the controller
        # selection UI; earlier Wild Cards keep their normal reveal animation.
        if not pending.get("auto_assigned"):
            with wheel_slot.container():
                render_wheel(pending["team"],pending["name"],tid,remaining_pool or pool,display_result="🃏 Wild Card")
        st.markdown(f"### 🃏 Wild Card — {esc(pending['name'])}")
        with st.form(f"wildcard_draw_{tid}_{pending['player_id']}"):
            choice=st.selectbox("Wpisz lub wybierz drużynę",options=db.available_wildcard_suggestions(tid),index=None,
                                placeholder="np. Arsenal",accept_new_options=True,key=f"wheel_wc_{tid}_{pending['player_id']}")
            ok=st.form_submit_button("✅ ZATWIERDŹ DRUŻYNĘ",type="primary",use_container_width=True)
        if ok:
            try:
                wheel_team=pending["team"]
                team=db.confirm_wildcard_team(tid,pending["player_id"],choice)
                result={"player_id":pending["player_id"],"name":pending["name"],"team":team,"wheel_team":wheel_team,"pool":remaining_pool or pool,"wildcard":False}
                st.session_state.last_spin=result
                wildcard_team_suggestions_cached.clear()
                if pending.get("auto_assigned"):
                    st.session_state.pop("last_spin",None)
                    st.session_state[f"final_auto_reveal_{tid}"]=result
                    rr()
                show_wheel(result,display_result=team)
                next_after(result,hidden)
            except ValueError as e:st.error(str(e))
        return

    final_state_key=f"final_auto_reveal_{tid}"
    final_state=st.session_state.get(final_state_key)
    if final_state:
        st.session_state.pop("last_spin",None)
        st.markdown(
            f"<div class='mini-card' style='text-align:center'>"
            f"<div class='match-no'>OSTATNI PRZYDZIAŁ • BEZ LOSOWANIA</div>"
            f"<div class='player-big' style='margin-top:8px'>{esc(final_state['name'])}</div>"
            f"<div class='team-small' style='font-size:1.15rem;margin-top:4px'>⚽ {esc(final_state['team'])}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )
        if st.button("🎲 PRZEJDŹ DO LOSOWANIA TURNIEJU",type="primary",use_container_width=True,key=f"final_to_structure_{tid}"):
            st.session_state.pop(final_state_key,None)
            db.start_structure_draw(tid)
            rr()
        return

    # Exactly one unrevealed slot is deterministic. Assign it without a wheel, but
    # KEEP its result visible on the controller. Do not jump directly to structure
    # draw, otherwise the user never sees who received the final team.
    if len(hidden)==1 and len(remaining_pool)==1:
        st.session_state.pop("last_spin",None)
        result=db.reveal_next_team(tid)
        if result:
            if result.get("wildcard"):
                show_pending_wildcard(result)
                return
            st.session_state[final_state_key]=result
            st.markdown(
                f"<div class='mini-card' style='text-align:center'>"
                f"<div class='match-no'>OSTATNI PRZYDZIAŁ • BEZ LOSOWANIA</div>"
                f"<div class='player-big' style='margin-top:8px'>{esc(result['name'])}</div>"
                f"<div class='team-small' style='font-size:1.15rem;margin-top:4px'>⚽ {esc(result['team'])}</div>"
                f"</div>",
                unsafe_allow_html=True,
            )
            st.button("🎲 PRZEJDŹ DO LOSOWANIA TURNIEJU",type="primary",use_container_width=True,key=f"final_to_structure_{tid}")
        return

    if last:
        with wheel_slot.container():
            render_wheel(last.get("wheel_team",last["team"]),last["name"],tid,last.get("pool") or ([last.get("wheel_team",last.get("team"))]+remaining_pool),display_result=last["team"])
        if hidden:
            nxt=sorted(hidden,key=lambda x:x["team_reveal_order"])[0]
            action_slot=st.empty()
            with action_slot.container():
                spin=st.button(f"🎰 ZAKRĘĆ DLA {nxt['name']}",type="primary",use_container_width=True,key=f"next_spin_{tid}_{done}")
            if spin:
                action_slot.empty()
                st.session_state.pop("last_spin",None)
                result=db.reveal_next_team(tid)
                if result:
                    # Render the new wheel immediately in this very run: no fragment rerun
                    # and no second Neon read before the animation starts.
                    show_wheel(result,display_result=("🃏 Wild Card" if result.get("wildcard") else result.get("team")))
                    if result.get("wildcard"):
                        st.session_state.pop("last_spin",None)
                        show_pending_wildcard(result)
                    else:
                        st.session_state.last_spin=result
                        next_after(result,hidden,action_slot)
            return
        if st.button("🎲 PRZEJDŹ DO KOLEJNEGO LOSOWANIA",type="primary",use_container_width=True,key=f"next_stage_{tid}_{done}"):
            st.session_state.pop("last_spin",None);db.start_structure_draw(tid);rr()
        return

    if hidden:
        nxt=sorted(hidden,key=lambda x:x["team_reveal_order"])[0]
        title_slot=st.empty();title_slot.subheader(f"🎡 Następny: {nxt['name']}")
        action_slot=st.empty()
        with action_slot.container():
            wheel_extra=meta.get("extra") or {}
            cash_ids=set(str(x) for x in (wheel_extra.get("cash_player_ids") or []))
            if real_helper_available(wheel_extra.get("game_version") or "FC26",wheel_extra.get("team_mode") or "clubs") and str(nxt["player_id"]) not in cash_ids and st.button("🤍 REAL MADRYT — POMOC",use_container_width=True,key=f"real_wheel_{tid}_{nxt['player_id']}"):
                db.assign_real_helper(tid,nxt["player_id"]);rf()
            spin=st.button("🎰 ZAKRĘĆ KOŁEM",type="primary",use_container_width=True,key=f"spin_{nxt['player_id']}")
        if spin:
            action_slot.empty()
            result=db.reveal_next_team(tid)
            if result:
                title_slot.empty()
                show_wheel(result,display_result=("🃏 Wild Card" if result.get("wildcard") else result.get("team")))
                if result.get("wildcard"):
                    show_pending_wildcard(result)
                else:
                    st.session_state.last_spin=result
                    next_after(result,hidden,action_slot)
    else:
        if st.button("🎲 PRZEJDŹ DO KOLEJNEGO LOSOWANIA",type="primary",use_container_width=True,key=f"struct_{tid}"):
            db.start_structure_draw(tid);rr()


def render_team_draw(t):
    hero(f"Etap 1/2 • losowanie drużyn • {t['player_count']} graczy")
    if setup_tv_gate(t): return
    render_tournament_status_control(t,"team_draw")
    team_draw(t["id"]);reset_controls(t,"draw")


@st.fragment
def structure_draw(tid:str):
    b=db.setup_bundle(tid);m=b["meta"]
    name_map={p["player_id"]:p["name"] for p in b["players"]}
    draw_slot=st.empty()
    revealed=bool(int(m["draw_revealed"]))
    if not revealed:
        reveal_slot=st.empty()
        with reveal_slot.container():
            reveal=st.button("🎱 LOSUJ",type="primary",use_container_width=True,key=f"reveal_struct_{tid}")
        if not reveal:
            return
        reveal_slot.empty()
        # Draw data is already present in memory. Persist reveal, then start animation
        # immediately instead of doing another fragment rerun + Neon fetch.
        db.reveal_structure(tid)
        revealed=True
    with draw_slot.container():
        render_structure_draw(m["format_key"],m["draw"],int(m["redraw_count"]),name_map=name_map)
    c1,c2=st.columns(2)
    with c1:
        if st.button("🏁 ZACZYNAMY TURNIEJ",type="primary",use_container_width=True,key=f"accept_{tid}"):
            db.confirm_structure(tid);rr()
    with c2:
        if st.button("💸 ZAPŁAĆ I WYLOSUJ PONOWNIE — PODGRZANE KULKI",use_container_width=True,key=f"reroll_{tid}"):
            refreshed=db.reroll_structure(tid)
            draw_slot.empty()
            with draw_slot.container():
                render_structure_draw(refreshed.get("format_key",m["format_key"]),refreshed.get("draw",m["draw"]),int(refreshed.get("redraw_count",0)),name_map=name_map)


def render_structure(t):
    title={"league3_final":"losowanie ustawienia ligi","league4_final":"losowanie ustawienia ligi","double4":"losowanie drabinki","double5":"losowanie drabinki","league5_final":"losowanie ustawienia ligi","groups6":"losowanie grup","groups6_full":"losowanie grup","double6":"losowanie drabinki","double7":"losowanie drabinki","groups7":"losowanie grup","groups7_sf":"losowanie grup","groups8_sf":"losowanie grup","knockout8":"losowanie drabinki KO","double8":"losowanie drabinki","groups8_barrage":"losowanie grup","swiss8":"losowanie 1. rundy Swiss","groups9_final4":"losowanie grup","groups9_barrage_final3":"losowanie grup","groups9_top8":"losowanie grup","double9":"losowanie drabinki i play-inu","groups10_sf":"losowanie grup","swiss10":"losowanie 1. rundy Swiss","double10":"losowanie drabinki i play-inów"}.get(t["format_key"],"losowanie struktury")
    step="Etap 3/3" if int(t["player_count"]) in (3,4) else "Etap 2/2"
    hero(f"{step} • {title}")
    if setup_tv_gate(t): return
    render_tournament_status_control(t,"structure")
    structure_draw(t["id"]);reset_controls(t,"structure")


def stage_name(m):
    s=m["stage"]
    if s=="GROUP":return f"GRUPA {m['group_name']}"
    return {"DUEL":"1 VS 1","DUEL_LEG1":"PIERWSZY MECZ","DUEL_LEG2":"REWANŻ","LEAGUE":"LIGA","WB":"DRABINKA WYGRANYCH","WB_FINAL":"FINAŁ WINNERS","LB":"DRABINKA PRZEGRANYCH","LB_FINAL":"FINAŁ LOSERS","QF":"ĆWIERĆFINAŁ","BARRAGE":"BARAŻ","SF":"PÓŁFINAŁ","FINAL":"FINAŁ","RESET_FINAL":"RESET FINAL","PLAY_IN":"PLAY-IN","SWISS_R1":"SWISS • RUNDA 1","SWISS_R2":"SWISS • RUNDA 2","SWISS_R3":"SWISS • RUNDA 3","FINAL3":"FINAL THREE","LB_BRIDGE":"LOSERS • BRIDGE"}.get(s,s)

def max_matches(fmt):
    value=str(FORMAT_MATCH_COUNTS.get(fmt) or "0").strip().split()[0]
    return int(value) if value.isdigit() else 0

def _match_stake_text(fmt:str,m:dict) -> str:
    """Legacy plain-text stake description used outside the TV hero when needed."""
    stage=str(m.get("stage") or "")
    if fmt in DE_FORMATS:
        if stage=="WB":return "Zwycięzca zostaje w Winners Bracket • przegrany spada do Losers Bracket."
        if stage=="WB_FINAL":return "Zwycięzca awansuje do Wielkiego Finału • przegrany spada do finału Losers."
        if stage=="LB":return "Zwycięzca gra dalej w Losers Bracket • przegrany odpada z turnieju."
        if stage=="LB_FINAL":return "Zwycięzca awansuje do Wielkiego Finału • przegrany odpada z turnieju."
        if stage in {"FINAL","RESET_FINAL"}:return "Zwycięzca zostaje Mistrzem FIFA Night. Winners Bracket zaczyna od 1:0."
    if stage in {"QF","BARRAGE"}:return "Zwycięzca awansuje do półfinału • przegrany odpada z turnieju."
    if stage=="SF":return "Zwycięzca awansuje do finału • przegrany odpada z turnieju."
    if stage in {"FINAL","RESET_FINAL"}:return "Zwycięzca zostaje Mistrzem FIFA Night."
    if stage=="GROUP":return f"Punkty do tabeli grupy {m.get('group_name') or ''}.".replace("  "," ").strip()
    if stage=="LEAGUE":return "Punkty do tabeli ligowej."
    if stage=="DUEL":return "Zwycięzca wygrywa oficjalny pojedynek 1 VS 1."
    return ""


def _match_stake_card(fmt:str,m:dict) -> str:
    """Broadcast-style stake hero for the TV screen. No extra status strip."""
    stage=str(m.get("stage") or "")
    kicker="STAWKA MECZU"
    icon="⚔️"
    title="KAŻDY PUNKT SIĘ LICZY"
    subtitle=_match_stake_text(fmt,m)
    bg="linear-gradient(135deg,#0f2747 0%,#101827 58%,#0b1220 100%)"
    border="#2f6ea8"
    glow="rgba(47,110,168,.28)"
    accent="#8ec5ff"

    if fmt in DE_FORMATS and stage in {"FINAL","RESET_FINAL"}:
        kicker="WIELKI FINAŁ"; icon="🏆"; title="WALKA O TYTUŁ"
        subtitle="Zwycięzca zostaje Mistrzem FIFA Night • Winners Bracket zaczyna od 1:0."
        bg="linear-gradient(135deg,#33260a 0%,#18150d 48%,#101827 100%)"; border="#d7a92f"; glow="rgba(215,169,47,.36)"; accent="#f5d66d"
    elif stage in {"FINAL","RESET_FINAL"}:
        kicker="FINAŁ"; icon="🏆"; title="MISTRZOSTWO NA STAWCE"
        subtitle="Zwycięzca tego meczu zostaje Mistrzem FIFA Night."
        bg="linear-gradient(135deg,#33260a 0%,#18150d 48%,#101827 100%)"; border="#d7a92f"; glow="rgba(215,169,47,.36)"; accent="#f5d66d"
    elif fmt in DE_FORMATS and stage=="LB_FINAL":
        kicker="FINAŁ LOSERS"; icon="☠️"; title="OSTATNIA DROGA DO FINAŁU"
        subtitle="Zwycięzca awansuje do Wielkiego Finału • przegrany odpada z turnieju."
        bg="linear-gradient(135deg,#45151a 0%,#211014 52%,#101827 100%)"; border="#e0525d"; glow="rgba(224,82,93,.30)"; accent="#ff8b94"
    elif fmt in DE_FORMATS and stage=="LB":
        kicker="LOSERS BRACKET"; icon="☠️"; title="MECZ O WSZYSTKO"
        subtitle="Zwycięzca gra dalej • przegrany odpada z FIFA Night."
        bg="linear-gradient(135deg,#45151a 0%,#211014 52%,#101827 100%)"; border="#e0525d"; glow="rgba(224,82,93,.30)"; accent="#ff8b94"
    elif fmt in DE_FORMATS and stage=="WB_FINAL":
        kicker="FINAŁ WINNERS"; icon="🎯"; title="GRA O WIELKI FINAŁ"
        subtitle="Zwycięzca awansuje do Wielkiego Finału • przegrany trafia do Losers."
        bg="linear-gradient(135deg,#231447 0%,#171326 52%,#101827 100%)"; border="#8c6ee8"; glow="rgba(140,110,232,.30)"; accent="#c7b7ff"
    elif fmt in DE_FORMATS and stage=="WB":
        kicker="WINNERS BRACKET"; icon="🔁"; title="UTRZYMAJ SIĘ NA GÓRZE"
        subtitle="Zwycięzca zostaje w Winners • przegrany spada do Losers Bracket."
        bg="linear-gradient(135deg,#11382c 0%,#10231e 52%,#101827 100%)"; border="#36a879"; glow="rgba(54,168,121,.28)"; accent="#78ddb0"
    elif stage=="SF":
        kicker="PÓŁFINAŁ"; icon="🎯"; title="GRA O FINAŁ"
        subtitle="Zwycięzca awansuje do finału • przegrany odpada z turnieju."
        bg="linear-gradient(135deg,#231447 0%,#171326 52%,#101827 100%)"; border="#8c6ee8"; glow="rgba(140,110,232,.30)"; accent="#c7b7ff"
    elif stage in {"QF","BARRAGE"}:
        kicker="ĆWIERĆFINAŁ" if stage=="QF" else "BARAŻ"; icon="🔥"; title="WYGRYWAJ ALBO ODPADASZ"
        subtitle="Zwycięzca awansuje do półfinału • przegrany kończy turniej."
        bg="linear-gradient(135deg,#4a2410 0%,#25160e 52%,#101827 100%)"; border="#df7b36"; glow="rgba(223,123,54,.30)"; accent="#ffb06f"
    elif stage=="GROUP":
        kicker=f"GRUPA {m.get('group_name') or ''}".strip(); icon="📊"; title="WALKA O PUNKTY"
        subtitle="Faza grupowa."
    elif stage=="LEAGUE":
        kicker="FAZA LIGOWA"; icon="📊"; title="WALKA O PUNKTY"
        subtitle="Faza ligowa."
    elif stage=="DUEL":
        kicker="OFICJALNY 1 VS 1"; icon="⚔️"; title="TYLKO JEDEN ZWYCIĘZCA"
        subtitle="Oficjalny mecz 1 vs 1."

    if not subtitle:
        return ""
    return f"""
    <div style="margin:.55rem 0 .9rem;padding:17px 22px 18px;border-radius:18px;background:{bg};border:1px solid {border};box-shadow:0 0 0 1px {glow},0 12px 38px {glow};text-align:center;overflow:hidden;position:relative">
      <div style="font-size:.79rem;font-weight:900;letter-spacing:.16em;color:{accent};text-transform:uppercase;margin-bottom:.28rem">{esc(icon)} {esc(kicker)}</div>
      <div style="font-size:1.72rem;line-height:1.08;font-weight:950;letter-spacing:.025em;color:#f8fafc;margin-bottom:.42rem">{esc(title)}</div>
      <div style="font-size:1rem;line-height:1.35;font-weight:650;color:#d7deea">{esc(subtitle)}</div>
    </div>
    """


def source_placeholder(fmt,no):
    maps={
      "duel1v1":{},
      "league3_final":{4:"1. miejsce ligi — 2. miejsce ligi"},
      "league4_final":{7:"1. miejsce ligi — 2. miejsce ligi"},
      "double4":{3:"Przegrany M1 — Przegrany M2",4:"Zwycięzca M1 — Zwycięzca M2",5:"Zwycięzca M3 — Przegrany finału Winners",6:"Mistrz Winners (start 1:0) — Mistrz Losers"},
      "double5":{3:"Szczęśliwy los — wylosowany zwycięzca M1/M2",4:"Przegrany M1 — Przegrany M2",5:"Drugi zwycięzca M1/M2 — Zwycięzca M3",6:"Zwycięzca M4 — Przegrany M3",7:"Zwycięzca M6 — Przegrany M5",8:"Mistrz winners (start 1:0) — Mistrz losers"},
      "league5_final":{11:"1. miejsce ligi — 2. miejsce ligi"},
      "groups6":{7:"1A — 2B / 1B — 2A",8:"Drugi półfinał",9:"Zwycięzca SF1 — Zwycięzca SF2"},
      "groups6_full":{7:"2A — 3B / 2B — 3A",8:"Drugi ćwierćfinał",9:"Zwycięzca grupy — Zwycięzca QF",10:"Zwycięzca grupy — Zwycięzca QF",11:"Zwycięzca SF1 — Zwycięzca SF2"},
      "double6":{3:"Zwycięzca M1 — Szczęśliwy los E",4:"Zwycięzca M2 — Szczęśliwy los F",5:"Przegrany M1 — Przegrany M2",6:"Zwycięzca M5 — Przegrany M3",7:"Finał Winners",8:"Zwycięzca M6 — Przegrany M4",9:"Finał Losers",10:"Mistrz Winners (start 1:0) — Mistrz Losers"},
      "double7":{4:"Losowanie Winners + Szczęśliwy los po pierwszej rundzie",5:"Drugi wylosowany półfinał Winners",6:"Dwóch przegranych bez Szczęśliwego losu",7:"Szczęśliwy los LB — przegrany półfinału WB",8:"Zwycięzca M6 — drugi przegrany półfinału WB",9:"Finał winners",10:"Drabinka przegranych",11:"Finał losers",12:"Mistrz winners (start 1:0) — Mistrz losers"},
      "groups7":{10:"2A — 3B / 2B — 3A",11:"Drugi ćwierćfinał",12:"Zwycięzca grupy — Zwycięzca QF",13:"Zwycięzca grupy — Zwycięzca QF",14:"Zwycięzca SF1 — Zwycięzca SF2"},
      "groups7_sf":{10:"1A — 2B / 1B — 2A",11:"Drugi półfinał",12:"Zwycięzca SF1 — Zwycięzca SF2"},
      "groups8_sf":{13:"1A — 2B / 1B — 2A",14:"Drugi półfinał",15:"Zwycięzca SF1 — Zwycięzca SF2"},
      "double8":{5:"Losowanie par Winners po pierwszej rundzie",6:"Drugi wylosowany półfinał Winners",7:"L1 — L2",8:"L3 — L4",9:"Zwycięzca LB M7 — przegrany WB M6",10:"Zwycięzca LB M8 — przegrany WB M5",11:"Finał winners",12:"Zwycięzcy M9 — M10",13:"Finał losers",14:"Mistrz winners (start 1:0) — Mistrz losers"},
      "double9":{5:"Wolny slot Winners — zwycięzca play-in",6:"Zwycięzcy QF Winners",7:"Zwycięzcy QF Winners",8:"Finał Winners",9:"Losers — losowanie par + BYE",10:"Losers — druga para",11:"Losers — losowanie par + BYE",12:"Losers — druga para",13:"Losers — Bridge + BYE",14:"Losers po finale Winners + BYE",15:"Finał Losers",16:"Mistrz Winners (start 1:0) — Mistrz Losers"},
      "double10":{5:"Wolny slot Winners — zwycięzca play-in 1",6:"Wolny slot Winners — zwycięzca play-in 2",7:"Półfinał Winners",8:"Półfinał Winners",9:"Finał Winners",10:"Losers R1 — losowanie par",11:"Losers R1 — losowanie par",12:"Losers R1 — losowanie par",13:"Bridge — dwóch graczy bez LB BYE",14:"Losers — WB SF + zwycięzcy LB",15:"Druga para Losers",16:"Zwycięzcy M14 — M15",17:"Finał Losers",18:"Mistrz Winners (start 1:0) — Mistrz Losers"},
      "groups8_barrage":{13:"2B — 3A / 2A — 3B",14:"Drugi baraż",15:"Zwycięzca grupy — Zwycięzca barażu",16:"Zwycięzca grupy — Zwycięzca barażu",17:"Zwycięzca SF1 — Zwycięzca SF2"},
    }
    return maps.get(fmt,{}).get(no,"Do ustalenia")


def _scorer_side_form(tid,m,side,team_name,player_name):
    options=db.team_scorer_options(team_name)
    known=[r["name"] for r in options]
    count_key=f"sc_rows_{tid}_{m['match_no']}_{side}"
    st.session_state.setdefault(count_key,3)
    count=max(3,min(8,int(st.session_state.get(count_key) or 3)))
    st.markdown(f"#### {esc(team_name)}")
    st.caption(f"{esc(player_name)} • wybierz tylko tych, których chcesz wpisać")
    for i in range(count):
        name_key=f"sc_name_{tid}_{m['match_no']}_{side}_{i}"
        goals_key=f"sc_goals_{tid}_{m['match_no']}_{side}_{i}"
        st.session_state.setdefault(goals_key,0)
        c_name,c_minus,c_num,c_plus=st.columns([4.6,.7,.85,.7],gap="small",vertical_alignment="center")
        with c_name:
            st.selectbox(f"Strzelec {i+1}",known,index=None,accept_new_options=True,placeholder="Wybierz lub wpisz nazwisko",key=name_key,label_visibility="collapsed")
        with c_minus:
            if st.button("−",key=f"sc_minus_{tid}_{m['match_no']}_{side}_{i}",use_container_width=True):
                st.session_state[goals_key]=max(0,int(st.session_state.get(goals_key) or 0)-1);rf()
        with c_num:
            st.markdown(f"<div style='text-align:center;font-size:1.15rem;font-weight:900;padding:.45rem 0'>{int(st.session_state.get(goals_key) or 0)}</div>",unsafe_allow_html=True)
        with c_plus:
            if st.button("+",key=f"sc_plus_{tid}_{m['match_no']}_{side}_{i}",use_container_width=True):
                st.session_state[goals_key]=min(20,int(st.session_state.get(goals_key) or 0)+1);rf()
    if count<8 and st.button("➕ Dodaj strzelca",key=f"sc_add_{tid}_{m['match_no']}_{side}",use_container_width=True):
        st.session_state[count_key]=count+1;rf()
    merged={}
    for i in range(count):
        n=" ".join(str(st.session_state.get(f"sc_name_{tid}_{m['match_no']}_{side}_{i}") or "").strip().split())
        g=int(st.session_state.get(f"sc_goals_{tid}_{m['match_no']}_{side}_{i}") or 0)
        if n and g>0:
            key=n.casefold();merged[key]={"name":n,"goals":int(merged.get(key,{}).get("goals",0))+g}
    return {"team":team_name,"items":list(merged.values())}



def _form_badges_html(values):
    recent=list(values or [])[-5:]
    recent=[None]*max(0,5-len(recent))+recent
    out=[]
    for raw in recent:
        value=str(raw or "").upper()
        label="W" if value=="W" else ("R" if value in {"D","R"} else ("P" if value in {"L","P"} else "–"))
        bg,border,text=("#15803d","#4ade80","#ffffff") if label=="W" else (("#eab308","#fde047","#1f2937") if label=="R" else (("#b91c1c","#f87171","#ffffff") if label=="P" else ("#122334","#31485e","#71869a")))
        out.append(f"<span style='display:inline-grid;place-items:center;width:36px;height:36px;border-radius:10px;background:{bg};border:1px solid {border};color:{text};font-weight:900;margin-left:5px;box-shadow:0 2px 5px rgba(0,0,0,.16)'>{label}</span>")
    return "".join(out)

def render_live_form(ctx,m):
    st.markdown(
        f"<div class='mini-card' style='border-color:#28735d;background:linear-gradient(145deg,#071816,#0b2721);padding:15px 16px;box-shadow:0 8px 24px rgba(0,0,0,.13)'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:10px'><b style='color:#7ff0bd;letter-spacing:.12em'>● FORMA LIVE</b><span class='match-no'>OSTATNIE 5</span></div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;gap:12px;margin:6px 0'><b>{esc(m.get('home_name'))}</b><div>{_form_badges_html(ctx.get('home_form'))}</div></div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;gap:12px;margin:6px 0'><b>{esc(m.get('away_name'))}</b><div>{_form_badges_html(ctx.get('away_form'))}</div></div>"
        f"</div>", unsafe_allow_html=True)

def render_night_facts(ctx):
    lines=(ctx or {}).get('facts') or []
    if lines:
        st.markdown('<div class="mini-card"><div class="match-no">PRZED PIERWSZYM GWIZDKIEM</div>'
                    + "".join(f'<div style="margin-top:5px">{esc(line)}</div>' for line in lines)
                    + '</div>',unsafe_allow_html=True)


def render_scenarios(data):
    if not data:
        return
    items=''.join(f'<div style="display:grid;grid-template-columns:1fr 2fr;gap:12px;padding:8px 0;border-top:1px solid #264059">'
                  f'<b style="color:#67e8f9">{esc(row["label"])}</b><span>{esc(row["outcome"])}</span></div>'
                  for row in data['bands'])
    st.markdown(f'<div class="mini-card"><h4>{esc(data["title"])}</h4>{items}'
                f'<small style="color:#b4c7da">{esc(data["note"])}</small></div>',unsafe_allow_html=True)


def render_forecast(data):
    if not data:
        return
    if data.get('pending'):
        st.caption("Trwa 10 000 symulacji pozostałych meczów…")
        return
    if data.get('unavailable'):
        st.caption("Prognoza chwilowo niedostępna.")
        return
    def pct(v):
        return '&lt;0,1%' if 0<v<.1 else '&gt;99,9%' if 99.9<v<100 else f'{v:.1f}%'.replace('.',',')
    grid='display:grid;grid-template-columns:minmax(0,2fr) 1fr 1fr 1fr;gap:10px;align-items:center;text-align:right'
    rows=[f'<div style="{grid};color:#a7bfd6;font-size:.86em"><span style="text-align:left">Gracz</span>'
          f'<span>{esc(data["final_label"])}</span><b>Tytuł</b><span>Δ tytułu (pp)</span></div>']
    for r in data['rows']:
        delta=r.get('delta')
        color='#63e6af' if delta and delta>0 else '#fda4af' if delta else '#a7bfd6'
        change='—' if delta is None else f'{delta:+.2f}'.replace('.',',')
        rows.append(f'<div style="{grid};padding:8px 0;border-top:1px solid #233d54">'
                    f'<b style="text-align:left;overflow-wrap:anywhere">{esc(r["name"])}</b>'
                    f'<span>{pct(r["final"])}</span><b style="color:#63e6af">{pct(r["champ"])}</b>'
                    f'<span style="color:{color}">{change}</span></div>'
                    f'<div style="height:3px;background:#1a3043"><div style="background:#40dba3;height:100%;width:{r["champ"]}%"></div></div>')
    st.markdown('<div class="mini-card">'+''.join(rows)+'</div>',unsafe_allow_html=True)
    st.caption("10 000 symulacji • ELO, siła drużyn i drabinka. Zmiana szans na tytuł od poprzedniego wyniku. "
               "0% i 100% opisują symulacje, nie przesądzają o awansie.")


def render_match_context(m):
    ctx=db.match_context(m["home_player_id"],m["away_player_id"])
    render_live_form(ctx,m)
    render_night_facts(ctx)
    if not int((db.current_tournament() or {}).get("is_test") or 0):render_competition_preview(m)
    tags=[]
    if ctx.get("rivalry"):tags.append("🔥 RIVALRY")
    if ctx.get("derby"):tags.append("⚔️ DERBY")
    if tags:st.markdown("**"+" · ".join(tags)+"**")
    st.caption(f"H2H: {m['home_name']} {ctx['home_wins']}–{ctx['away_wins']} {m['away_name']} • remisy {ctx['draws']} • mecze {ctx['meetings']}")
    last=ctx.get("last")
    if last:st.caption(f"Ostatnio: {last.get('home_name')} {last.get('home_score')}:{last.get('away_score')} {last.get('away_name')}")



def _absence_reason_label(reason:str) -> str:
    return "🟥 czerwona kartka" if str(reason)=="red_card" else "🚑 kontuzja" if str(reason)=="injury" else str(reason or "absencja")


def _absence_targets_for_schedule(tid:str, schedule:list[dict]) -> dict[int,list[dict]]:
    """Map every active one-match absence to the player's next ACTUALLY pending match.

    This deliberately follows the current LIVE order (including deferred matches), not
    numeric match_no. One absence is shown only at the first pending match involving
    that FIFA Night player, so TV does not incorrectly warn for several future games.
    """
    active=db.active_absences(tid)
    if not active:return {}
    pending=[m for m in schedule if m.get("home_score") is None and str(m.get("match_status") or "pending")!="skipped" and m.get("home_player_id") and m.get("away_player_id")]
    out={}
    for a in active:
        pid=str(a.get("player_id") or "")
        target=next((m for m in pending if pid in {str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")}),None)
        if target:
            out.setdefault(int(target.get("match_no") or 0),[]).append(a)
    return out


def _absence_text(absences:list[dict]) -> str:
    parts=[]
    for a in absences or []:
        footballer=str(a.get("footballer_name") or "?")
        owner=str(a.get("player_name") or "?")
        team=str(a.get("team_name") or "")
        reason=_absence_reason_label(str(a.get("reason") or ""))
        club=f" / {team}" if team else ""
        parts.append(f"{footballer} ({owner}{club}) — {reason}")
    return " • ".join(parts)


def render_match_absences(match:dict, targets:dict[int,list[dict]], *, compact:bool=False) -> None:
    rows=targets.get(int(match.get("match_no") or 0),[]) if match else []
    if not rows:return
    text=_absence_text(rows)
    if compact:
        st.warning(f"🚫 **Pauzują:** {text}")
    else:
        st.markdown("#### 🚫 Absencje na ten mecz")
        st.warning(text)
        st.caption("Czerwona kartka i kontuzja oznaczają pauzę dokładnie w następnym faktycznie rozegranym meczu tego gracza FIFA Night.")



MATCH_SCAN_EVENT_TYPES = [
    "normal_goal", "penalty_goal", "own_goal", "penalty_miss",
    "yellow_card", "red_card", "injury", "substitution", "unknown",
]
MATCH_SCAN_EVENT_LABELS = {
    "normal_goal": "⚽ gol",
    "penalty_goal": "🎯 gol z karnego",
    "own_goal": "↩️ samobój",
    "penalty_miss": "❌🎯 niewykorzystany karny",
    "yellow_card": "🟨 żółta kartka",
    "red_card": "🟥 czerwona kartka",
    "injury": "🚑 kontuzja",
    "substitution": "🔁 zmiana",
    "unknown": "❓ inne / niepewne",
}


def render_live_milestone_alerts(tid:str, *, compact:bool=False) -> None:
    """Show only milestones close enough to matter during live play."""
    try:
        alerts=db.live_global_milestone_alerts(tid)
    except Exception:
        return
    if not alerts:return
    if compact:
        for a in alerts:
            icon=str(a.get("icon") or "💎");msg=str(a.get("message") or a.get("title") or "")
            st.info(f"{icon} **{msg}**")
        return
    for a in alerts:
        kind=str(a.get("kind") or "")
        icon=str(a.get("icon") or "💎");title=str(a.get("title") or "");msg=str(a.get("message") or title)
        if (kind=="match" and int(a.get("left") or 0)==1) or kind=="tournament":
            st.markdown(
                f"<div class='winner' style='padding:14px;margin:8px 0 12px'>"
                f"<div class='match-no'>{esc(icon)} JUBILEUSZ FIFA NIGHT</div>"
                f"<div class='player-big' style='font-size:1.6rem'>{esc(title)}</div>"
                f"<div class='team-small'>{esc(msg)}</div></div>",
                unsafe_allow_html=True
            )
        else:
            st.info(f"{icon} **{msg}**")


def _scan_participants(data:dict) -> list[dict]:
    return [p for p in ((data.get("context") or {}).get("participants") or []) if p.get("player_id")]


def _scan_participant_map(data:dict) -> dict[str,dict]:
    return {str(p.get("player_id")):p for p in _scan_participants(data)}


def _scan_other_player_id(data:dict, player_id:str) -> str | None:
    ids=[str(p.get("player_id")) for p in _scan_participants(data)]
    return next((x for x in ids if x and x!=str(player_id or "")),None)


def _parse_scan_minute(value, fallback_minute=None, fallback_stoppage=None):
    raw=str(value or "").strip().replace("’", "'").replace("′", "'")
    raw=raw.rstrip("'").strip()
    m=re.fullmatch(r"(\d{1,3})(?:\s*\+\s*(\d{1,2}))?",raw)
    if not m:
        minute=fallback_minute if fallback_minute is None else int(fallback_minute)
        stoppage=fallback_stoppage if fallback_stoppage is None else int(fallback_stoppage)
        if minute is None:return None,None,""
        label=f"{minute}+{stoppage}'" if stoppage else f"{minute}'"
        return minute,stoppage,label
    minute=int(m.group(1));stoppage=int(m.group(2)) if m.group(2) else None
    label=f"{minute}+{stoppage}'" if stoppage else f"{minute}'"
    return minute,stoppage,label


def _scan_editor_seed(data:dict) -> dict:
    fn=((data.get("result") or {}).get("fifa_night") or {})
    events=[]
    for i,e in enumerate(fn.get("events") or [],1):
        row=dict(e)
        row["_ui_id"]=f"ai_{i}"
        row["include"]=True
        events.append(row)
    return {
        "scan_id":str(data.get("_ui_scan_id") or time.time_ns()),
        "home_score":fn.get("home_score"),
        "away_score":fn.get("away_score"),
        "home_penalties":fn.get("home_penalties"),
        "away_penalties":fn.get("away_penalties"),
        "events":events,
        "next_id":len(events)+1,
    }


def _scan_event_sort_key(e:dict):
    minute=e.get("minute")
    stoppage=e.get("stoppage")
    return (999 if minute is None else int(minute), -1 if stoppage is None else int(stoppage), int(e.get("_original_order") or 9999))


def _prepare_scan_events_for_save(data:dict, edited_rows:list[dict]) -> list[dict]:
    participants=_scan_participant_map(data)
    context=data.get("context") or {}
    out=[]
    for original_order,row in enumerate(edited_rows,1):
        if not row.get("include",True):continue
        typ=str(row.get("event_type") or "unknown")
        if typ=="unknown":continue
        actor_pid=str(row.get("actor_player_id") or "")
        actor=participants.get(actor_pid)
        if not actor:continue
        minute,stoppage,label=_parse_scan_minute(row.get("minute_label"),row.get("minute"),row.get("stoppage"))
        footballer=" ".join(str(row.get("footballer_name") or "").strip().split())
        related=" ".join(str(row.get("related_footballer_name") or "").strip().split())
        credited_pid=None
        if typ in {"normal_goal","penalty_goal"}:
            credited_pid=actor_pid
        elif typ=="own_goal":
            credited_pid=_scan_other_player_id(data,actor_pid)
        credited=participants.get(str(credited_pid or ""))
        out.append({
            "_original_order":original_order,
            "event_type":typ,
            "minute":minute,"stoppage":stoppage,"minute_label":label,
            "footballer_name":footballer,
            "related_footballer_name":related,
            "actor_player_id":actor_pid,
            "actor_player_name":actor.get("player_name"),
            "actor_team_name":actor.get("team"),
            "credited_player_id":credited_pid,
            "credited_player_name":credited.get("player_name") if credited else None,
            "credited_team_name":credited.get("team") if credited else None,
            "synthetic_de":False,
            "confidence":row.get("confidence") or "manual",
            "source_images":list(row.get("source_images") or []),
            "footballer_resolution":row.get("footballer_resolution") if isinstance(row.get("footballer_resolution"),dict) else None,
            "footballer_confirmed":bool(row.get("footballer_confirmed")),
            "related_footballer_resolution":row.get("related_footballer_resolution") if isinstance(row.get("related_footballer_resolution"),dict) else None,
        })
    out.sort(key=_scan_event_sort_key)
    for idx,e in enumerate(out,1):e["event_order"]=idx
    wb_pid=str(context.get("de_wb_advantage_player_id") or "")
    if context.get("de_wb_bonus") and wb_pid:
        for e in out:
            if e.get("event_type")=="own_goal" and str(e.get("credited_player_id") or "")==wb_pid:
                e["synthetic_de"]=True
                break
    return out


def _scan_goal_validation_for_save(data:dict, hs:int, ass:int, events:list[dict]) -> dict:
    participants=_scan_participant_map(data)
    context=data.get("context") or {}
    home_pid=str(next((p.get("player_id") for p in _scan_participants(data) if p.get("slot")=="home"),"") or "")
    away_pid=str(next((p.get("player_id") for p in _scan_participants(data) if p.get("slot")=="away"),"") or "")
    goal_types={"normal_goal","penalty_goal","own_goal"}
    hg=sum(1 for e in events if e.get("event_type") in goal_types and str(e.get("credited_player_id") or "")==home_pid)
    ag=sum(1 for e in events if e.get("event_type") in goal_types and str(e.get("credited_player_id") or "")==away_pid)
    missing_names=[e for e in events if e.get("event_type") in {"normal_goal","penalty_goal"} and not str(e.get("footballer_name") or "").strip()]
    unknown_credit=[e for e in events if e.get("event_type") in goal_types and not e.get("credited_player_id")]
    unresolved=[]
    for e in events:
        if e.get("event_type") not in {"normal_goal","penalty_goal"}:continue
        res=e.get("footballer_resolution") if isinstance(e.get("footballer_resolution"),dict) else {}
        status=str(res.get("status") or "")
        raw=str(res.get("raw") or "").strip();current=str(e.get("footballer_name") or "").strip()
        same=bool(raw and db._norm_scorer_name(raw)==db._norm_scorer_name(current))
        if status in {"ambiguous","unresolved"} and same and not bool(e.get("footballer_confirmed")):
            unresolved.append(e)
    return {
        "home_goals":hg,"away_goals":ag,
        "complete":hg==int(hs) and ag==int(ass) and not unknown_credit and not missing_names and not unresolved,
        "missing_home":max(int(hs)-hg,0),"missing_away":max(int(ass)-ag,0),
        "over":hg>int(hs) or ag>int(ass),
        "unknown_credit":len(unknown_credit),"missing_goal_names":len(missing_names),
        "unresolved_goal_scorers":len(unresolved),
        "context":context,"participants":participants,
    }


def _render_match_scan_editor(data:dict, tid:str, m:dict):
    no=int(m["match_no"])
    edit_key=f"match_scan_edit_{tid}_{no}"
    scan_id=str(data.get("_ui_scan_id") or "scan")
    edit=st.session_state.get(edit_key)
    if not isinstance(edit,dict) or str(edit.get("scan_id"))!=scan_id:
        edit=_scan_editor_seed(data);st.session_state[edit_key]=edit
    participants=_scan_participant_map(data)
    participant_ids=list(participants)
    if len(participant_ids)!=2:
        st.error("Nie można zapisać odczytu: mecz nie ma dwóch jednoznacznie dopasowanych graczy FIFA Night.")
        return

    st.markdown("#### ✅ Sprawdź / popraw i zapisz")
    st.caption("Możesz poprawić wynik, minutę, typ zdarzenia, piłkarza albo gracza FIFA Night. Dopiero przycisk Zatwierdź zapisze dane do Neona.")
    c1,mid,c2=st.columns([1,.18,1])
    with c1:
        hs=st.number_input(m.get("home_name") or "Gracz 1",min_value=0,max_value=99,value=int(edit.get("home_score") or 0),step=1,key=f"scan_hs_{tid}_{no}_{scan_id}")
    with mid:st.markdown("<div class='score-separator'>:</div>",unsafe_allow_html=True)
    with c2:
        ass=st.number_input(m.get("away_name") or "Gracz 2",min_value=0,max_value=99,value=int(edit.get("away_score") or 0),step=1,key=f"scan_as_{tid}_{no}_{scan_id}")

    knockout=str(m.get("stage") or "") not in ("GROUP","LEAGUE","DUEL_LEG1","DUEL_LEG2") and not str(m.get("stage") or "").startswith("SWISS_")
    try: group_tb=db.group_match_tiebreak_context(tid,no) if str(m.get("stage") or "")=="GROUP" else {"required":False}
    except Exception: group_tb={"required":False}
    group_decider=bool(group_tb.get("required"))
    if group_decider:
        st.warning("⚠️ Ten mecz może rozstrzygnąć awans. Remis po 90 minutach = dogrywka; jeśli nadal remis = karne.")
    pens_default=edit.get("home_penalties") is not None and edit.get("away_penalties") is not None
    aggregate_tie=m.get("stage")=="DUEL_LEG2" and m.get("aggregate_offset") is not None and int(hs)-int(ass)+int(m["aggregate_offset"])==0
    show_pens=bool(aggregate_tie or (not str(m.get("stage")).startswith("DUEL_LEG") and (pens_default or ((knockout or group_decider) and int(hs)==int(ass)))))
    use_pens=False;hp=ap=None
    if show_pens:
        use_pens=st.checkbox("🎯 Mecz rozstrzygnięty serią karnych",value=pens_default,key=f"scan_use_pens_{tid}_{no}_{scan_id}")
        if use_pens:
            pc1,pc2=st.columns(2)
            with pc1:hp=st.number_input(f"Karne — {m.get('home_name')}",0,30,int(edit.get("home_penalties") or 0),1,key=f"scan_hp_{tid}_{no}_{scan_id}")
            with pc2:ap=st.number_input(f"Karne — {m.get('away_name')}",0,30,int(edit.get("away_penalties") or 0),1,key=f"scan_ap_{tid}_{no}_{scan_id}")

    with st.expander("✏️ Korekta wydarzeń",expanded=False):
        st.caption("Dla samobója wybierz gracza FIFA Night, którego piłkarz strzelił samobója — gol zostanie automatycznie przypisany przeciwnikowi.")
        rendered=[]
        for idx,row in enumerate(edit.get("events") or []):
            uid=str(row.get("_ui_id") or f"e{idx}")
            st.markdown(f"**Wydarzenie {idx+1}**")
            c0,c1,c2,c3,c4=st.columns([.65,1.0,1.75,2.1,1.75])
            with c0:
                include=st.checkbox("✓",value=bool(row.get("include",True)),key=f"scan_inc_{tid}_{no}_{scan_id}_{uid}",label_visibility="collapsed")
            with c1:
                minute_value=str(row.get("minute_label") or (f"{row.get('minute')}'" if row.get("minute") is not None else ""))
                minute_label=st.text_input("Minuta",value=minute_value,key=f"scan_min_{tid}_{no}_{scan_id}_{uid}",label_visibility="collapsed",placeholder="90+2'")
            with c2:
                current_type=str(row.get("event_type") or "unknown")
                if current_type not in MATCH_SCAN_EVENT_TYPES:current_type="unknown"
                event_type=st.selectbox("Typ",MATCH_SCAN_EVENT_TYPES,index=MATCH_SCAN_EVENT_TYPES.index(current_type),format_func=lambda x:MATCH_SCAN_EVENT_LABELS.get(x,x),key=f"scan_type_{tid}_{no}_{scan_id}_{uid}",label_visibility="collapsed")
            with c3:
                footballer=st.text_input("Piłkarz",value=str(row.get("footballer_name") or ""),key=f"scan_footballer_{tid}_{no}_{scan_id}_{uid}",label_visibility="collapsed",placeholder=("Wchodzi" if event_type=="substitution" else "Piłkarz"))
            with c4:
                actor_pid=str(row.get("actor_player_id") or "")
                options=[""]+participant_ids
                actor_sel=st.selectbox("Gracz FIFA Night",options,index=options.index(actor_pid) if actor_pid in options else 0,format_func=lambda pid:"— wybierz —" if not pid else f"{participants[pid].get('player_name')} ({participants[pid].get('team')})",key=f"scan_actor_{tid}_{no}_{scan_id}_{uid}",label_visibility="collapsed")
            resolution=row.get("footballer_resolution") if isinstance(row.get("footballer_resolution"),dict) else {}
            if resolution.get("status")=="ambiguous" and resolution.get("candidates") and db._norm_scorer_name(str(resolution.get("raw") or ""))==db._norm_scorer_name(footballer):
                candidates=list(dict.fromkeys([str(footballer)]+[str(x) for x in resolution.get("candidates") or [] if str(x)]))
                footballer=st.selectbox(
                    f"Rozpoznano skrót „{resolution.get('raw') or footballer}” — wybierz zawodnika",candidates,
                    index=0,key=f"scan_resolve_{tid}_{no}_{scan_id}_{uid}"
                )
            footballer_confirmed=bool(row.get("footballer_confirmed"))
            if resolution.get("status")=="unresolved" and db._norm_scorer_name(str(resolution.get("raw") or ""))==db._norm_scorer_name(str(footballer or "")):
                st.warning(f"AI odczytało „{resolution.get('raw') or footballer}”, ale odczyt jest niepewny lub nazwisko pasuje do drugiej drużyny. Popraw je albo potwierdź ręcznie.")
                footballer_confirmed=st.checkbox("Potwierdzam, że to właściwy piłkarz",value=footballer_confirmed,key=f"scan_confirm_footballer_{tid}_{no}_{scan_id}_{uid}")
            related=str(row.get("related_footballer_name") or "")
            if event_type=="substitution":
                related=st.text_input("Schodzi z boiska",value=related,key=f"scan_related_{tid}_{no}_{scan_id}_{uid}",placeholder="Piłkarz schodzący")
                related_resolution=row.get("related_footballer_resolution") if isinstance(row.get("related_footballer_resolution"),dict) else {}
                if related_resolution.get("status")=="ambiguous" and related_resolution.get("candidates"):
                    related_candidates=list(dict.fromkeys([str(related)]+[str(x) for x in related_resolution.get("candidates") or [] if str(x)]))
                    related=st.selectbox(f"Skrót „{related_resolution.get('raw') or related}” — kto schodzi?",related_candidates,index=0,key=f"scan_related_resolve_{tid}_{no}_{scan_id}_{uid}")
                st.caption("🔁 Dla zmiany: pole „Wchodzi” = zmiennik, a „Schodzi z boiska” = zawodnik zastępowany. Ta informacja służy m.in. do odznaki Joker.")
            rendered.append({**row,"include":include,"minute_label":minute_label,"event_type":event_type,"footballer_name":footballer,"related_footballer_name":related,"actor_player_id":actor_sel,"footballer_confirmed":footballer_confirmed})
            st.divider()
        edit["events"]=rendered
        if st.button("➕ Dodaj wydarzenie ręcznie",use_container_width=True,key=f"scan_add_event_{tid}_{no}_{scan_id}"):
            n=int(edit.get("next_id") or 1);edit["next_id"]=n+1
            first=participant_ids[0] if participant_ids else ""
            edit.setdefault("events",[]).append({"_ui_id":f"manual_{n}","include":True,"event_type":"normal_goal","minute":None,"stoppage":None,"minute_label":"","footballer_name":"","related_footballer_name":"","actor_player_id":first,"confidence":"manual","source_images":[]})
            st.session_state[edit_key]=edit;rf()

    final_events=_prepare_scan_events_for_save(data,edit.get("events") or [])
    check=_scan_goal_validation_for_save(data,int(hs),int(ass),final_events)
    home_name=m.get("home_name") or "HOME";away_name=m.get("away_name") or "AWAY"
    if check["complete"]:
        st.success(f"✅ Bramki po korekcie zgadzają się z wynikiem: {home_name} {check['home_goals']}:{check['away_goals']} {away_name}.")
    elif check["over"]:
        st.error(f"⚠️ Za dużo bramek w wydarzeniach: rozpoznano {check['home_goals']}:{check['away_goals']}, a wynik to {int(hs)}:{int(ass)}.")
    else:
        extra=[]
        if check["missing_home"]:extra.append(f"{home_name}: brakuje {check['missing_home']}")
        if check["missing_away"]:extra.append(f"{away_name}: brakuje {check['missing_away']}")
        if check["unknown_credit"]:extra.append("są gole bez przypisanego gracza")
        if check["missing_goal_names"]:extra.append("są gole bez nazwiska strzelca")
        if check.get("unresolved_goal_scorers"):extra.append(f"{check['unresolved_goal_scorers']} strzelec/strzelcy wymagają wyboru lub potwierdzenia")
        st.warning("⚠️ Odczyt wymaga korekty: "+("; ".join(extra) or "sprawdź wydarzenia"))

    save_col,discard_col=st.columns([3,1])
    with save_col:
        confirm=st.button("✅ ZATWIERDŹ ODCZYT I ZAPISZ MECZ",type="primary",use_container_width=True,key=f"scan_confirm_{tid}_{no}_{scan_id}")
    with discard_col:
        discard=st.button("↩️ Odrzuć odczyt",use_container_width=True,key=f"scan_discard_{tid}_{no}_{scan_id}")
    if discard:
        st.session_state.pop(f"match_scan_preview_{tid}_{no}",None);st.session_state.pop(edit_key,None);rf()
    if confirm:
        if not check["complete"]:
            st.error("Nie zapisano. Najpierw popraw wydarzenia tak, aby wszystkie bramki zgadzały się z wynikiem.")
            return
        if aggregate_tie or (knockout and int(hs)==int(ass)):
            if not use_pens or hp is None or ap is None or int(hp)==int(ap):
                st.error("Nie zapisano. Remis w dwumeczu wymaga wyniku serii karnych." if aggregate_tie else "Nie zapisano. Remis w fazie pucharowej wymaga wyniku serii karnych.")
                return
        try:
            db.save_result(tid,no,int(hs),int(ass),int(hp) if use_pens and hp is not None else None,int(ap) if use_pens and ap is not None else None,events=final_events,summary_preview=data.get("summary_preview"))
            version=normalize_game_version((data.get("context") or {}).get("game_version"))
            for row in final_events:
                team=str(row.get("actor_team_name") or "")
                if team:db.learn_saved_event_names(version,team,row)
        except ValueError as exc:
            st.error(str(exc));return
        st.session_state.pop(f"match_scan_preview_{tid}_{no}",None);st.session_state.pop(edit_key,None)
        st.toast("✅ Mecz zapisany ze zdjęć EA FC.")
        rf()


def _render_match_scan_result(data:dict, tid:str, m:dict):
    result=data.get("result") or {}
    fn=result.get("fifa_night") or {}
    context=data.get("context") or {}
    participants={str(p.get("slot")):p for p in (context.get("participants") or [])}
    home=participants.get("home") or {}
    away=participants.get("away") or {}

    if not fn.get("mapping_ok"):
        st.error("Nie udało się pewnie dopasować drużyn ze screena do graczy FIFA Night. Nie zapisuj tego odczytu — sprawdź, czy nazwy obu drużyn są widoczne na zdjęciach.")
    else:
        left_slot=fn.get("left_slot"); right_slot=fn.get("right_slot")
        left_p=participants.get(str(left_slot)) or {}; right_p=participants.get(str(right_slot)) or {}
        st.success(
            f"Dopasowanie drużyn: LEWA → {left_p.get('player_name','?')} ({left_p.get('team','?')}) • "
            f"PRAWA → {right_p.get('player_name','?')} ({right_p.get('team','?')})"
        )

    hs=fn.get("home_score"); ass=fn.get("away_score")
    if hs is not None and ass is not None:
        st.markdown(f"### {home.get('player_name') or m.get('home_name')} **{hs} : {ass}** {away.get('player_name') or m.get('away_name')}")
        st.caption(f"Drużyny: {home.get('team','—')} — {away.get('team','—')}")
    else:
        st.warning("Nie udało się jednoznacznie przypisać wyniku do graczy FIFA Night.")

    events=fn.get("events") or []
    goal_types={"normal_goal","penalty_goal","own_goal"}
    goals=[e for e in events if e.get("event_type") in goal_types]
    cards=[e for e in events if e.get("event_type") in {"yellow_card","red_card"}]
    injuries=[e for e in events if e.get("event_type")=="injury"]
    penalties_missed=[e for e in events if e.get("event_type")=="penalty_miss"]
    other=[e for e in events if e.get("event_type") not in goal_types|{"yellow_card","red_card","injury","penalty_miss"}]

    st.markdown("#### ⚽ Bramki")
    if not goals:
        st.info("Nie rozpoznano bramek.")
    for e in goals:
        minute=e.get("minute_label") or (f"{e.get('minute')}'" if e.get("minute") is not None else "?")
        typ=e.get("event_type")
        if typ=="own_goal":
            tech=" • bonus DE (techniczny)" if e.get("synthetic_de") else ""
            st.write(
                f"**{minute}** • SAMOBÓJ: {e.get('footballer_name') or '?'} "
                f"({e.get('actor_player_name') or '?'} / {e.get('actor_team_name') or '?'}) → "
                f"gol dla **{e.get('credited_player_name') or '?'}**{tech}"
            )
        else:
            suffix=" (karny)" if typ=="penalty_goal" else ""
            st.write(
                f"**{minute}** • {e.get('footballer_name') or '?'}{suffix} → "
                f"**{e.get('credited_player_name') or '?'}** ({e.get('credited_team_name') or '?'})"
            )

    validation=fn.get("goal_validation") or {}
    if validation.get("status")=="complete":
        st.success(
            f"✅ Komplet bramek: {validation.get('recognized_home')}:{validation.get('recognized_away')} "
            f"zgadza się z wynikiem meczu."
        )
    elif validation.get("status")=="missing_goals":
        st.warning(
            f"⚠️ Brakuje bramek: {home.get('player_name','HOME')} — {validation.get('missing_home')}, "
            f"{away.get('player_name','AWAY')} — {validation.get('missing_away')}. Dodaj kolejne screeny."
        )
    elif validation.get("status")=="overcount":
        st.error("⚠️ Rozpoznano więcej zdarzeń bramkowych niż wskazuje wynik — odczyt wymaga korekty.")
    elif validation.get("status")=="mapping_unknown":
        st.error("⚠️ Nie udało się dopasować stron ekranu do wylosowanych drużyn FIFA Night.")
    else:
        st.warning("⚠️ Odczyt wymaga sprawdzenia przed zapisaniem.")

    if cards or injuries or penalties_missed or other:
        with st.expander("🟨🟥🚑 Pozostałe wydarzenia",expanded=False):
            for e in cards:
                minute=e.get("minute_label") or (f"{e.get('minute')}'" if e.get("minute") is not None else "?")
                icon="🟥" if e.get("event_type")=="red_card" else "🟨"
                st.write(f"{icon} {minute} • {e.get('footballer_name') or '?'} → **{e.get('actor_player_name') or '?'}**")
            for e in injuries:
                minute=e.get("minute_label") or (f"{e.get('minute')}'" if e.get("minute") is not None else "?")
                st.write(f"🚑 {minute} • kontuzja: {e.get('footballer_name') or '?'} → **{e.get('actor_player_name') or '?'}**")
            for e in penalties_missed:
                minute=e.get("minute_label") or (f"{e.get('minute')}'" if e.get("minute") is not None else "?")
                st.write(f"❌⚽ {minute} • niewykorzystany karny: {e.get('footballer_name') or '?'} → **{e.get('actor_player_name') or '?'}**")
            for e in other:
                minute=e.get("minute_label") or (f"{e.get('minute')}'" if e.get("minute") is not None else "?")
                st.write(f"{minute} • {e.get('event_type')} • {e.get('footballer_name') or '?'}")

    hp=fn.get("home_penalties"); ap=fn.get("away_penalties")
    if hp is not None and ap is not None:
        st.info(f"🎯 Seria karnych: {home.get('player_name','HOME')} {hp}:{ap} {away.get('player_name','AWAY')} — same strzały z serii nie są liczone jako gole/karne przyznane.")

    st.caption(
        f"Zdjęcia: {data.get('image_count',0)} • "
        f"czas odczytu: {int(data.get('processing_time_ms') or 0)/1000:.2f} s"
    )
    _render_match_scan_editor(data,tid,m)


def render_match_vision_scan(tid:str,m:dict,fmt:str):
    no=int(m["match_no"])
    state_key=f"match_scan_preview_{tid}_{no}"
    expanded=bool(st.session_state.get(state_key))
    with st.expander("📷 Odczytaj wynik i wydarzenia ze zdjęć EA FC",expanded=expanded):
        st.caption("Dodaj tyle screenów zakładki Wydarzenia, ile potrzeba. Odczyt dopasuje drużyny ze zdjęcia do wylosowanych drużyn graczy — lewa i prawa strona nie są z góry traktowane jako home/away.")
        api_url=fifa_night_api_url()
        uploaded=st.file_uploader(
            "Zdjęcia Wydarzeń — bez sztywnego limitu",
            type=["jpg","jpeg","png","webp"],accept_multiple_files=True,
            key=f"match_scan_files_{tid}_{no}",
        )
        if uploaded:
            st.caption(f"Dodano zdjęć: {len(uploaded)}")
        c1,c2=st.columns([3,1])
        with c1:
            go=st.button("🔍 ODCZYTAJ TEN MECZ",type="primary",use_container_width=True,key=f"match_scan_go_{tid}_{no}")
        with c2:
            clear=st.button("Wyczyść",use_container_width=True,key=f"match_scan_clear_{tid}_{no}")
        if clear:
            st.session_state.pop(state_key,None)
            st.session_state.pop(f"match_scan_edit_{tid}_{no}",None)
            rr()
        if go:
            if not api_url:
                st.error("Brak adresu FastAPI.")
            elif not uploaded:
                st.error("Dodaj co najmniej jedno zdjęcie.")
            elif not admin_password():
                st.error("Brak ADMIN_PASSWORD w Streamlit Secrets.")
            else:
                multipart=[("images",(f.name,f.getvalue(),f.type or "image/jpeg")) for f in uploaded]
                with st.spinner("Odczytuję wynik, gole, karne, samobóje, kartki i kontuzje oraz dopasowuję drużyny do graczy FIFA Night..."):
                    try:
                        r=requests.post(
                            f"{api_url}/api/v1/tournaments/{tid}/matches/{no}/scan-preview",
                            files=multipart,headers={"X-Admin-Password":admin_password()},timeout=180,
                        )
                        data=r.json()
                    except requests.RequestException as e:
                        st.error(f"Nie udało się połączyć z FastAPI: {e}");data=None
                    except Exception:
                        st.error("FastAPI zwróciło odpowiedź, której nie udało się odczytać.");data=None
                if data is not None:
                    if not r.ok:
                        st.error(f"Błąd API ({r.status_code}): {data.get('detail') if isinstance(data,dict) else data}")
                    else:
                        data["_ui_scan_id"]=str(time.time_ns())
                        st.session_state[state_key]=data
                        st.session_state.pop(f"match_scan_edit_{tid}_{no}",None)
                        rr()
        data=st.session_state.get(state_key)
        if isinstance(data,dict):
            _render_match_scan_result(data,tid,m)


def score_form(tid,m,fmt):
    no=int(m["match_no"]);pending=st.session_state.get("pending_ko")
    if pending and pending.get("tid")==tid and pending.get("no")==no:
        st.markdown("### ⚽ Karne o awans" if pending.get("group_decider") else "### ⚽ Karne")
        if pending.get("group_decider"):st.caption("Dogrywka nadal nie dała rozstrzygnięcia — wpisz wynik serii karnych.")
        with st.form(f"pens_{tid}_{no}"):
            c1,c2=st.columns(2)
            with c1:hp=st.number_input(m["home_name"],0,30,4,1,key=f"hp_{tid}_{no}")
            with c2:ap=st.number_input(m["away_name"],0,30,3,1,key=f"ap_{tid}_{no}")
            ok=st.form_submit_button("✅ ZATWIERDŹ KARNE",type="primary",use_container_width=True)
        if ok:
            if hp==ap:st.error("Karne muszą wskazać zwycięzcę.")
            else:
                try:
                    db.save_result(tid,no,pending["hs"],pending["as"],int(hp),int(ap),pending.get("scorers"));st.session_state.pop("pending_ko",None);rf()
                except ValueError as e:st.error(str(e))
        if st.button("↩️ Zmień wynik przed karnymi",use_container_width=True,key=f"change_{tid}_{no}"):st.session_state.pop("pending_ko",None);rf()
        return
    wb_bonus = fmt in ("double4","double5","double6","double7","double8","double9","double10") and m.get("stage")=="FINAL"
    try: group_tb=db.group_match_tiebreak_context(tid,no) if str(m.get("stage") or "")=="GROUP" else {"required":False}
    except Exception: group_tb={"required":False}
    group_decider=bool(group_tb.get("required"))
    if m.get("stage")=="DUEL_LEG2" and m.get("aggregate_offset") is not None:
        st.caption(f"Pierwszy mecz: {m.get('first_leg_home_score')}:{m.get('first_leg_away_score')}")
    start_home = 1 if wb_bonus else 0
    if wb_bonus and st.session_state.get(f"hs_{tid}_{no}",1) < 1:st.session_state[f"hs_{tid}_{no}"]=1
    if group_decider:
        st.warning("⚠️ **MECZ O AWANS:** jeśli po 90 minutach będzie remis, gracie dogrywkę. Jeśli po dogrywce nadal remis — karne. Nie kończcie meczu na remisie.")
    render_match_vision_scan(tid,m,fmt)
    st.markdown("#### ✍️ Wpisanie ręczne / korekta")
    c1,mid,c2=st.columns([1,.18,1])
    with c1:hs=st.number_input(m["home_name"],min_value=start_home,max_value=99,value=start_home,step=1,key=f"hs_{tid}_{no}")
    with mid:st.markdown("<div class='score-separator'>:</div>",unsafe_allow_html=True)
    with c2:ass=st.number_input(m["away_name"],min_value=0,max_value=99,value=0,step=1,key=f"as_{tid}_{no}")
    if m.get("stage")=="DUEL_LEG2" and m.get("first_leg_home_score") is not None:
        st.markdown(f"**Wynik łączny: {m['first_leg_home_score']+int(hs)}:{m['first_leg_away_score']+int(ass)}**")
    st.divider()
    st.markdown("### ⚽ Strzelcy — opcjonalnie")
    st.caption("Domyślnie są 3 kompaktowe wiersze na drużynę. Możesz dodać kolejne lub zostawić wszystko puste.")
    sc1,sc2=st.columns(2)
    with sc1:home_sc=_scorer_side_form(tid,m,"home",m["home_team"],m["home_name"])
    with sc2:away_sc=_scorer_side_form(tid,m,"away",m["away_team"],m["away_name"])
    if wb_bonus:st.caption("Bonusowe 1:0 z Winners Bracket nie ma strzelca.")
    if st.button("✅ ZATWIERDŹ WYNIK",type="primary",use_container_width=True,key=f"save_score_{tid}_{no}"):
        scorers={"home":home_sc,"away":away_sc};ko=m["stage"] not in ("GROUP","LEAGUE","DUEL_LEG1","DUEL_LEG2") and not str(m.get("stage") or "").startswith("SWISS_")
        if (m.get("stage")=="DUEL_LEG2" and m.get("aggregate_offset") is not None and int(hs)-int(ass)+int(m["aggregate_offset"])==0) or ((ko or group_decider) and int(hs)==int(ass)):st.session_state.pending_ko={"tid":tid,"no":no,"hs":int(hs),"as":int(ass),"scorers":scorers,"group_decider":group_decider};rf()
        else:
            try:db.save_result(tid,no,int(hs),int(ass),scorers=scorers);rf()
            except ValueError as e:st.error(str(e))


def render_special_event(tid:str, b:dict) -> bool:
    fmt=b["meta"]["format_key"]
    if fmt=="double7":
        state=db.double7_combined_draw_state(tid)
        if state and not state.get("ack"):
            st.markdown("### 🎱 Losowanie Double Elimination")
            st.caption("Jednym losowaniem ustalamy pary Winners Bracket i Szczęśliwy los w Losers Bracket.")
            if not state.get("selected"):
                action=st.empty()
                with action.container():
                    go=st.button("🎰 LOSUJ DRABINKĘ",type="primary",use_container_width=True,key=f"d7_combo_draw_{tid}")
                if go:
                    action.empty()
                    revealed=db.reveal_double7_combined_draw(tid)
                    # Start the reveal animation from the data returned by the write itself.
                    # No extra fragment rerun/read is needed before showing it.
                    render_double7_combined_draw(revealed.get("pairs",[]),revealed.get("candidates",[]),revealed.get("selected_lucky"))
                    st.button("➡️ DRABINKA GOTOWA",type="primary",use_container_width=True,key=f"d7_combo_ack_{tid}")
            else:
                render_double7_combined_draw(state.get("pairs",[]),state.get("candidates",[]),state.get("selected_lucky"))
                if st.button("➡️ DRABINKA GOTOWA",type="primary",use_container_width=True,key=f"d7_combo_ack_{tid}"):
                    db.ack_double7_combined_draw(tid);rf()
            return True
    if fmt=="double8":
        state=db.double_wb_draw_state(tid)
        if state and not state.get("ack"):
            st.markdown("### 🎱 Losowanie par Winners Bracket")
            if not state.get("selected"):
                action=st.empty()
                with action.container():
                    go=st.button("🎰 LOSUJ PARY WINNERS",type="primary",use_container_width=True,key=f"wb_pair_draw_{fmt}_{tid}")
                if go:
                    action.empty()
                    revealed=db.reveal_double_wb_draw(tid)
                    render_double_wb_pairing_draw(fmt,revealed.get("pairs",[]))
                    st.button("➡️ DRABINKA GOTOWA",type="primary",use_container_width=True,key=f"wb_pair_ack_{fmt}_{tid}")
            else:
                render_double_wb_pairing_draw(fmt,state.get("pairs",[]))
                if st.button("➡️ DRABINKA GOTOWA",type="primary",use_container_width=True,key=f"wb_pair_ack_{fmt}_{tid}"):
                    db.ack_double_wb_draw(tid);rf()
            return True
    if fmt=="double5":
        state=db.double5_draw_state(tid)
        if state and not state.get("ack"):
            st.markdown("### 🎱 Losowanie przeciwnika dla Szczęśliwego losu")
            if not state.get("selected"):
                names=" • ".join(c["name"] for c in state.get("candidates",[]))
                st.markdown(f"**{esc(state['player_name'])}** czeka. W puli: **{esc(names)}**")
                action=st.empty()
                with action.container():
                    go=st.button("🎰 LOSUJ PRZECIWNIKA",type="primary",use_container_width=True,key=f"d5_mid_{tid}")
                if go:
                    action.empty()
                    selected=db.reveal_double5_opponent(tid)
                    render_double5_mid_draw(state["player_name"],state.get("candidates",[]),selected)
                    st.button("➡️ GRAMY DALEJ",type="primary",use_container_width=True,key=f"d5_mid_ack_{tid}")
            else:
                render_double5_mid_draw(state["player_name"],state.get("candidates",[]),state["selected"])
                if st.button("➡️ GRAMY DALEJ",type="primary",use_container_width=True,key=f"d5_mid_ack_{tid}"):
                    db.ack_double5_draw(tid);rf()
            return True
    if fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf"):
        state=db.group_playoff_reveal_state(tid)
        if state:
            render_playoff_reveal(fmt,state.get("pairs",[]),state.get("direct",[]))
            if st.button("🔥 ZACZYNAMY FAZĘ PUCHAROWĄ",type="primary",use_container_width=True,key=f"po_ack_{tid}"):
                db.ack_group_playoffs(tid);rf()
            return True
    state=db.big_visible_draw_state(tid)
    if state:
        random_draw=bool(state.get("is_random_draw",True))
        swiss_draw=str(state.get("kind") or "").startswith("swiss")
        if swiss_draw:
            rnd=(str(state.get("kind") or "").rsplit("_",1)[-1] or "?")
            st.markdown(f"### 🇨🇭 Pary — runda {rnd}")
        else:
            st.markdown("### 🎲 Losowanie w trakcie turnieju" if random_draw else "### ✅ Pary ustalone")
        # Use the same cinematic pair-draw renderer on the controller that the TV
        # already uses.  Previously the controller fell back to raw markdown lines
        # ("A vs B" + a green BYE box), which made genuine DE/Swiss draws look
        # unfinished and inconsistent with the public screen.
        title=None
        kind=str(state.get("kind") or "")
        if kind.startswith("double9"):
            title="DOUBLE ELIMINATION • LOSERS BRACKET"
        elif kind.startswith("double10"):
            title="DOUBLE ELIMINATION • LOSERS BRACKET"
        elif kind.startswith("double"):
            title="DOUBLE ELIMINATION • LOSOWANIE DRABINKI"
        elif kind.startswith("groups9"):
            title="FAZA PUCHAROWA • LOSOWANIE PAR"
        elif kind.startswith("swiss"):
            title=f"SWISS • RUNDA {kind.rsplit('_',1)[-1]}"
        render_visible_pair_draw(state,title=title)
        ack_label="✅ ZATWIERDŹ PARY / ROZPOCZNIJ RUNDĘ" if swiss_draw else ("✅ ZATWIERDŹ LOSOWANIE" if random_draw else "✅ ZATWIERDŹ PARY")
        if st.button(ack_label,type="primary",use_container_width=True,key=f"big_draw_ack_{tid}_{state.get('kind')}"):
            db.ack_big_visible_draw(tid,state.get("kind"));rf()
        return True
    return False


@st.fragment
def live(tid:str):
    b=db.bundle(tid);t=b["tournament"];meta=b["meta"];fmt=meta["format_key"];extra=meta.get("extra") or {}
    if t["status"]=="completed":
        summary=db.tournament_summary(tid);champ=summary.get("champion") or "Zwycięzca"
        finance=db.finance_event(tid) if not int(t.get("is_test") or 0) else None
        if fmt=="duel1v1":
            m=next((x for x in b.get("matches",[]) if x.get("home_score") is not None),None)
            score=(f"{m.get('home_score')}:{m.get('away_score')}" if m else "—")
            if m and m.get("home_penalties") is not None:score+=f" (k. {m.get('home_penalties')}:{m.get('away_penalties')})"
            st.markdown(f'<div class="winner"><div class="match-no">ZWYCIĘZCA 1 VS 1</div><div style="font-size:3rem">⚔️</div><div class="player-big">{esc(champ)}</div></div>',unsafe_allow_html=True)
            if st.session_state.get("celebrated")!=tid:st.balloons();st.session_state.celebrated=tid
            if extra.get("two_leg"):render_duel_aggregate(b.get("matches") or [])
            elif m:st.success(f"**{esc(m.get('home_name'))} {score} {esc(m.get('away_name'))}**")
            if finance and int(finance.get("prize_cents") or 0)>0:
                st.info(f"💰 Zwycięzca otrzymuje **{pln_cents(finance['prize_cents'])} zł**. Mecz 1v1 nie rusza jackpotu turniejowego.")
            elif float((meta.get("extra") or {}).get("stake_per_player") or 0)<=0:
                st.caption("Mecz bezpłatny.")
            st.caption("Wynik liczy się do H2H, formy i statystyk meczowych, ale nie do tytułów, finałów ani Gracza Sezonu.")
            if t["is_test"]:st.info("Mecz testowy — nie liczy się do statystyk oficjalnych.")
            if st.button("➕ NOWY MECZ 1 VS 1",type="primary",use_container_width=True,key=f"new_duel_{tid}"):
                db.start_new()
                if controller_access():
                    st.session_state.start_view="fifa";st.session_state["fifa_variant_0"]="1 vs 1"
                else:
                    st.session_state.public_view="fifa";st.session_state["fifa_variant_1"]="1 vs 1"
                rr()
            return

        export_meta=db.tournament_export_meta(tid)
        png_bytes=tournament_summary_png_cached(b,summary,export_meta.get("official_no"))
        file_tag=f"turniej-{export_meta.get('official_no') or 'test'}-{str(export_meta.get('completed_at') or export_meta.get('created_at') or '')[:10]}".strip('-')
        st.markdown(f'<div class="winner"><div class="match-no">MISTRZ TURNIEJU</div><div style="font-size:3rem">🏆</div><div class="player-big">{esc(champ)}</div></div>',unsafe_allow_html=True)
        if st.session_state.get("celebrated")!=tid:st.balloons();st.session_state.celebrated=tid
        st.markdown("### 📋 Podsumowanie turnieju")
        stake=float((meta.get("extra") or {}).get("stake_per_player") or 0)
        cash_names=list((meta.get("extra") or {}).get("cash_player_names") or [])
        if stake>0:
            cash_count=len(cash_names) if "cash_player_names" in (meta.get("extra") or {}) else len(b.get("players",[]))
            st.info(f"💰 **Stawka:** {pln_value(stake)} zł / płacąca osoba • **wpłaty tego turnieju:** {pln_value(stake*cash_count)} zł • płaci: {cash_count}/{len(b.get('players',[]))}")
        if finance:
            jin=int(finance.get("jackpot_in_cents") or 0);jout=int(finance.get("jackpot_out_cents") or 0);prize=int(finance.get("prize_cents") or 0)
            if jin>0:st.warning(f"🎰 Do tego turnieju wszedł jackpot **{pln_cents(jin)} zł**.")
            if prize>0:st.success(f"💸 Do odbioru przez **{finance.get('prize_winner_name') or champ}**: **{pln_cents(prize)} zł**.")
            elif jout>0 and int(finance.get("contribution_cents") or 0)>0:
                st.warning(f"🎰 Mistrz nie grał za kasę — **{pln_cents(jout)} zł** przechodzi jako jackpot na następny oficjalny płatny turniej.")
        champ_record=summary.get("champion_record") or {}
        champ_team=next((p.get("team") for p in b.get("players",[]) if p.get("name")==champ),"—")
        st.success(f"🏆 **1. miejsce: {champ} • {champ_team}**\n\nBilans: {champ_record.get('w',0)}W / {champ_record.get('d',0)}R / {champ_record.get('l',0)}P • Bramki {champ_record.get('gf',0)}:{champ_record.get('ga',0)}")
        third=summary.get("third_place") or {};third_places=summary.get("third_places") or ([third] if third else []);fourth=summary.get("fourth_place") or {}
        runner_name=summary.get("runner_up") or "—";runner_team=next((p.get("team") for p in b.get("players",[]) if p.get("name")==runner_name),"—")
        st.markdown("#### 🏅 Klasyfikacja")
        p1,p2,p3=st.columns(3);p1.info(f"🥈 **2. miejsce:** {runner_name} • {runner_team}")
        if len(third_places)>1:
            p2.info("🥉 **3. miejsce ex aequo:** " + " / ".join(f"{x.get('name','—')} • {x.get('team','—')}" for x in third_places))
        elif third:p2.info(f"🥉 **3. miejsce:** {third.get('name','—')} • {third.get('team','—')}")
        if fourth:p3.info(f"4️⃣ **4. miejsce:** {fourth.get('name','—')} • {fourth.get('team','—')}")
        c1,c2=st.columns(2)
        if summary.get("biggest"):c1.info(f"💥 Największe zwycięstwo: **{summary['biggest']['home']} {summary['biggest']['score']} {summary['biggest']['away']}**")
        if summary.get("highest"):c2.info(f"🎯 Najbardziej bramkowy mecz: **{summary['highest']['home']} {summary['highest']['score']} {summary['highest']['away']}**")
        mot=summary.get("match_of_tournament")
        if mot:
            mot_score=mot["score"]
            if mot.get("home_penalties") is not None and mot.get("away_penalties") is not None:mot_score+=f" (k. {mot['home_penalties']}:{mot['away_penalties']})"
            st.warning(f"🎬 **Mecz turnieju:** {mot['home']} {mot_score} {mot['away']} • {stage_name({'stage':mot.get('stage'),'group_name':mot.get('group_name') or ''})}")
        if summary.get("real_top_scorer"):st.success(f"🥇 Strzelec turnieju: **{summary['real_top_scorer']['name']} — {summary['real_top_scorer']['goals']} goli**")
        else:st.info("⚽ **Strzelcy:** nie uzupełniono strzelców w tym turnieju.")
        if summary.get("rivalry_match"):st.info(f"🔥 Rivalry match turnieju: **{summary['rivalry_match']['home']} {summary['rivalry_match']['score']} {summary['rivalry_match']['away']}**")
        if summary.get("new_records"):
            st.markdown("#### 🆕 Nowe rekordy")
            for r in summary["new_records"]:st.success(r)
        if not int(t.get("is_test") or 0):
            unlocked_now=db.achievements_unlocked_in_tournament(tid)
            milestones_now=db.milestones_in_tournament(tid)
            if unlocked_now:
                st.markdown("#### 🔓 Odblokowane podczas tego FIFA Night")
                for a in unlocked_now:st.success(f"{a.get('icon','🏅')} **{a.get('player_name')} — {a.get('name')}**{f' • {a.get("detail")}' if a.get('detail') else ''}")
            if milestones_now:
                st.markdown("#### 🏛️ Kamienie milowe tego FIFA Night")
                for x in milestones_now:st.info(f"{x.get('icon','💎')} **{x.get('title')}**{f' • {x.get("detail")}' if x.get('detail') else ''}")
        st.markdown("### 🖼️ Eksport")
        e1,e2=st.columns(2)
        with e1:st.download_button("📸 Pobierz podsumowanie PNG",data=png_bytes,file_name=f"{file_tag}.png",mime="image/png",use_container_width=True,key=f"dl_png_{tid}")
        with e2:
            if st.button("➕ NOWY TURNIEJ",type="primary",use_container_width=True,key=f"new_{tid}"):
                db.start_new()
                if controller_access():st.session_state.start_view="fifa"
                else:st.session_state.public_view="fifa"
                rr()
        if t["is_test"]:st.info("Turniej testowy — nie liczy się do statystyk wszech czasów ani finansów.")
        return

    if render_special_event(tid,b): return
    b=db.bundle(tid);cur=db.current_match_from(b["matches"],meta.get("extra") or {})
    if not cur:st.info("Czekam na rozstrzygnięcie poprzedniego etapu…");return
    live_schedule=db.live_schedule_from(b.get("matches") or [],meta.get("extra") or {})
    absence_targets=_absence_targets_for_schedule(tid,live_schedule)
    total=2 if extra.get('two_leg') else max_matches(fmt)
    display_by_no={int(x.get("match_no") or 0):int(x.get("display_match_no") or x.get("match_no") or 0) for x in live_schedule}
    cur_display_no=display_by_no.get(int(cur.get("match_no") or 0),int(cur.get("match_no") or 0))
    if not int(t.get("is_test") or 0):
        render_live_milestone_alerts(tid,compact=False)
    st.markdown(f'<div class="match-no">MECZ {cur_display_no}/{total} • {stage_name(cur)}</div>',unsafe_allow_html=True)
    if fmt in DE_FORMATS and cur.get("stage")=="FINAL":
        st.markdown(f"<div class='winner' style='padding:18px;margin:10px 0 16px'><div class='match-no'>🏆 BONUS WINNERS BRACKET</div><div class='player-big' style='font-size:2rem'>{esc(cur['home_name'])} zaczyna finał 1:0</div><div class='team-small'>Jeden finał. Bez resetu. Bonusowy gol nie ma strzelca.</div></div>",unsafe_allow_html=True)
    st.markdown(f'<div class="match-card"><div style="display:flex;justify-content:space-between;gap:16px;align-items:center;text-align:center"><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:5px">{team_visual_html(cur.get("home_team"),64)}<div class="player-big">{esc(cur["home_name"])}</div><div class="team-small">{esc(cur["home_team"])}</div></div><div style="font-size:1.5rem;font-weight:900;color:#94a3b8">VS</div><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:5px">{team_visual_html(cur.get("away_team"),64)}<div class="player-big">{esc(cur["away_name"])}</div><div class="team-small">{esc(cur["away_team"])}</div></div></div></div>',unsafe_allow_html=True)
    render_match_absences(cur,absence_targets)
    render_match_context(cur)
    if fmt!="duel1v1":
        insights=live_analysis(db,b,cur)
        render_scenarios(insights.get("scenarios"))
        with st.expander("Szanse na finał i tytuł"):
            if (insights.get("forecast") or {}).get("pending"):
                st.button("Odśwież prognozę",key=f"odds_{tid}")
            render_forecast(insights.get("forecast"))
    if fmt in ("league3_final","league4_final","league5_final") and cur.get("stage")=="LEAGUE":
        pending_league=[x for x in b.get("matches",[]) if x.get("stage")=="LEAGUE" and x.get("home_score") is None and str(x.get("match_status") or "pending")!="skipped"]
        if len(pending_league)==1:
            check=db.can_skip_match(tid,int(cur["match_no"]))
            if check.get("allowed"):
                finals=" i ".join(check.get("finalists") or [])
                st.info(f"🚫 Ten mecz nie może już zmienić pary finalistów{f': {finals}' if finals else ''}. Możesz go rozegrać albo oznaczyć jako nierozgrywany.")
                if st.button("🚫 NIE ROZGRYWAJ MECZU",use_container_width=True,key=f"skip_{tid}_{cur['match_no']}"):
                    try:db.skip_match(tid,int(cur["match_no"]));rf()
                    except ValueError as e:st.error(str(e))
    defer_check=db.can_defer_match(tid,int(cur["match_no"]))
    if defer_check.get("allowed"):
        nxt_label=f"{defer_check.get('next_home','?')} vs {defer_check.get('next_away','?')}"
        st.caption(f"🕒 Po przesunięciu meczu: **{nxt_label}**.")
        if st.button("🕒 PRZESUŃ MECZ NA PÓŹNIEJ",use_container_width=True,key=f"defer_{tid}_{cur['match_no']}"):
            try:
                db.defer_match(tid,int(cur["match_no"]));rf()
            except ValueError as e:st.error(str(e))
    if not str(cur.get("stage")).startswith("DUEL_LEG"):
        with st.expander("🏳️ Poddaj mecz"):
            st.caption("Walkower 3:0 liczy się tylko w tym turnieju.")
            options=[str(cur.get("home_player_id") or ""),str(cur.get("away_player_id") or "")]
            names={str(cur.get("home_player_id") or ""):str(cur.get("home_name") or "?"),str(cur.get("away_player_id") or ""):str(cur.get("away_name") or "?")}
            with st.form(f"forfeit_{tid}_{cur['match_no']}"):
                loser=st.radio("Kto poddaje mecz?",options=options,format_func=lambda pid:names.get(pid,"?"),horizontal=True)
                confirm=st.checkbox("Potwierdzam poddanie i wynik turniejowy 3:0")
                do_forfeit=st.form_submit_button("🏳️ ZAPISZ PODDANIE",use_container_width=True)
            if do_forfeit:
                if not confirm: st.error("Zaznacz potwierdzenie poddania.")
                else:
                    try: db.forfeit_match(tid,int(cur["match_no"]),loser);rf()
                    except ValueError as e: st.error(str(e))
    score_form(tid,cur,fmt)
    nxt=db.visible_next_match_from(b["matches"],int(cur["match_no"]),meta.get("extra") or {})
    if nxt:
        st.markdown("### ⏭️ Następny mecz")
        st.markdown(f'<div class="mini-card"><div style="display:flex;justify-content:space-between;gap:14px;align-items:center;text-align:center"><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px">{team_visual_html(nxt.get("home_team"),44)}<b>{esc(nxt.get("home_name"))}</b><span class="team-small">{esc(nxt.get("home_team"))}</span></div><div style="color:#64748b;font-weight:900">VS</div><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px">{team_visual_html(nxt.get("away_team"),44)}<b>{esc(nxt.get("away_name"))}</b><span class="team-small">{esc(nxt.get("away_team"))}</span></div></div></div>',unsafe_allow_html=True)
        render_match_absences(nxt,absence_targets,compact=True)
        if not int(t.get("is_test") or 0):render_competition_preview(nxt)
    if st.button("↩️ Cofnij ostatni wynik / poddanie / nierozgrany mecz",use_container_width=True,key=f"undo_{tid}_{cur['match_no']}"):
        st.session_state.pop("pending_ko",None);db.undo_last_result(tid);rf()
    tables=db.standings(tid)
    if tables:
        st.divider()
        render_standings_block(tables)



DE_FORMATS={"double4","double5","double6","double7","double8","double9","double10"}
BRACKET_FORMATS=DE_FORMATS|{"knockout8"}


def _de_bracket_layout(fmt:str) -> dict:
    """Visual rounds for the supported single-final Double Elimination formats."""
    return {
        "double4": {"wb":[[1,2],[4]], "lb":[[3],[5]], "final":[6]},
        "double5": {"wb":[[1,2],[3],[5]], "lb":[[4],[6],[7]], "final":[8]},
        "double6": {"wb":[[1,2],[3,4],[7]], "lb":[[5],[6],[8],[9]], "final":[10]},
        "double7": {"wb":[[1,2,3],[4,5],[9]], "lb":[[6],[7,8],[10],[11]], "final":[12]},
        "knockout8": {"wb":[[1,2,3,4],[5,6]], "lb":[], "final":[7]},
        "double8": {"wb":[[1,2,3,4],[5,6],[11]], "lb":[[7,8],[9,10],[12],[13]], "final":[14]},
        "double9": {"wb":[[1],[2,3,4,5],[6,7],[8]], "lb":[[9,10],[11,12],[13],[14],[15]], "final":[16]},
        "double10": {"wb":[[1,2],[3,4,5,6],[7,8],[9]], "lb":[[10,11,12],[13],[14,15],[16],[17]], "final":[18]},
    }.get(fmt,{"wb":[],"lb":[],"final":[]})


def _de_path_labels(fmt:str) -> dict[int,str]:
    """Human-readable next steps. Dynamic DE5/DE7 draws intentionally stay descriptive until resolved."""
    return {
        "double4": {
            1:"W → M4  •  P → M3", 2:"W → M4  •  P → M3", 3:"W → M5  •  P → odpada",
            4:"W → FINAŁ M6  •  P → M5", 5:"W → FINAŁ M6  •  P → odpada", 6:"🏆 Mistrz",
        },
        "double5": {
            1:"W → M3/M5 (losowanie)  •  P → M4", 2:"W → M3/M5 (losowanie)  •  P → M4",
            3:"W → M5  •  P → M6", 4:"W → M6  •  P → odpada", 5:"W → FINAŁ M8  •  P → M7",
            6:"W → M7  •  P → odpada", 7:"W → FINAŁ M8  •  P → odpada", 8:"🏆 Mistrz",
        },
        "double6": {
            1:"W → M3  •  P → M5", 2:"W → M4  •  P → M5", 3:"W → M7  •  P → M6",
            4:"W → M7  •  P → M8", 5:"W → M6  •  P → odpada", 6:"W → M8  •  P → odpada",
            7:"W → FINAŁ M10  •  P → M9", 8:"W → M9  •  P → odpada", 9:"W → FINAŁ M10  •  P → odpada", 10:"🏆 Mistrz",
        },
        "double7": {
            1:"W → M4/M5 (losowanie)  •  P → M6/M7", 2:"W → M4/M5 (losowanie)  •  P → M6/M7",
            3:"W → M4/M5 (losowanie)  •  P → M6/M7", 4:"W → M9  •  P → M7/M8", 5:"W → M9  •  P → M7/M8",
            6:"W → M8  •  P → odpada", 7:"W → M10  •  P → odpada", 8:"W → M10  •  P → odpada",
            9:"W → FINAŁ M12  •  P → M11", 10:"W → M11  •  P → odpada", 11:"W → FINAŁ M12  •  P → odpada", 12:"🏆 Mistrz",
        },
        "knockout8": {
            1:"W → M5  •  P → odpada",2:"W → M5  •  P → odpada",3:"W → M6  •  P → odpada",4:"W → M6  •  P → odpada",
            5:"W → FINAŁ M7  •  P → klasyfikacja 3. miejsca",6:"W → FINAŁ M7  •  P → klasyfikacja 3. miejsca",7:"🏆 Mistrz",
        },
        "double8": {
            1:"W → M5/M6 (losowanie)  •  P → M7", 2:"W → M5/M6 (losowanie)  •  P → M7",
            3:"W → M5/M6 (losowanie)  •  P → M8", 4:"W → M5/M6 (losowanie)  •  P → M8",
            5:"W → M11  •  P → M10", 6:"W → M11  •  P → M9", 7:"W → M9  •  P → odpada",
            8:"W → M10  •  P → odpada", 9:"W → M12  •  P → odpada", 10:"W → M12  •  P → odpada",
            11:"W → FINAŁ M14  •  P → M13", 12:"W → M13  •  P → odpada", 13:"W → FINAŁ M14  •  P → odpada", 14:"🏆 Mistrz",
        },
        "double9": {
            1:"W → M5  •  P → Losers", 2:"W → M6/M7  •  P → Losers", 3:"W → M6/M7  •  P → Losers",
            4:"W → M6/M7  •  P → Losers", 5:"W → M6/M7  •  P → Losers", 6:"W → M8  •  P → Losers",
            7:"W → M8  •  P → Losers", 8:"W → FINAŁ M16  •  P → Losers",
            9:"W → dalszy LB  •  P → odpada",10:"W → dalszy LB  •  P → odpada",11:"W → dalszy LB  •  P → odpada",
            12:"W → dalszy LB  •  P → odpada",13:"W → dalszy LB  •  P → odpada",14:"W → M15  •  P → odpada",
            15:"W → FINAŁ M16  •  P → odpada",16:"🏆 Mistrz",
        },
        "double10": {
            1:"W → M5  •  P → Losers",2:"W → M6  •  P → Losers",3:"W → M7/M8  •  P → Losers",4:"W → M7/M8  •  P → Losers",
            5:"W → M7/M8  •  P → Losers",6:"W → M7/M8  •  P → Losers",7:"W → M9  •  P → Losers",8:"W → M9  •  P → Losers",
            9:"W → FINAŁ M18  •  P → M17",10:"W → M13/BYE  •  P → odpada",11:"W → M13/BYE  •  P → odpada",12:"W → M13/BYE  •  P → odpada",
            13:"W → M14/M15  •  P → odpada",14:"W → M16  •  P → odpada",15:"W → M16  •  P → odpada",16:"W → M17  •  P → odpada",
            17:"W → FINAŁ M18  •  P → odpada",18:"🏆 Mistrz",
        },
    }.get(fmt,{})


def _de_round_title(lane:str, idx:int, count:int) -> str:
    if lane=="wb":
        return "FINAŁ WINNERS" if idx==count-1 else ("1. RUNDA WINNERS" if idx==0 else f"RUNDA {idx+1} WINNERS")
    if lane=="lb":
        return "FINAŁ LOSERS" if idx==count-1 else ("1. RUNDA LOSERS" if idx==0 else f"RUNDA {idx+1} LOSERS")
    return "WIELKI FINAŁ"


def _de_lucky_match_labels(b:dict,fmt:str) -> dict[int,dict[str,str]]:
    """Lucky-pass badges keyed by the *single match where the player enters after the bye*.

    A player must not carry the badge through every later card in the bracket.  The marker
    belongs only to the first match reached thanks to the lucky pass.
    """
    labels:dict[int,dict[str,str]]={}
    meta=b.get("meta") or {}; draw=meta.get("draw") or {}; slots=draw.get("slots") or {}; extra=meta.get("extra") or {}
    matches=b.get("matches",[]) or []

    def add(match_no:int,pid,txt:str):
        if pid:
            labels.setdefault(int(match_no),{})[str(pid)]=txt

    if fmt=="double5":
        # Slot E skips the opening round and enters directly in M3.
        add(3,slots.get("E"),"🎟️ SZCZĘŚLIWY LOS • wolny los w 1. rundzie Winners")
    elif fmt=="double6":
        # E and F enter the two Winners semifinals directly.
        add(3,slots.get("E"),"🎟️ SZCZĘŚLIWY LOS • wolny los w 1. rundzie Winners")
        add(4,slots.get("F"),"🎟️ SZCZĘŚLIWY LOS • wolny los w 1. rundzie Winners")
    elif fmt=="double7":
        # G skips round one. The post-R1 draw decides whether G lands in M4 or M5,
        # so locate the resolved card instead of marking the player globally.
        g=slots.get("G")
        if g:
            target=next((int(m.get("match_no") or 0) for m in matches
                         if int(m.get("match_no") or 0) in (4,5)
                         and str(g) in (str(m.get("home_player_id") or ""),str(m.get("away_player_id") or ""))),None)
            if target:add(target,g,"🎟️ SZCZĘŚLIWY LOS • wolny los w 1. rundzie Winners")

        # One loser of M1-M3 also skips the first Losers match and enters directly in M7.
        if extra.get("d7_lb_bye_match"):
            try:
                lucky_no=int(extra.get("d7_lb_bye_match"))
                mm={int(m["match_no"]):m for m in matches}
                src=mm.get(lucky_no)
                if src and src.get("winner_player_id"):
                    loser=src.get("away_player_id") if src.get("winner_player_id")==src.get("home_player_id") else src.get("home_player_id")
                    add(7,loser,"🍀 SZCZĘŚLIWY LOS • wolny los w 1. rundzie Losers")
            except Exception:
                pass
    return labels


def _de_bracket_match_card(m:dict,fmt:str,cur_no:int|None,path_label:str,lucky_labels:dict[str,str]|None=None,abandoned:bool=False) -> str:
    no=int(m["match_no"]); skipped=str(m.get("match_status") or "pending")=="skipped"; played=m.get("home_score") is not None
    ready=bool(m.get("home_player_id") and m.get("away_player_id")) and not played and not skipped
    if skipped: state="skipped"; badge="POMINIĘTY"
    elif played: state="played"; badge=result_text(m)
    elif abandoned: state="locked"; badge="NIE ROZEGRANO"
    elif cur_no==no: state="current"; badge="TERAZ"
    elif ready: state="ready"; badge="GOTOWY"
    else: state="locked"; badge="CZEKA"

    lucky_labels=lucky_labels or {}
    winner=str(m.get("winner_player_id") or "")
    def player_html(side:str)->str:
        pid=m.get(f"{side}_player_id")
        if not pid:return ""
        name=esc(m.get(f"{side}_name") or "?")
        team=esc(m.get(f"{side}_team") or "")
        result_cls=" winner" if played and str(pid)==winner else (" loser" if played and winner else "")
        lucky=lucky_labels.get(str(pid))
        lucky_html=f"<span class='lucky-pill'>{esc(lucky)}</span>" if lucky else ""
        return f"<div class='de-player{result_cls}'><span class='de-name'>{name}</span>{f'<small>{team}</small>' if team else ''}{lucky_html}</div>"

    if m.get("home_player_id") and m.get("away_player_id"):
        h=player_html("home"); a=player_html("away")
    else:
        # Prefer the actual saved draw route. Static format copy is only a fallback
        # for legacy rows that do not expose flex_match_sources.
        ph=source_placeholder(fmt,no); parts=[x.strip() for x in ph.split("—",1)]
        h_label=m.get("home_source_display") or (parts[0] if parts else ph)
        a_label=m.get("away_source_display") or (parts[1] if len(parts)>1 else "do ustalenia")
        h=player_html("home") if m.get("home_player_id") else f"<div class='de-player placeholder'><span class='de-name'>{esc(h_label)}</span></div>"
        a=player_html("away") if m.get("away_player_id") else f"<div class='de-player placeholder'><span class='de-name'>{esc(a_label)}</span></div>"

    bonus="<div class='de-bonus'>⭐ Winners Bracket zaczyna Wielki Finał od 1:0</div>" if fmt in DE_FORMATS and m.get("stage")=="FINAL" else ""
    # Split the path into two visually distinct directions instead of one tiny line of text.
    path_parts=[x.strip() for x in str(path_label or "").split("•") if x.strip()]
    path_html="".join(f"<span>{esc(x)}</span>" for x in path_parts)
    return f"""
      <div class="de-match {state}">
        <div class="de-head"><span>M{int(m.get('display_match_no') or no)}</span><b>{esc(stage_name(m))}</b><em>{esc(badge)}</em></div>
        {h}
        <div class="de-vs">VS</div>
        {a}
        {bonus}
        <div class="de-path">{path_html}</div>
      </div>
    """


def render_de_bracket(t:dict,b:dict,fmt:str,cur_no:int|None):
    """One compact left-to-right Double Elimination map. Fixed layout on every device."""
    layout=_de_bracket_layout(fmt)
    # The tree keeps technical match ids for its structure, but every visible M-number
    # follows the same live/public order as the timetable.  This keeps BYE routes and
    # labels such as "Przegrany Mx" consistent when the scheduler reorders matches.
    extra=(b.get("meta") or {}).get("extra") or {}
    live=db.live_schedule_from(b.get("matches") or [],extra)
    display_by_no={int(m.get("match_no") or 0):int(m.get("display_match_no") or m.get("match_no") or 0) for m in live}
    def public_route(text):
        return re.sub(r"\bM(\d+)\b",lambda mm:f"M{display_by_no.get(int(mm.group(1)),int(mm.group(1)))}",str(text or ""))
    by_no={}
    for raw in live:
        m=dict(raw)
        if m.get("home_source_display"): m["home_source_display"]=public_route(m.get("home_source_display"))
        if m.get("away_source_display"): m["away_source_display"]=public_route(m.get("away_source_display"))
        by_no[int(m["match_no"])]=m
    paths={no:public_route(label) for no,label in _de_path_labels(fmt).items()}
    if not layout.get("final"):
        st.info("Brak widoku drzewka dla tego formatu.");return

    wb=layout.get("wb") or []; lb=layout.get("lb") or []; max_rounds=max(len(wb),len(lb),1)
    lucky_by_match=_de_lucky_match_labels(b,fmt)
    abandoned=str(t.get("status") or "")=="abandoned"
    if fmt=="knockout8":
        st.caption("Klasyczne KO: ćwierćfinały → półfinały → finał. Przegrani półfinałów są klasyfikowani na 3. miejscu według bilansu bramek, potem goli strzelonych.")
    else:
        st.caption("Jedno drzewko całego Double Elimination. W = zwycięzca • P = przegrany. Szczęśliwy los jest oznaczony tylko przy meczu, do którego gracz wszedł dzięki wolnemu losowi.")

    def lane_html(lane:str,rounds_list:list[list[int]])->str:
        accent="#178a57" if lane=="wb" else "#c54848"
        title=("DRABINKA KO" if fmt=="knockout8" and lane=="wb" else ("WINNERS BRACKET" if lane=="wb" else "LOSERS BRACKET"))
        icon="🌿" if lane=="wb" else "🩸"
        pieces=[f"<section class='lane {lane}'><div class='lane-title' style='--accent:{accent}'><span>{icon}</span>{title}</div><div class='lane-grid'>"]
        # Keep the rounds adjacent. The previous version spread a 3-round Winners path
        # over a 4-column Losers canvas, which visually created a fake missing round.
        for idx,nos in enumerate(rounds_list):
            round_title=("ĆWIERĆFINAŁY" if fmt=="knockout8" and idx==0 else ("PÓŁFINAŁY" if fmt=="knockout8" and idx==1 else _de_round_title(lane,idx,len(rounds_list))))
            pieces.append(f"<div class='round'><div class='round-title'>{esc(round_title)}</div><div class='round-stack'>")
            for no in nos:
                m=by_no.get(no)
                if m:pieces.append(_de_bracket_match_card(m,fmt,cur_no,paths.get(no,""),lucky_by_match.get(no,{}),abandoned))
            pieces.append("</div></div>")
        pieces.append("</div></section>")
        return "".join(pieces)

    final_html=[]
    for no in layout["final"]:
        m=by_no.get(no)
        if m:final_html.append(_de_bracket_match_card(m,fmt,cur_no,paths.get(no,""),lucky_by_match.get(no,{}),abandoned))

    # 4 DE rounds + Grand Final now fit inside a normal desktop viewport; phones keep
    # the exact same left-to-right map and simply scroll horizontally.
    col_w=174; gap=12; final_w=188
    width=max(690,max_rounds*col_w+(max_rounds-1)*gap+final_w+72)
    height={"knockout8":690,"double4":650,"double5":720,"double6":790,"double7":860,"double8":930,"double9":1040,"double10":1080}.get(fmt,800)
    html_doc=f"""
    <!doctype html><html><head><meta charset='utf-8'><style>
    *{{box-sizing:border-box}} html,body{{margin:0;padding:0;background:transparent;font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;color:#202532}}
    .scroll{{overflow-x:auto;padding:2px 2px 12px;scrollbar-width:thin}}
    .board{{width:{width}px;max-width:none;background:#f8fafc;border:1px solid #e1e6ed;border-radius:18px;padding:14px;box-shadow:0 7px 22px rgba(15,23,42,.05)}}
    .main{{display:grid;grid-template-columns:minmax(0,1fr) {final_w}px;gap:14px;align-items:stretch}}
    .routes{{min-width:0}}
    .lane{{position:relative;padding:10px 8px 14px;border-radius:15px;border:1px solid transparent}}
    .lane.wb{{background:linear-gradient(90deg,#f2faf6,#f8fbfa);border-color:#dcefe5}}
    .lane.lb{{background:linear-gradient(90deg,#fff6f6,#fbf8f8);border-color:#f0dddd;margin-top:14px}}
    .lane-title{{display:flex;align-items:center;gap:7px;color:var(--accent);font-size:11px;font-weight:950;letter-spacing:.08em;margin:0 2px 10px}}
    .lane-title:after{{content:'';height:1px;flex:1;background:color-mix(in srgb,var(--accent) 24%,transparent)}}
    .lane-grid{{display:grid;grid-template-columns:repeat({max_rounds},{col_w}px);gap:{gap}px;align-items:stretch}}
    .round{{position:relative;display:flex;flex-direction:column;justify-content:center;min-width:0}}
    .round + .round:before{{content:'›';position:absolute;left:-17px;top:50%;transform:translateY(-50%);width:18px;height:18px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:#fff;border:1px solid #d7dde6;color:#768091;font-size:16px;font-weight:900;z-index:4;box-shadow:0 2px 5px rgba(15,23,42,.05)}}
    .round-title{{text-align:center;font-size:9px;font-weight:900;letter-spacing:.065em;color:#697383;text-transform:uppercase;margin-bottom:6px;min-height:22px;display:flex;align-items:flex-end;justify-content:center}}
    .round-stack{{display:flex;flex-direction:column;justify-content:center;gap:8px;height:100%}}
    .de-match{{position:relative;background:#fff;border:1px solid #d8dee7;border-radius:11px;padding:8px 9px;box-shadow:0 3px 9px rgba(15,23,42,.05);min-height:100px}}
    .de-match.played{{border-left:4px solid #7d8797}} .de-match.current{{border:2px solid #19a463;box-shadow:0 0 0 3px rgba(25,164,99,.10)}}
    .de-match.ready{{border-left:4px solid #e0a92d}} .de-match.locked{{opacity:.58;background:#f7f9fb}} .de-match.skipped{{opacity:.62}}
    .de-head{{display:grid;grid-template-columns:auto 1fr auto;gap:4px;align-items:center;font-size:8px;margin-bottom:6px;color:#6f7785}}
    .de-head span{{font-weight:1000;color:#343a46}} .de-head b{{text-align:center;font-size:8px;text-transform:uppercase}} .de-head em{{font-style:normal;font-weight:950;font-size:8px;color:#343a46}}
    .de-player{{border-radius:8px;padding:3px 4px;margin:-1px -3px;color:#242a35;line-height:1.1}}
    .de-player.winner{{background:#eef9f3}} .de-player.loser{{opacity:.68}}
    .de-name{{display:block;font-weight:900;font-size:11px;overflow-wrap:anywhere}}
    .de-player small{{display:block;font-size:8px;font-weight:650;color:#7b8390;margin-top:2px;overflow-wrap:anywhere}}
    .de-player.placeholder{{background:#f4f6f8;color:#697383}}
    .de-vs{{font-size:7px;font-weight:900;color:#a0a6b0;margin:2px 3px}}
    .lucky-pill{{display:inline-block;margin-top:4px;padding:3px 5px;border-radius:999px;background:#fff4bf;border:1px solid #edd16b;color:#825f00;font-size:7px;font-weight:950;line-height:1.15}}
    .de-path{{margin-top:6px;padding-top:5px;border-top:1px dashed #e0e4ea;display:flex;gap:4px;flex-wrap:wrap}}
    .de-path span{{padding:2px 4px;border-radius:5px;background:#f2f4f7;font-size:7px;font-weight:850;color:#697383;line-height:1.2}}
    .de-bonus{{font-size:7px;font-weight:900;color:#9a6b00;background:#fff8df;border-radius:6px;padding:4px 5px;margin-top:4px}}
    .drop{{display:flex;align-items:center;gap:7px;margin:7px 7px -7px;color:#945d68;font-size:8px;font-weight:900;letter-spacing:.02em}}
    .drop:before,.drop:after{{content:'';height:1px;background:#ead9dd;flex:1}}
    .lucky-note{{margin:9px 8px 0;padding:6px 8px;border:1px solid #ecd47b;background:#fff9df;border-radius:9px;color:#785a00;font-size:8px;line-height:1.3}}
    .lucky-note.muted{{color:#8b7a40;background:#fffdf2}}
    .final{{display:flex;flex-direction:column;justify-content:center;align-self:stretch;background:linear-gradient(180deg,#fff8df,#fffdf5);border:1px solid #e5c85e;border-radius:15px;padding:10px;position:relative;box-shadow:inset 0 0 0 1px rgba(255,255,255,.7)}}
    .final:before{{content:'›';position:absolute;left:-8px;top:50%;transform:translate(-50%,-50%);width:22px;height:22px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:#fff5c8;border:1px solid #dfbd40;color:#9a7000;font-size:18px;font-weight:900;z-index:5}}
    .final-title{{text-align:center;font-size:11px;font-weight:1000;letter-spacing:.07em;color:#8f6800;margin-bottom:8px}}
    .final .de-match{{border-color:#dfc36a;box-shadow:0 4px 12px rgba(135,98,0,.10)}}
    .legend{{display:flex;gap:10px;flex-wrap:wrap;margin-top:10px;font-size:8px;color:#747c89}}
    .dot{{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:3px}} .green{{background:#19a463}} .amber{{background:#e0a92d}} .grey{{background:#7d8797}}
    @media(max-width:700px){{.board{{padding:10px}}}}
    </style></head><body>
    <div class='scroll'><div class='board'><div class='main'><div class='routes'>
    {lane_html('wb',wb)}
    <div class='drop'>↓ przegrani z Winners trafiają do Losers ↓</div>
    {lane_html('lb',lb)}
    </div><aside class='final'><div class='final-title'>🏆 WIELKI FINAŁ</div>{''.join(final_html)}</aside></div>
    <div class='legend'><span><i class='dot green'></i>TERAZ</span><span><i class='dot amber'></i>GOTOWY</span><span><i class='dot grey'></i>ROZEGRANY</span><span>🎟️ / 🍀 szczęśliwy los</span></div>
    </div></div></body></html>
    """
    components.html(html_doc,height=height,scrolling=True)
    st.caption("Drzewko pokazuje logiczną drogę przez DE. Faktyczną kolejność grania nadal najlepiej śledzić w widoku Lista.")

def _render_historical_events_editor(tid:str,no:int):
    if not controller_access():return
    key=f"historical_events_{tid}_{no}"
    if st.button("✏️ Edytuj Events",key=key+"_open"):
        try:st.session_state[key]=db.event_edit_snapshot(tid,no)
        except ValueError as exc:st.error(str(exc))
    snap=st.session_state.get(key)
    if not snap:return
    m=snap['match'];types={"normal_goal":"Gol","penalty_goal":"Gol z karnego","own_goal":"Samobój","penalty_miss":"Nietrafiony karny","yellow_card":"Żółta kartka","red_card":"Czerwona kartka","injury":"Kontuzja","substitution":"Zmiana"}
    sides={str(m[side+'_player_id']):f"{m.get(side+'_name')} · {m.get(side+'_team')}" for side in ('home','away')}
    reverse_sides={v:k for k,v in sides.items()};reverse_types={v:k for k,v in types.items()}
    st.caption(f"Wynik {m['home_score']}:{m['away_score']} pozostaje bez zmian. Druga żółta = dwie żółte kartki. Rozstrzygnięte zawieszenia i tabela nie zmieniają się.")
    if not snap['events'] and snap['scorers']:st.caption("Starszy mecz: zapisani strzelcy pozostają przy korekcie samych kartek.")
    uploads=st.file_uploader("Ponowny odczyt Events",type=['jpg','jpeg','png','webp'],accept_multiple_files=True,key=key+'_files')
    if st.button("Odczytaj zdjęcia Events",key=key+'_scan',disabled=not uploads):
        try:
            with st.spinner("Odczyt Events…"):
                resp=requests.post(f"{fifa_night_api_url()}/api/v1/tournaments/{tid}/matches/{no}/scan-preview?historical=true",files=[('images',(f.name,f.getvalue(),f.type or 'image/jpeg')) for f in uploads],headers={'X-Admin-Password':admin_password()},timeout=180)
                data=resp.json()
            if not resp.ok:raise ValueError(data.get('detail') or 'Błąd odczytu')
            f=data.get('result',{}).get('fifa_night',{});rows=[e for e in f.get('events',[]) if e.get('event_type') in types]
            if not rows:raise ValueError('Nie odczytano Events. Zachowano poprzednią listę.')
            if f.get('home_score') is not None and f.get('away_score') is not None and (f['home_score'],f['away_score'])!=(m['home_score'],m['away_score']):raise ValueError('Wynik zdjęcia nie zgadza się z zapisanym meczem.')
            st.session_state[key+'_scan_preview']=rows
        except Exception as exc:st.error(str(exc))
    if st.session_state.get(key+'_scan_preview'):
        st.caption(f"Odczytano {len(st.session_state[key+'_scan_preview'])} zdarzeń. Użyj tylko jeśli zdjęcia obejmują cały mecz.")
        if st.button('Użyj odczytanych Events',key=key+'_apply'):
            snap={**snap,'events':st.session_state.pop(key+'_scan_preview'),'editor_id':str(time.time_ns())};st.session_state[key]=snap
    data=[]
    for i,e in enumerate(snap['events']):
        data.append({'Id':str(i),'Minuta':str(e.get('minute_label') or e.get('minute') or ''),'Rodzaj':types.get(e.get('event_type'),'Żółta kartka'),'Drużyna':sides.get(str(e.get('actor_player_id')),''),'Piłkarz':str(e.get('footballer_name') or ''),'Schodzący':str(e.get('related_footballer_name') or '')})
    edited=st.data_editor(pd.DataFrame(data,columns=['Id','Minuta','Rodzaj','Drużyna','Piłkarz','Schodzący']),column_config={'Id':None,'Rodzaj':st.column_config.SelectboxColumn('Rodzaj',options=list(types.values()),required=True),'Drużyna':st.column_config.SelectboxColumn('Drużyna',options=list(sides.values()),required=True)},num_rows='dynamic',hide_index=True,use_container_width=True,key=key+'_table_'+snap['revision']+'_'+snap.get('editor_id',''))
    a,b=st.columns(2)
    if a.button('ZAPISZ ZMIANY',type='primary',key=key+'_save'):
        try:
            if not controller_access():raise ValueError('Wymagane sterowanie.')
            out=[]
            for row in edited.fillna('').to_dict('records'):
                if row['Rodzaj'] not in reverse_types or row['Drużyna'] not in reverse_sides:raise ValueError('Wybierz rodzaj i drużynę każdego zdarzenia.')
                idx=str(row.get('Id') or '');original=snap['events'][int(idx)] if idx.isdigit() and int(idx)<len(snap['events']) else {}
                new_name=str(row['Piłkarz']).strip();new_related=str(row['Schodzący']).strip()
                resolution=original.get('footballer_resolution') or {'raw':original.get('footballer_name'),'team':original.get('actor_team_name')}
                related_resolution=original.get('related_footballer_resolution') or {'raw':original.get('related_footballer_name'),'team':original.get('actor_team_name')}
                out.append({**original,'event_type':reverse_types[row['Rodzaj']],'actor_player_id':reverse_sides[row['Drużyna']],'minute_label':str(row['Minuta']).strip(),'minute':None,'stoppage':None,'footballer_name':new_name,'related_footballer_name':new_related,'footballer_resolution':resolution,'related_footballer_resolution':related_resolution,'footballer_confirmed':True})
            db.edit_completed_events(tid,no,snap['revision'],out)
            st.session_state.pop(key,None);st.session_state.pop(key+'_scan_preview',None)
            tournament_summary_png_cached.clear();rr()
        except ValueError as exc:st.error(str(exc))
    if b.button('Anuluj',key=key+'_cancel'):
        st.session_state.pop(key,None);st.session_state.pop(key+'_scan_preview',None);rr()


def _render_match_scorer_details(tid:str,m:dict,no:int,allow_event_edit:bool=False):
    """Expandable match details used in both the live schedule and tournament archive.

    New matches saved from EA FC screenshots have a detailed event timeline. Older
    matches keep the legacy scorer-only view, so history remains backward compatible.
    """
    scorers=db.match_scorers(tid,no)
    events=db.match_events(tid,no)
    home=[x for x in scorers if x.get("side")=="home"]
    away=[x for x in scorers if x.get("side")=="away"]
    label=f"⚽ Szczegóły meczu {no} • {m.get('home_name') or '?'} – {m.get('away_name') or '?'}"
    with st.expander(label,expanded=bool(st.session_state.get(f"historical_events_{tid}_{no}")) and allow_event_edit):
        if events:
            st.markdown("#### 🕒 Przebieg meczu")
            pid_name={
                str(m.get("home_player_id") or ""):str(m.get("home_name") or "—"),
                str(m.get("away_player_id") or ""):str(m.get("away_name") or "—"),
            }
            pid_team={
                str(m.get("home_player_id") or ""):str(m.get("home_team") or "—"),
                str(m.get("away_player_id") or ""):str(m.get("away_team") or "—"),
            }
            def who(pid,team_hint=""):
                pid=str(pid or "")
                name=pid_name.get(pid) or "—"
                team=(team_hint or pid_team.get(pid) or "—").strip()
                return f"{name} ({team})" if team and team!="—" else name
            for e in events:
                minute=str(e.get("minute_label") or "").strip()
                if not minute:
                    base=e.get("minute")
                    stop=e.get("stoppage")
                    minute=(f"{int(base)}+{int(stop)}'" if base is not None and stop else (f"{int(base)}'" if base is not None else "—"))
                elif not minute.endswith("'"):
                    minute=f"{minute}'"
                et=str(e.get("event_type") or "")
                footballer=str(e.get("footballer_name") or "—")
                related=str(e.get("related_footballer_name") or "").strip()
                actor=who(e.get("actor_player_id"),str(e.get("actor_team_name") or ""))
                credited=who(e.get("credited_player_id"),str(e.get("credited_team_name") or ""))
                if et=="normal_goal":
                    line=f"{minute} ⚽ {footballer} → {credited}"
                elif et=="penalty_goal":
                    line=f"{minute} 🎯 {footballer} — gol z karnego → {credited}"
                elif et=="own_goal":
                    if e.get("synthetic_de"):
                        line=f"{minute} 🟣 Samobój techniczny DE: {footballer} ({actor}) → startowy gol dla {credited}"
                    else:
                        line=f"{minute} ↩️ Samobój: {footballer} ({actor}) → gol dla {credited}"
                elif et=="penalty_miss":
                    line=f"{minute} ❌ Niewykorzystany karny: {footballer} → {actor}"
                elif et=="yellow_card":
                    line=f"{minute} 🟨 {footballer} → {actor}"
                elif et=="red_card":
                    line=f"{minute} 🟥 {footballer} → {actor}"
                elif et=="injury":
                    line=f"{minute} 🚑 Kontuzja: {footballer} → {actor}"
                elif et=="substitution":
                    pair=f"⬆️ {footballer} / ⬇️ {related}" if related else f"⬆️ {footballer}"
                    line=f"{minute} 🔁 Zmiana: {pair} → {actor}"
                else:
                    line=f"{minute} • {footballer} → {actor}"
                st.write(line)
            st.caption("Dokładne minuty i typy zdarzeń są dostępne dla meczów zapisanych nowym odczytem ze zdjęć. Starsze mecze pozostają w uproszczonym formacie.")
            st.divider()

        st.markdown("#### ⚽ Strzelcy")
        c1,c2=st.columns(2)
        with c1:
            st.markdown(f"**{esc(m.get('home_name') or '—')}** · {esc(m.get('home_team') or '—')}")
            if home:
                for x in home:st.write(f"⚽ {x.get('scorer_name')}"+(f" ×{int(x.get('goals') or 0)}" if int(x.get('goals') or 0)>1 else ""))
            else:st.caption("Brak zapisanych strzelców.")
        with c2:
            st.markdown(f"**{esc(m.get('away_name') or '—')}** · {esc(m.get('away_team') or '—')}")
            if away:
                for x in away:st.write(f"⚽ {x.get('scorer_name')}"+(f" ×{int(x.get('goals') or 0)}" if int(x.get('goals') or 0)>1 else ""))
            else:st.caption("Brak zapisanych strzelców.")
        if m.get("home_pen") is not None or m.get("away_pen") is not None:
            st.caption(f"Karne: {int(m.get('home_pen') or 0)}:{int(m.get('away_pen') or 0)}")

        if allow_event_edit and controller_access():_render_historical_events_editor(tid,no)

def render_schedule(t,widget_prefix="",allow_event_edit=False):
    b=db.bundle(t["id"]);fmt=b["meta"]["format_key"];extra=b["meta"].get("extra") or {};st.subheader("📅 Terminarz")
    abandoned=str(t.get("status") or "")=="abandoned"
    cur=None if abandoned else db.current_match_from(b["matches"],extra)
    cur_no=int(cur["match_no"]) if cur else None
    if fmt in BRACKET_FORMATS:
        view=st.segmented_control("Widok terminarza",["📋 Lista","🌳 Drzewko"],default="📋 Lista",key=f"{widget_prefix}de_schedule_view_{t['id']}",label_visibility="collapsed") or "📋 Lista"
        if view=="🌳 Drzewko":
            render_de_bracket(t,b,fmt,cur_no);return
    matches=db.live_schedule_from(b["matches"],extra)
    display_by_no={int(x.get("match_no") or 0):int(x.get("display_match_no") or x.get("match_no") or 0) for x in matches}
    def display_route(text):
        return re.sub(r"\bM(\d+)\b",lambda mm:f"M{display_by_no.get(int(mm.group(1)),int(mm.group(1)))}",str(text or ""))
    nxt=None if abandoned or cur_no is None else db.visible_next_match_from(b["matches"],cur_no,extra)
    next_no=int(nxt.get("match_no") or 0) if nxt else None
    if cur_no is not None:
        st.caption("Kolejność meczów aktualizowana na bieżąco.")
    milestone_by_match={}
    if not int(t.get("is_test") or 0):
        for x in db.milestones_in_tournament(t["id"]):
            if x.get("match_no") is not None:
                milestone_by_match.setdefault(int(x["match_no"]),[]).append(x)
    rated=[m for m in matches if m.get('home_score') is not None and m.get('match_status')!='forfeit'] if not int(t.get('is_test') or 0) else []
    elo_results={int(m['match_no']):v for m,v in zip(rated,db.competition_preview([dict(m,tournament_id=t['id']) for m in rated])) if v} if rated else {}
    for m in matches:
        no=int(m["match_no"]);display_no=int(m.get("display_match_no") or no);status=str(m.get("match_status") or "pending");skipped=status=="skipped";forfeited=status=="forfeit"
        played=m.get("home_score") is not None
        ready=bool(m.get("home_player_id") and m.get("away_player_id")) and not played and not skipped
        if m.get("home_player_id"):
            names=f"{esc(m['home_name'])} — {esc(m['away_name'])}"
            if skipped:result="NIE ROZEGRANO";icon="🚫";live_tag=" • NIE ROZEGRANO"
            elif forfeited:result=f"PODDANIE • {result_text(m)}";icon="🏳️";live_tag=" • PODDANIE"
            elif played:result=result_text(m);icon="✅";live_tag=""
            elif abandoned:result="NIE ROZEGRANO";icon="⚪";live_tag=""
            elif no==cur_no:result="—";icon="▶️";live_tag=" • TERAZ"
            elif no==next_no:result="—";icon="⏭️";live_tag=" • NASTĘPNY"
            else:result="—";icon="⏳";live_tag=" • GOTOWY" if ready else ""
        else:
            left=display_route(m.get("home_source_display") or source_placeholder(fmt,no).split("—",1)[0].strip())
            fallback=display_route(source_placeholder(fmt,no)); right=(fallback.split("—",1)[1].strip() if "—" in fallback else "do ustalenia")
            right=display_route(m.get("away_source_display") or right)
            names=f"{esc(left)} — {esc(right)}";result=("NIE ROZEGRANO" if abandoned else "—");icon=("⚪" if abandoned else "🔒");live_tag=("" if abandoned else " • CZEKA NA ROZSTRZYGNIĘCIE")
        bonus=" • START 1:0 DLA WINNERS" if fmt in DE_FORMATS and m["stage"]=="FINAL" else ""
        tags=milestone_by_match.get(no,[])
        milestone_tag=(" • "+" • ".join(f"{x.get('icon','💎')} {x.get('title')}" for x in tags)) if tags else ""
        st.markdown(f'<div class="mini-card"><span class="match-no">{icon} MECZ {display_no} • {stage_name(m)}{esc(live_tag)}{bonus}{esc(milestone_tag)}</span><br><b>{names}</b><span style="float:right" class="scoreline">{esc(result)}</span></div>',unsafe_allow_html=True)
        if skipped:st.caption("Ten mecz świadomie nie został rozegrany i nie wchodzi do statystyk.")
        elif forfeited:st.caption("Poddanie: 3:0 liczy się tylko do sytuacji w tym turnieju. Poza turniejem ten mecz nie istnieje statystycznie.")
        elif played:
            er=elo_results.get(no)
            if er:st.caption(f"ELO: {m['home_name']} {er['home_delta']:+.1f} · {m['away_name']} {er['away_delta']:+.1f}")
            _render_match_scorer_details(t["id"],m,no,allow_event_edit)



def render_duel_aggregate(matches):
    legs=[m for m in matches if m.get("stage") in ("DUEL_LEG1","DUEL_LEG2")]
    if len(legs)!=2 or any(m.get("home_score") is None for m in legs):return
    first,second=legs
    hs=sum(int(m["home_score"]) for m in legs);ass=sum(int(m["away_score"]) for m in legs)
    pens=f" (karne {second['home_penalties']}:{second['away_penalties']})" if second.get("home_penalties") is not None else ""
    st.success(f"**Wynik łączny: {first['home_name']} {hs}:{ass} {first['away_name']}{pens}**")
    for m in legs:st.caption(f"{stage_name(m)} • {m['home_team']} {m['home_score']}:{m['away_score']} {m['away_team']}")


def render_competition_preview(m):
    p=db.competition_preview([m])[0]
    if not p:return
    a,b=st.columns(2)
    a.metric(str(m.get('home_name')),f"{p['home_elo']} ELO",f"+{p['home_gain']} za wygraną")
    b.metric(str(m.get('away_name')),f"{p['away_elo']} ELO",f"+{p['away_gain']} za wygraną")
    st.caption(f"Oczekiwany wynik ELO: {p['home_expected']}% — {p['away_expected']}%")
    if p['belt_holder']:st.markdown("**👑 Dwumecz o pas mistrzowski**" if str(m.get("stage")).startswith("DUEL_LEG") else "**👑 Mecz o pas mistrzowski**")


def render_belt_view(b,personal=False):
    st.markdown("#### 👑 Pas mistrzowski")
    if personal:
        if b.get('current'):st.markdown("**Aktualny mistrz**")
        a,c,d,e=st.columns(4);a.metric('Zdobycia',b.get('captures',0));c.metric('Obrony',b.get('defenses',0));d.metric('Rekord serii',b.get('best_streak',0));e.metric('Walki o pas',b.get('matches',0))
    else:
        st.markdown(f"### {b.get('holder_name') or 'Brak mistrza'}");st.metric('Aktualna seria obron',b.get('streak',0))
        rows=list((b.get('players') or {}).values())
        if rows:st.dataframe(pd.DataFrame([{'Gracz':r['name'],'Zdobycia':r['captures'],'Obrony':r['defenses'],'Rekord serii':r['best_streak']} for r in sorted(rows,key=lambda r:-r['defenses'])]),hide_index=True,use_container_width=True)
    with st.expander('Historia walk o pas',expanded=not personal):
        history=b.get('history') or []
        if not history:st.caption('Brak walk o pas.')
        limit=st.selectbox('Liczba walk',[10,25,50,'Wszystkie'],key=f"belt_history_limit_{'profile' if personal else 'global'}")
        for m in history if limit=='Wszystkie' else history[:limit]:
            pens=f" (k. {m['home_penalties']}:{m['away_penalties']})" if m.get('home_penalties') is not None else ''
            st.write(f"{str(m['date'])[:10]} • {m.get('event_context') or 'Mecz'} • {m['home_name']} {m['home_score']}:{m['away_score']}{pens} {m['away_name']} • { {'defense':'Obrona','transfer':'Zmiana mistrza','draw':'Remis'}[m['result']] }")
            if m['result']=='transfer':st.caption(f"{m.get('holder_before_name') or '—'} → {m.get('holder_after_name') or '—'}")
            if not m.get('duel') and m.get('home_team') and m.get('away_team'):st.caption(f"{m['home_team']} — {m['away_team']}")


def render_compare_players(profile,opts,selected):
    with st.expander('PORÓWNAJ Z GRACZEM'):
        other=st.selectbox('Rywal',[x for x in opts if x!=selected],index=None,key=f"r41_compare_{profile['player_id']}")
        if not other:return
        from rivalry import comparison_rows
        opponent=db.player_profile(opts[other])
        if not opponent:return
        rows=comparison_rows(db,profile,opponent)
        groups=list(dict.fromkeys(r['group'] for r in rows))
        group=st.segmented_control('Kategoria',groups,default=groups[0],key=f"r41_compare_group_{profile['player_id']}") or groups[0]
        from html import escape
        def value_html(v,side,row):
            color=('#34d399' if side=='a' else '#fbbf24') if group=='DNA' else ('#34d399' if row.get('better')==side else '#f7fbff')
            return f'<span style="color:{color};font-weight:800">{escape(str(v if v is not None else "—"))}</span>'
        parts=[f'<tr><th style="text-align:left">{escape(selected)}</th><th></th><th style="text-align:right">{escape(other)}</th></tr>']
        for row in rows:
            if row['group']!=group:continue
            parts.append(f'<tr><td style="text-align:left">{value_html(row["a"],"a",row)}</td><td style="text-align:center;color:#8fa5bd">{escape(row["label"])}</td><td style="text-align:right">{value_html(row["b"],"b",row)}</td></tr>')
        st.markdown('<table style="width:100%;table-layout:fixed">'+''.join(parts)+'</table>',unsafe_allow_html=True)
        if group!='DNA':return
        import matplotlib.pyplot as plt
        import math
        axes=(profile.get('player_dna') or {}).get('axes') or []
        if len(axes)==6:
            fig,ax=plt.subplots(figsize=(5,4),subplot_kw={'projection':'polar'},facecolor='#0b1726',layout='constrained');ax.set_facecolor('#0b1726');ax.set_theta_offset(math.pi/2);ax.set_theta_direction(-1)
            ang=[i*math.pi/3 for i in range(6)];ax.set_xticks(ang,[x['label'] for x in axes]);ax.tick_params(colors='#a8bfd4');ax.set_ylim(0,100);ax.set_yticklabels([]);ax.grid(color='#30455e')
            for pr,color in ((profile,'#34d399'),(opponent,'#fbbf24')):
                vals={x['key']:x.get('value') for x in (pr.get('player_dna') or {}).get('axes',[])};v=[vals.get(x['key']) for x in axes];v=[float('nan') if x is None else x for x in v];ax.plot(ang+[ang[0]],v+[v[0]],marker='o',color=color,label=pr['name']);
                if all(math.isfinite(x) for x in v):ax.fill(ang+[ang[0]],v+[v[0]],color=color,alpha=.12)
            ax.legend(loc='lower center',bbox_to_anchor=(.5,-.15));st.pyplot(fig,use_container_width=True);plt.close(fig)


def render_player_ratings(profile:dict):
    elo=profile.get("elo") or {}
    if elo:
        st.markdown("#### ⚡ ELO")
        a,b,c=st.columns(3)
        a.metric("Aktualne ELO",round(elo["elo"]),f"{elo['last_delta']:+.1f} po ostatnim meczu")
        b.metric("Pozycja",f"#{elo['rank']}")
        c.metric("Najwyższe ELO",round(elo["peak"]))
    dna=profile.get("player_dna") or {};axes=dna.get("axes") or []
    if not axes:return
    st.markdown("#### 🧬 Player DNA")
    st.markdown(f"**{dna.get('style') or 'Profil w budowie'}**")
    import matplotlib.pyplot as plt
    import math
    fig,ax=plt.subplots(figsize=(5,4),subplot_kw={"projection":"polar"},facecolor="#0b1726",layout="constrained")
    ax.set_facecolor("#0b1726");ax.set_theta_offset(math.pi/2);ax.set_theta_direction(-1)
    angles=[2*math.pi*i/len(axes) for i in range(len(axes))]
    vals=[a.get("value") for a in axes];plot=[float('nan') if v is None else v for v in vals]
    ax.set_xticks(angles,[f"{a['label']}\n{a['value'] if a['value'] is not None else '—'}" for a in axes]);ax.tick_params(colors="#a8bfd4",labelsize=9)
    ax.set_ylim(0,100);ax.set_yticks([25,50,75,100]);ax.set_yticklabels([]);ax.grid(color="#30455e",alpha=.8);ax.spines['polar'].set_color('#30455e')
    ax.plot(angles+[angles[0]],plot+[plot[0]],color="#34d399",marker="o",lw=2)
    if all(v is not None for v in vals):ax.fill(angles+[angles[0]],plot+[plot[0]],color="#34d399",alpha=.22)
    st.pyplot(fig,use_container_width=True);plt.close(fig)


def render_player_development(profile:dict,pid:str):
    """Compact plot, all-time archived FIFA Night participation, no artificial zeros."""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator, PercentFormatter
    history=profile.get("tournament_history") or []
    if not history:return
    st.markdown("#### 📈 Rozwój gracza")
    labels={"Wygrane %":("win_pct",1,"%"),"Gole / mecz":("goals_per_match",2,""),"xG / mecz":("xg_per_match",2,""),"Miejsce":("place",0,"."),"ELO":("elo",0,"")}
    c1,c2=st.columns([2,1])
    metric=c1.segmented_control("Statystyka",list(labels),default="Wygrane %",key=f"r35_metric_{pid}") or "Wygrane %"
    scope=c2.segmented_control("Zakres",["5","10","Wszystkie"],default="5",key=f"r35_scope_{pid}") or "5"
    rows=list(reversed(history if scope=="Wszystkie" else history[:int(scope)]))
    field,digits,suffix=labels[metric]
    ids=[r["tournament_id"] for r in rows];by_id={r["tournament_id"]:r for r in rows}
    chosen=st.selectbox("Wyróżnij turniej",ids,index=len(ids)-1,format_func=lambda tid:f"FIFA Night #{by_id[tid]['official_no']} • {by_id[tid]['team']}",key=f"r35_chart_point_{pid}_{scope}")
    values=[r.get(field) for r in rows];valid=[v for v in values if v is not None]
    def f(v):return "—" if v is None else f"{v:.{digits}f}".replace(".",",")+suffix
    i=ids.index(chosen) if chosen in ids else len(ids)-1
    c1,c2=st.columns(2);c1.metric(f"FIFA Night #{rows[i]['official_no']}",f(values[i]));c2.metric("Najlepszy w zakresie",f((min(valid) if field=="place" else max(valid)) if valid else None))
    if not valid:st.info("Brak zapisanych danych dla tej statystyki w wybranym zakresie.")
    else:
        fig,ax=plt.subplots(figsize=(8,2.7),layout="constrained",facecolor="#0b1726")
        ax.set_facecolor("#0b1726")
        x=list(range(len(rows)));y=[float("nan") if v is None else v for v in values]
        if field=="place":ax.set_ylim(max(2,max(r.get("player_count") or 1 for r in rows),max(valid))+.25,.75);ax.yaxis.set_major_locator(MaxNLocator(integer=True,nbins=5))
        else:
            if field=="elo":
                low=min(valid+[1000]);high=max(valid+[1000]);pad=max(20,(high-low)*.15);ax.set_ylim(low-pad,high+pad)
            else:ax.set_ylim(0,100 if field=="win_pct" else max(1,max(valid)*1.15))
            if field=="win_pct":ax.yaxis.set_major_formatter(PercentFormatter(100,decimals=0))
        ax.axvspan(i-.18,i+.18,color="#34d399",alpha=.12)
        if field!="place":ax.fill_between(x,y,ax.get_ylim()[0],color="#34d399",alpha=.12)
        ax.plot(x,y,color="#34d399",lw=2.4,marker="o",markersize=4,markerfacecolor="#0b1726",markeredgewidth=1.5)
        if values[i] is not None:ax.scatter([i],[values[i]],s=65,color="#34d399",zorder=5,edgecolors="#c6fce4",linewidths=1)
        step=max(1,(len(x)+11)//12);ticks=sorted(set(x[::step]+[i,len(x)-1]));ax.set_xticks(ticks,[f"#{rows[j]['official_no']}" for j in ticks]);ax.set_xlim(-.35,max(.35,len(x)-.65))
        ax.grid(axis="y",color="#273a4e",alpha=.8,linestyle="--",linewidth=.65);ax.set_axisbelow(True)
        for sp in ax.spines.values():sp.set_visible(False)
        ax.tick_params(colors="#9bb0c7",length=0,labelsize=9,pad=6)
        st.pyplot(fig,use_container_width=True);plt.close(fig)
    notes={"place":"1. miejsce na górze. Niedokończone turnieje nie mają miejsca.","xg_per_match":"Tylko wiarygodne Summary; brak danych = przerwa na wykresie.","win_pct":"Wygrane obejmują rozstrzygnięcia po karnych.","goals_per_match":"Gole z gry, bez technicznego +1 w finale DE.","elo":"ELO po ostatnim meczu gracza w danym FIFA Night; obejmuje także wcześniejsze oficjalne 1v1."}
    st.caption(notes[field])
    st.markdown("#### 🏆 Historia turniejowa")
    with st.popover(f"Zobacz turnieje ({len(history)})",use_container_width=True):
        pick=st.selectbox("Wybierz turniej",[r["tournament_id"] for r in history],format_func=lambda tid:next(f"FIFA Night #{r['official_no']} • {r['team']} • "+("Niedokończony" if r["status"]=="abandoned" else f"{r['place']}. miejsce" if r.get("place") is not None else "Brak miejsca") for r in history if r["tournament_id"]==tid),key=f"r35_career_pick_{pid}")
        st.dataframe(pd.DataFrame([{"FIFA Night":f"#{r['official_no']}","Data":fmt_history_datetime(r.get("date")).split(" ")[0],"Drużyna":r["team"],"Miejsce":"Niedokończony" if r["status"]=="abandoned" else (str(r["place"]) if r.get("place") is not None else "—"),"W/R/P":f"{r['w']}/{r['d']}/{r['l']}","Bramki":f"{r['gf']}:{r['ga']}"} for r in history]),hide_index=True,use_container_width=True)
        if st.button("Otwórz szczegóły turnieju",key=f"r35_career_open_{pid}",use_container_width=True):st.session_state[f"r35_career_detail_{pid}"]=pick
    detail=st.session_state.get(f"r35_career_detail_{pid}")
    if detail in {r["tournament_id"] for r in history}:
        if st.button("Zamknij szczegóły",key=f"r35_career_close_{pid}"):
            st.session_state.pop(f"r35_career_detail_{pid}",None);st.rerun()
        render_tournament_archive(readonly=True,selected_tid=detail,widget_prefix=f"profile_{pid}_")


def render_stats(t=None,readonly:bool=False):
    st.subheader("📊 Statystyki wszech czasów")
    st.caption("Oficjalne mecze, turnieje i 1 vs 1. Rozegrane mecze z niedokończonego oficjalnego turnieju nadal liczą się do statystyk meczowych i Awards, ale taki turniej nie daje mistrza, podium ani tytułu.")
    stats=db.all_time_stats()
    if not stats:
        st.info("Brak rozegranych oficjalnych meczów. Historia testów nadal jest dostępna poniżej.")
        render_tournament_archive(readonly=readonly)
        return
    # Streamlit tabs render every body on each rerun, including hidden profiles,
    # charts and database queries. Render only the selected section instead.
    sections=["🏆 Ranking","🏛️ Rekordy","👤 Gracze","🎖️ Odznaki","⚽ Drużyny i strzelcy","💸 Rozliczenia","🗂️ Historia"]
    section=st.segmented_control("Sekcja statystyk",sections,default=sections[0],key=f"stats_section_r42_{int(readonly)}",label_visibility="collapsed") or sections[0]
    if section in (sections[2],sections[3]):
        ach=db.achievement_center();players_ach=ach.get("players") or []
        collection=db.badge_collection_stats(ach);rarity=collection["rarity"]
    if section==sections[2]:
        ms=db.global_milestones();timeline=ms.get("timeline") or []
    if section==sections[0]:
        ranking_mode=st.segmented_control("Ranking",["Klasyczny","⚡ ELO"],default="Klasyczny",key="r37_ranking_mode")
        if ranking_mode=="⚡ ELO":
            elo=db.elo_ranking()
            st.caption("Od pierwszego oficjalnego meczu • start 1000 • K=32, karne K=16 • bez walkowerów i resetu sezonowego.")
            if elo:
                st.dataframe(pd.DataFrame([{"#":r["rank"],"Gracz":r["name"],"ELO":round(r["elo"]),"Ostatni mecz":f"{r['last_delta']:+.1f}","Rekord ELO":round(r["peak"]),"Mecze":r["matches"]} for r in elo]),hide_index=True,use_container_width=True)
            else:st.info("Brak rozegranych oficjalnych meczów.")
        else:
            leader=stats[0];c1,c2,c3,c4=st.columns(4);c1.metric("🐐 Lider",leader["name"]);c2.metric("🏆 Tytuły",leader["titles"]);tg=max(stats,key=lambda x:x["gf"]);c3.metric("⚽ Król bramek",tg["name"],f"{tg['gf']} goli");tw=max(stats,key=lambda x:x["w"]);c4.metric("🔥 Najwięcej wygranych",tw["name"],f"{tw['w']} W")
            df=pd.DataFrame([{"#":i+1,"Gracz":s["name"],"Turnieje":s["tournaments"],"1v1":s.get("duels",0),"🏆":s["titles"],"Finały":s["finals"],"M":s["matches"],"W":s["w"],"R":s["d"],"P":s["l"],"Bramki":f'{s["gf"]}:{s["ga"]}',"+/-":s["gd"],"W%":s["win_pct"],"Karne W":s["pen_wins"]} for i,s in enumerate(stats)]);st.dataframe(df,hide_index=True,use_container_width=True)
            st.markdown("#### 🔥 Aktualna forma — ostatnie 5 oficjalnych meczów")
            forms=db.recent_forms()
            if forms:
                best=forms[0];st.success(f"Najlepsza aktualna forma: **{best['name']} — {' '.join(best['form'])}**")
                st.dataframe(pd.DataFrame([{"Gracz":x["name"],"Forma":" ".join(x["form"]),"W":x["w"],"R":x["d"],"P":x["l"]} for x in forms]),hide_index=True,use_container_width=True)
    if section==sections[3]:
        st.markdown("### 🎖️ Ranking odznak")
        st.caption(f"Wszystkie oficjalne rozgrywki • {collection['player_count']} graczy • {collection['badge_total']} odznak")
        if collection["ranking"]:
            for b in collection["ranking"]:
                st.write(f"**{b['rank']}. {esc(b['name'])} — {b['count']}/{b['total']}**")
                st.progress(b["count"]/b["total"] if b["total"] else 0.0)
        else:st.info("Brak oficjalnej historii.")
        st.caption("Remisy w liczbie odznak oznaczają wspólne miejsce.")
    if section==sections[1]:
        r=db.all_time_records()
        if not r:st.info("Za mało danych do rekordów.")
        else:
            st.markdown("### 🏛️ Hall of Fame")
            c1,c2,c3=st.columns(3)
            c1.metric("👑 Najwięcej tytułów",r["most_titles"]["name"],r["most_titles"]["titles"])
            c2.metric("🔥 Seria zwycięstw",r["win_streak"]["name"],r["win_streak"]["value"])
            c3.metric("⚽ Gole w jednym turnieju",r["goals_one_tournament"]["name"],r["goals_one_tournament"]["value"])
            c1,c2,c3=st.columns(3)
            c1.metric("🏁 Najwięcej finałów",r["most_finals"]["name"],r["most_finals"]["finals"])
            c2.metric("🥈 Najwięcej przegranych finałów",r["most_lost_finals"]["name"],r["most_lost_finals"]["finals"]-r["most_lost_finals"]["titles"])
            c3.metric("🧱 Bez porażki",r["unbeaten_streak"]["name"],r["unbeaten_streak"]["value"])
            st.markdown("### 📚 Rekordy")
            rows=[]
            def add(name,value):rows.append({"Rekord":name,"Wynik":value})
            add("Najwięcej wygranych",f"{r['most_wins']['name']} — {r['most_wins']['w']}")
            add("Najwięcej strzelonych goli",f"{r['most_goals']['name']} — {r['most_goals']['gf']}")
            add("Najdłuższa seria bez wygranej",f"{r['winless_streak']['name']} — {r['winless_streak']['value']}")
            if r.get("best_win_pct"):
                p=r['best_win_pct'];m=p['w']+p['d']+p['l'];add("Najlepszy % zwycięstw (min. 10 M)",f"{p['name']} — {round(p['w']/m*100,1)}%")
            if r.get("best_goal_avg"):
                p=r['best_goal_avg'];m=p['w']+p['d']+p['l'];add("Najlepsza średnia goli",f"{p['name']} — {round(p['gf']/m,2)}/mecz")
            if r.get("best_defense"):
                p=r['best_defense'];m=p['w']+p['d']+p['l'];add("Najmniej straconych na mecz",f"{p['name']} — {round(p['ga']/m,2)}")
            add("Największe zwycięstwo",f"{r['biggest_win']['home']} {r['biggest_win']['score']} {r['biggest_win']['away']}")
            add("Najbardziej bramkowy mecz",f"{r['highest_scoring']['home']} {r['highest_scoring']['score']} {r['highest_scoring']['away']}")
            add("Tytuły z rzędu",f"{r['consecutive_titles']['name']} — {r['consecutive_titles']['value']}")
            if r.get("most_frequent_h2h"):p=r['most_frequent_h2h'];add("Najczęstsze H2H",f"{p['name_a']} vs {p['name_b']} — {p['n']} meczów")
            if r.get("balanced_rivalry"):p=r['balanced_rivalry'];add("Najbardziej wyrównana rywalizacja",f"{p['name_a']} {p['aw']}–{p['bw']} {p['name_b']} ({p['n']} M)")
            if r.get("h2h_dominance"):p=r['h2h_dominance'];add("Największa dominacja H2H",f"{p['name_a']} {p['aw']}–{p['bw']} {p['name_b']} ({p['n']} M)")
            st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)

            dr=r.get("detailed_records") or {}
            detailed_rows=[]
            fg=dr.get("fastest_goal")
            if fg:
                detailed_rows.append({"Rekord":"⚡ Najszybszy gol","Wynik":f"{fg.get('minute_label')}′ — {fg.get('footballer')} ({fg.get('player_name')}) • {fg.get('match')}"})
            ht=dr.get("fastest_hat_trick")
            if ht:
                detailed_rows.append({"Rekord":"🎩 Najszybszy hat-trick","Wynik":f"{ht.get('footballer')} ({ht.get('player_name')}) — {ht.get('duration')} min ({ht.get('from_label')}′ → {ht.get('to_label')}′) • {ht.get('match')}"})
            mp=dr.get("max_possession")
            if mp:
                detailed_rows.append({"Rekord":"🧲 Najwyższe posiadanie w meczu","Wynik":f"{mp.get('player_name')} — {float(mp.get('value') or 0):.1f}% • {mp.get('match')}"})
            mx=dr.get("max_xg")
            if mx:
                detailed_rows.append({"Rekord":"📊 Najwyższe xG w meczu","Wynik":f"{mx.get('player_name')} — {float(mx.get('value') or 0):.2f} xG • {mx.get('match')}"})
            ta=dr.get("biggest_turnaround")
            if ta:
                detailed_rows.append({"Rekord":"🔄 Największy zwrot akcji","Wynik":f"{ta.get('winner_name')} odrobił -{ta.get('deficit')} • {ta.get('loser_name')} wypuścił +{ta.get('deficit')} • {ta.get('match')}"})
            if detailed_rows:
                st.markdown("### ⚽ Rekordy z przebiegu meczów")
                st.caption("Liczone tylko z nowych meczów, dla których zapisaliśmy szczegółową oś wydarzeń z minutami. Stare mecze nadal liczą się do rekordów ogólnych powyżej.")
                st.dataframe(pd.DataFrame(detailed_rows),hide_index=True,use_container_width=True)
    if section==sections[4]:
        st.markdown("### 👥 Drużyny")
        team_stats=db.team_stats()
        if not team_stats:st.info("Brak danych o drużynach z oficjalnych turniejów.")
        else:
            most_titles=max(team_stats,key=lambda x:(x["titles"],x["w"]))
            eligible=[x for x in team_stats if x["matches"]>=5];best_pct=max(eligible,key=lambda x:(x["win_pct"],x["w"])) if eligible else max(team_stats,key=lambda x:x["win_pct"])
            most_goals=max(team_stats,key=lambda x:x["gf"]);most_wins=max(team_stats,key=lambda x:x["w"])
            c1,c2,c3,c4=st.columns(4)
            c1.metric("🏆 Najwięcej tytułów",most_titles["team"],most_titles["titles"])
            c2.metric("📈 Najlepszy W%",best_pct["team"],f"{best_pct['win_pct']}%")
            c3.metric("⚽ Najwięcej goli",most_goals["team"],most_goals["gf"])
            c4.metric("🔥 Najwięcej wygranych",most_wins["team"],most_wins["w"])
            df=pd.DataFrame([{"Drużyna":x["team"],"Tytuły":x["titles"],"M":x["matches"],"W":x["w"],"R":x["d"],"P":x["l"],"W%":x["win_pct"],"Bramki":f"{x['gf']}:{x['ga']}","G/mecz":x["goals_per_match"],"Gracze":x["players"],"Najlepszy gracz":x["best_player"]} for x in team_stats])
            st.dataframe(df,hide_index=True,use_container_width=True)
            st.markdown("#### 📡 Live Team Rating")
            rating_version=st.segmented_control("Wersja gry",list(GAME_VERSIONS),default="FC26",key="team_rating_game_version")
            rating_version=normalize_game_version(rating_version)
            ratings=db.live_team_ratings(rating_version)
            if ratings:
                prior_note=" FC27 korzysta z płynnego prioru FC26 do 5. meczu danej drużyny." if rating_version=="FC27" else ""
                st.caption("Rating aktualizuje się z wynikami danej wersji gry; mała próbka jest przyciągana do neutralnych 50 pkt, a nowsze mecze ważą trochę więcej."+prior_note)
                st.dataframe(pd.DataFrame([{"Drużyna":x["team"],"Rating":round(float(x["rating"]),2),"M":x["matches"],"W%":x["win_pct"],"Bramki":f"{x['gf']}:{x['ga']}"} for x in ratings]),hide_index=True,use_container_width=True)
            else:
                st.info(f"Brak rozegranych oficjalnych meczów dla {rating_version}.")
    if section==sections[2]:
        st.markdown("### 👤 Profil i historia gracza")
        opts={p["name"]:p["player_id"] for p in stats};names=list(opts)
        selected=st.selectbox("Gracz",names,key="player_profile_select")
        profile=db.player_profile(opts[selected])
        if profile:
            c1,c2,c3,c4=st.columns(4)
            c1.metric("🏆 Tytuły",profile["titles"]);c2.metric("🏁 Finały",profile["finals"]);c3.metric("🔥 Wygrane",profile["w"],f"{profile['win_pct']}%")
            c4.metric("⚽ Bramki",profile["gf"],f"{profile['gd']:+d} bilans")
            st.caption("Forma — ostatnie 5: **"+" ".join(profile.get("form") or [])+"**" if profile.get("form") else "Brak ostatnich meczów")

            advanced=profile.get("advanced_stats") or {}
            if advanced:
                st.markdown("#### 📊 Advanced Stats")
                a1,a2,a3,a4=st.columns(4)
                a1.metric("xG / mecz",f"{advanced['xg_per_match']:.2f}" if advanced.get("xg_per_match") is not None else "—")
                a2.metric("xGA / mecz",f"{advanced['xga_per_match']:.2f}" if advanced.get("xga_per_match") is not None else "—")
                xgd=advanced.get("xgd_per_match")
                a3.metric("xGD / mecz",f"{xgd:+.2f}" if xgd is not None else "—")
                a4.metric("Posiadanie",f"{advanced['possession_pct']:.1f}%" if advanced.get("possession_pct") is not None else "—")
                a5,a6,a7=st.columns(3)
                a5.metric("Strzały / mecz",f"{advanced['shots_per_match']:.1f}" if advanced.get("shots_per_match") is not None else "—")
                a6.metric("Strzały rywala / mecz",f"{advanced['shots_against_per_match']:.1f}" if advanced.get("shots_against_per_match") is not None else "—")
                a7.metric("Faule / mecz",f"{advanced['fouls_per_match']:.1f}" if advanced.get("fouls_per_match") is not None else "—")

            render_player_ratings(profile)
            render_belt_view(profile.get("belt") or {},personal=True)
            render_compare_players(profile,opts,selected)
            render_player_development(profile,str(opts[selected]))
            event_stats=db.player_detailed_event_stats(opts[selected])
            st.markdown("#### 🧾 Dyscyplina, karne i minuty")
            if int(event_stats.get("coverage_matches") or 0)>0:
                st.caption(
                    f"Dane szczegółowe z **{int(event_stats.get('coverage_matches') or 0)}** oficjalnych meczów zapisanych z przebiegiem zdarzeń. "
                    "Starsze mecze bez minut i kartek nie są sztucznie liczone jako zera."
                )
                ec1,ec2,ec3,ec4,ec5,ec6=st.columns(6)
                ec1.metric("🟨 Żółte",int(event_stats.get("yellow_cards") or 0))
                ec2.metric("🟥 Czerwone",int(event_stats.get("red_cards") or 0))
                ec3.metric("🎯 Karne otrzymane",int(event_stats.get("penalties_awarded") or 0))
                ec4.metric("⚽ Z karnych",int(event_stats.get("penalties_scored") or 0))
                ec5.metric("❌ Karne zmarnowane",int(event_stats.get("penalties_missed") or 0))
                ec6.metric("↩️ Samobóje drużyny",int(event_stats.get("own_goals") or 0))

                gr1,gr2,gr3=st.columns(3)
                fastest=event_stats.get("fastest_goal")
                fastest_value=(f"{fastest.get('minute_label')}′" if fastest else "—")
                fastest_help=(fastest.get("footballer_name") if fastest else None)
                gr1.metric("⚡ Najszybszy gol",fastest_value,fastest_help)
                gr2.metric("🕘 Gole oznaczone jako 90′",int(event_stats.get("goals_90_plus") or 0))
                gr3.metric("➕ Gole w dogrywce",int(event_stats.get("extra_time_goals") or 0))
            else:
                st.caption("Brak jeszcze oficjalnych meczów tego gracza zapisanych ze szczegółowym przebiegiem.")

            st.markdown("#### 🏆 Gablota")
            selected_pid=str(opts[selected]);pa_profile=next((x for x in players_ach if str(x.get("player_id"))==selected_pid),{})
            tc1,tc2,tc3=st.columns(3)
            tc1.metric("🏆 Tytuły",profile["titles"]);tc2.metric("🥈 Finały",profile["finals"]);tc3.metric("🏅 Odznaki",f"{pa_profile.get('count',0)}/{pa_profile.get('total',len(ach.get('catalog') or []))}")
            awards_won=db.player_award_wins(selected_pid)
            if awards_won:
                st.markdown("**FIFA Night Awards:** " + " • ".join(f"{x['title']} {x['year']}" for x in awards_won))
            badges=pa_profile.get("unlocked") or []
            badge_group_order=[
                ("career","🏅 Kariera"),("rivalry","🔥 Forma i rywalizacja"),("match","🎮 Mecze"),
                ("hero","🎯 Bohaterowie i wydarzenia"),("tournament","🏆 Turnieje"),("teams","👕 Drużyny"),("finance","💰 Finanse"),
            ]
            def _render_badge_catalog(catalog,unlocked_keys,locked_by):
                known={key for key,_ in badge_group_order}
                groups=badge_group_order+[("other","🏅 Pozostałe")]
                for group_key,label in groups:
                    rows=[]
                    for c in catalog:
                        cgroup=str(c.get("category") or "other")
                        if cgroup not in known:cgroup="other"
                        if cgroup!=group_key:continue
                        key=str(c.get("key") or "")
                        if key in unlocked_keys:
                            status="✅ Zdobyta";progress_value="—"
                        else:
                            status="🔒 Do zdobycia";progress_value=(locked_by.get(key) or {}).get("progress") or "—"
                        r=rarity.get(key) or {};rarity_label=f"{r['owners']}/{r['players']} ({r['pct']}%)" if r.get("pct") is not None else "—"
                        rows.append({"Odznaka":f"{c.get('icon','🏅')} {c.get('name','')}","Jak zdobyć":c.get("desc") or "—","Status":status,"Postęp":progress_value,"Zdobyło graczy":rarity_label})
                    if rows:
                        won=sum(1 for row in rows if row["Status"]=="✅ Zdobyta")
                        st.markdown(f"**{label} · {won}/{len(rows)} zdobytych**")
                        st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)
            unlocked_keys={str(x.get("key")) for x in badges}
            locked_by={str(x.get("key")):x for x in (pa_profile.get("locked") or [])}
            st.markdown("#### 🏅 Odznaki")
            st.caption(f"{pa_profile.get('count',len(badges))}/{pa_profile.get('total',len(ach.get('catalog') or []))} zdobytych")
            bh1,bh2=st.columns(2)
            with bh1:
                with st.popover("🎖️ Zobacz moje",use_container_width=True):
                    if not badges:
                        st.caption("Ten gracz nie ma jeszcze zdobytych odznak.")
                    else:
                        catalog_by_key={str(c.get("key")):c for c in (ach.get("catalog") or [])}
                        known={key for key,_ in badge_group_order}
                        for group_key,label in badge_group_order+[("other","🏅 Pozostałe")]:
                            group_badges=[]
                            group_total=0
                            for c in (ach.get("catalog") or []):
                                cgroup=str(c.get("category") or "other")
                                if cgroup not in known:cgroup="other"
                                if cgroup==group_key:group_total+=1
                            for a in badges:
                                c=catalog_by_key.get(str(a.get("key"))) or a
                                cgroup=str(c.get("category") or "other")
                                if cgroup not in known:cgroup="other"
                                if cgroup==group_key:group_badges.append(a)
                            if not group_badges:continue
                            st.markdown(f"**{label} · {len(group_badges)}/{group_total}**")
                            for a in group_badges:
                                with st.expander(f"{a.get('icon','🏅')} {a.get('name','Odznaka')}",expanded=False):
                                    st.write(a.get("desc") or "—")
                                    date=str(a.get("earned_at") or "")[:10] or "—"
                                    where=str(a.get("event_context") or "").strip()
                                    st.caption(f"Zdobyta: {date}"+(f" • {where}" if where else ""))
                                    if a.get("match_context"):st.caption(f"Mecz: {a.get('match_context')}")
                                    if a.get("team_context"):st.caption(f"Drużyna: {a.get('team_context')}")
                                    if a.get("detail"):st.caption(str(a.get("detail")))
                                    r=rarity.get(str(a.get("key"))) or {}
                                    if r.get("pct") is not None:st.caption(f"Zdobyło {r['owners']} z {r['players']} graczy • {r['pct']}%")
            with bh2:
                with st.popover("🏅 Zobacz wszystkie",use_container_width=True):
                    st.markdown("**Wszystkie odznaki i warunki zdobycia**")
                    _render_badge_catalog(ach.get("catalog") or [],unlocked_keys,locked_by)
            moments=[x for x in timeline if selected.casefold() in str(x.get("detail") or "").casefold()]
            if moments:
                with st.expander("💎 Ważne momenty w historii FIFA Night",expanded=False):
                    for x in reversed(moments[-12:]):
                        st.write(f"{x.get('icon','💎')} **{x.get('title')}** — {x.get('detail') or '—'}")
            c1,c2,c3=st.columns(3)
            freq=profile.get("most_frequent");nem=profile.get("nemesis");fav=profile.get("favorite")
            c1.metric("🤝 Najczęstszy rywal",freq["name"] if freq else "—",f"{freq['meetings']} M" if freq else None)
            c2.metric("😈 Nemesis",nem["name"] if nem else "—",f"{nem['w']}W–{nem['l']}P" if nem else None)
            c3.metric("🎯 Ulubiony rywal",fav["name"] if fav else "—",f"{fav['w']}W–{fav['l']}P" if fav else None)
            if profile.get("teams"):
                st.markdown("#### 🎮 Drużyny gracza")
                st.dataframe(pd.DataFrame([{"Drużyna":x["team"],"M":x["matches"],"W":x["w"],"R":x["d"],"P":x["l"],"W%":x["win_pct"],"Bramki":f"{x['gf']}:{x['ga']}"} for x in profile["teams"]]),hide_index=True,use_container_width=True)
            if profile.get("history"):
                st.markdown("#### 🕘 Ostatnie mecze")
                hist_limit=st.segmented_control("Pokaż ostatnie",[5,10,15],default=5,key=f"player_history_limit_{selected_pid}") or 5
                recent=(profile.get("history") or [])[:int(hist_limit)]
                stage_labels={"GROUP":"GRUPA","LEAGUE":"LIGA","WB":"WINNERS","WB_FINAL":"FINAŁ WINNERS","LB":"LOSERS","LB_FINAL":"FINAŁ LOSERS","QF":"ĆWIERĆFINAŁ","BARRAGE":"BARAŻ","SF":"PÓŁFINAŁ","FINAL":"FINAŁ","RESET_FINAL":"RESET FINAL"}
                hist=[]
                for x in recent:
                    raw=x.get("played_at") or "";date=raw[:10] if raw else "—"
                    hist.append({"Data":date,"Wynik":x["result"],"Rozgrywki":x.get("event_context") or "FIFA Night","Faza":stage_labels.get(x.get("stage"),x.get("stage") or "—"),"Rywal":x["opponent"],"Drużyna":x["team"],"Rezultat":x.get("player_score") or x["score"]})
                st.dataframe(pd.DataFrame(hist),hide_index=True,use_container_width=True)
                event_icons={"normal_goal":"⚽","penalty_goal":"🎯","own_goal":"↩️","penalty_miss":"❌","yellow_card":"🟨","red_card":"🟥","injury":"🩹","substitution":"🔁"}
                for x in recent:
                    raw=x.get("played_at") or "";date=raw[:10] if raw else "—"
                    label=f"{x.get('result','—')} • {date} • vs {x.get('opponent','?')} • {x.get('player_score') or x.get('score','—')}"
                    with st.expander(label,expanded=False):
                        st.caption(f"{x.get('event_context') or 'FIFA Night'} • {stage_labels.get(x.get('stage'),x.get('stage') or '—')} • {x.get('team') or '—'} vs {x.get('opponent_team') or '—'}")
                        rating=x.get("elo") or {}
                        if rating:st.caption(f"⚡ ELO: {rating['delta']:+.1f} → {round(rating['elo'])} pkt")
                        sm=x.get("summary") or {}
                        if sm:
                            def _fmt(v,d=1):
                                try:return f"{float(v):.{d}f}" if v is not None else "—"
                                except Exception:return "—"
                            st.write(f"**Summary:** xG {_fmt(sm.get('xg_for'),2)}–{_fmt(sm.get('xg_against'),2)} • strzały {_fmt(sm.get('shots_for'),0)}–{_fmt(sm.get('shots_against'),0)} • posiadanie {_fmt(sm.get('possession_for'),0)}–{_fmt(sm.get('possession_against'),0)}%")
                        events=x.get("events") or []
                        if events:
                            st.write("**Events:**")
                            for evx in events:
                                minute=(str(evx.get("minute_label") or "").strip()+"′") if str(evx.get("minute_label") or "").strip() else ""
                                who=evx.get("footballer_name") or "—";team=evx.get("team") or ""
                                extra=(f" → {evx.get('related_footballer_name')}" if evx.get("event_type")=="substitution" and evx.get("related_footballer_name") else "")
                                st.caption(f"{event_icons.get(evx.get('event_type'),'•')} {minute} {who}{extra}"+(f" • {team}" if team else ""))
                        if not sm and not events:st.caption("Brak zapisanych szczegółów Summary / Events dla tego meczu.")

    if section==sections[4]:
        st.divider()
        st.markdown("### ⚽ Strzelcy")
        scorers=db.scorer_stats()
        if not scorers:st.info("Brak zapisanych strzelców w oficjalnych turniejach.")
        else:
            df=pd.DataFrame([{"#":i+1,"Zawodnik":x["name"],"Gole":x["goals"],"Mecze z golem":x["matches_scored"],"Drużyny":x["teams"]} for i,x in enumerate(scorers)])
            st.dataframe(df,hide_index=True,use_container_width=True)

        if not readonly:
            st.markdown("### ✏️ Listy zawodników drużyn")
            st.caption("Tu możesz dopisać zawodników do podpowiedzi. Wpisywanie w formularzu nie odświeża strony — zapis następuje dopiero po kliknięciu przycisku.")
            teams=db.scorer_roster_teams()
            selected_team=st.selectbox("Drużyna",teams,key="scorer_roster_team")
            current=db.team_scorer_options(selected_team)
            if current:
                st.caption("Aktualne podpowiedzi: " + " • ".join(x["name"] for x in current))
            with st.form("add_scorer_roster",clear_on_submit=True):
                raw=st.text_area("Dodaj zawodników",placeholder="Po jednym nazwisku w każdej linii",height=110)
                add_btn=st.form_submit_button("➕ Dodaj do drużyny",use_container_width=True)
            if add_btn:
                names=[x.strip() for x in raw.splitlines() if x.strip()]
                if not names:st.warning("Wpisz przynajmniej jednego zawodnika.")
                else:
                    try:
                        n=db.add_team_scorers(selected_team,names)
                        if n:st.success(f"Dodano {n} zawodników do {selected_team}.");rf()
                        else:st.info("Wszyscy wpisani zawodnicy byli już na liście.")
                    except ValueError as e:st.error(str(e))
        else:
            st.caption("Tryb podglądu — edycja list zawodników jest dostępna na urządzeniu ze sterowaniem.")

    if section==sections[6]:
        render_tournament_archive(readonly=readonly)

    if section==sections[5]:
        st.markdown("### 💸 Rozliczenia rozgrywek")
        st.caption("Każdy uczestnik oznaczony „Gra za kasę” wpłaca stawkę. W 1v1 mecz jest płatny tylko wtedy, gdy obaj grają za kasę. W turniejach niewypłacony jackpot przechodzi do następnego płatnego oficjalnego turnieju.")

        st.markdown("#### 📈 Ranking finansowy")
        finance=db.financial_ranking()
        if finance:
            best=finance[0]
            worst=min(finance,key=lambda x:(int(x.get("balance_cents") or 0),str(x.get("name") or "")))
            c1,c2=st.columns(2)
            best_amount=int(best.get("balance_cents") or 0); worst_amount=int(worst.get("balance_cents") or 0)
            best_sign="+" if best_amount>0 else ""; worst_sign="+" if worst_amount>0 else ""
            c1.metric("💰 Najbardziej na plus",f"{best.get('name')} • {best_sign}{pln_cents(best_amount)} zł")
            c2.metric("📉 Najbardziej na minus",f"{worst.get('name')} • {worst_sign}{pln_cents(worst_amount)} zł")
            finance_rows=[]
            for i,row in enumerate(finance,1):
                amount=int(row.get("balance_cents") or 0); sign="+" if amount>0 else ""
                finance_rows.append({
                    "#":i,
                    "Gracz":row.get("name"),
                    "Bilans":f"{sign}{pln_cents(amount)} zł",
                    "Wygrane":f"{pln_cents(row.get('won_cents') or 0)} zł",
                    "Wpłacone":f"{pln_cents(row.get('paid_cents') or 0)} zł",
                    "Płatne rozgrywki":int(row.get("paid_tournaments") or 0),
                    "Wygrane rozgrywki":int(row.get("wins") or 0),
                })
            st.dataframe(pd.DataFrame(finance_rows),hide_index=True,use_container_width=True)
            st.caption("Ranking liczy płatne oficjalne rozgrywki, także 1v1 i wydarzenia już oznaczone jako rozliczone. Jackpot dotyczy wyłącznie turniejów.")
        else:
            st.info("Ranking finansowy pojawi się po zakończeniu pierwszej płatnej oficjalnej rozgrywki.")

        if readonly:
            current_jackpot=db.current_jackpot_cents()
            if current_jackpot>0:st.warning(f"🎰 Aktualny jackpot: **{pln_cents(current_jackpot)} zł**")
            st.caption("Tryb podglądu — bieżące rozliczenia i ich edycja są dostępne tylko na urządzeniu ze sterowaniem.")
            return

        st.divider()
        st.markdown("#### 💳 Bieżące rozliczenie")
        st.caption("Wybierz kilka nierozliczonych rozgrywek, a aplikacja skompensuje wzajemne należności i poda najkrótszą listę końcowych przelewów.")
        current_jackpot=db.current_jackpot_cents()
        if current_jackpot>0:st.warning(f"🎰 Aktualny jackpot do następnego płatnego oficjalnego turnieju: **{pln_cents(current_jackpot)} zł**")
        recent=db.settlement_tournaments(100)
        if not recent:
            st.info("Brak zakończonych oficjalnych rozgrywek do rozliczenia.")
        else:
            by_id={x["id"]:x for x in recent}
            def settle_label(tid):
                x=by_id[tid]; raw=x.get("completed_at") or x.get("created_at") or ""; date=str(raw)[:10] or "—"
                if x.get("format_key")=="duel1v1":no="⚔️ 1v1"
                else:no=f"🏆 turniej #{x.get('official_no')}" if x.get("official_no") else "🏆 turniej"
                status="✅ rozliczony" if x.get("settled") else "🟠 nierozliczony"
                cash=f"{int(x.get('cash_count') or 0)}/{int(x.get('player_count') or 0)} za kasę"
                return f"{no} • {date} • {cash} • 🥇 {x.get('champion_name') or '?'} • {pln_cents(x['stake_cents'])} zł/os. • {status}"

            show_settled=st.toggle("Pokaż także rozliczone rozgrywki",value=False,key="settlement_show_settled")
            available=[x for x in recent if show_settled or not x.get("settled")]
            allowed_ids={x["id"] for x in available}
            positive_unsettled=[x["id"] for x in available if int(x.get("stake_cents") or 0)>0 and not x.get("settled")]
            default_ids=positive_unsettled[:min(4,len(positive_unsettled))]
            select_key="settlement_tournaments_select"
            if select_key not in st.session_state:
                st.session_state[select_key]=default_ids
            else:
                current=st.session_state.get(select_key) or []
                st.session_state[select_key]=[tid for tid in current if tid in allowed_ids]

            if available:
                selected=st.multiselect(
                    "Rozgrywki do wspólnego rozliczenia",
                    options=[x["id"] for x in available],
                    format_func=settle_label,
                    key=select_key,
                    placeholder="Wybierz 2, 3, 4 lub więcej rozgrywek",
                )
                st.caption("Domyślnie zaznaczam maksymalnie 4 ostatnie nierozliczone płatne rozgrywki. Możesz wybrać dowolny zestaw.")
            else:
                selected=[]
                st.success("✅ Wszystkie widoczne rozgrywki są już rozliczone.")

            with st.expander("✏️ Ustaw stawkę lub zmień status starej rozgrywki"):
                edit_tid=st.selectbox("Rozgrywka",options=[x["id"] for x in recent],format_func=settle_label,key="settlement_edit_tid")
                current_stake=float(by_id[edit_tid].get("stake_per_player") or 0)
                current_settled=bool(by_id[edit_tid].get("settled"))
                with st.form(f"settlement_edit_form_{edit_tid}"):
                    edit_stake=st.number_input("Stawka na osobę (zł)",min_value=0.0,value=current_stake,step=5.0,format="%.2f",key=f"settlement_edit_value_{edit_tid}")
                    edit_settled=st.checkbox("✅ Ten turniej jest już rozliczony",value=current_settled,key=f"settlement_edit_settled_{edit_tid}")
                    st.caption("Możesz uzupełnić stawkę starej rozgrywki i od razu oznaczyć ją jako rozliczoną.")
                    save_finance=st.form_submit_button("💾 ZAPISZ",use_container_width=True)
                if save_finance:
                    try:
                        db.set_tournament_finance(edit_tid,edit_stake,edit_settled)
                        st.success("Stawka i status rozliczenia zostały zapisane.")
                        rr()
                    except ValueError as e: st.error(str(e))

            if selected:
                settlement=db.settlement_summary(selected)
                used=settlement.get("tournaments") or []
                if not used:
                    st.warning("Wybrane rozgrywki nie mają jeszcze wpisanej dodatniej stawki.")
                else:
                    def event_label(x):
                        raw=x.get("completed_at") or x.get("created_at") or "";date=str(raw)[:10] or "—"
                        if x.get("format_key")=="duel1v1":kind="⚔️ 1v1"
                        else:kind=f"🏆 turniej #{x.get('official_no')}" if x.get("official_no") else "🏆 turniej"
                        cash=f"{int(x.get('cash_count') or 0)}/{int(x.get('player_count') or 0)} za kasę"
                        return f"{kind} • {date} • {cash} • 🥇 {x.get('champion_name') or '?'} • {pln_cents(x.get('stake_cents') or 0)} zł/os."
                    st.markdown("#### 📋 Rozgrywki objęte rozliczeniem")
                    used_ids={x["id"] for x in used}
                    selected_ids=set(selected)
                    for event in used:
                        suffix=" • 🎰 dodane automatycznie jako źródło jackpotu" if event["id"] not in selected_ids else ""
                        st.write(f"• **{event_label(event)}**{suffix}")
                    c1,c2=st.columns(2)
                    c1.metric("Łączna suma wpisowych",f"{pln_cents(settlement.get('total_pot_cents',0))} zł")
                    pending=int(settlement.get("pending_jackpot_cents") or 0)
                    consumed=max([int(x.get("jackpot_in_cents") or 0) for x in used] or [0])
                    if pending>0:c2.metric("🎰 Jackpot do przeniesienia",f"{pln_cents(pending)} zł")
                    elif consumed>0:c2.metric("🎰 Jackpot wykorzystany",f"{pln_cents(consumed)} zł")
                    else:c2.metric("🎰 Jackpot w tym zestawie","0,00 zł")

                    st.markdown("#### 💳 Kto komu przelewa")
                    transfers=settlement.get("transfers") or []
                    lines=[]
                    if transfers:
                        for tr in transfers:
                            text=f"{tr['from_name']} → {tr['to_name']}: {pln_cents(tr['amount_cents'])} zł"
                            st.success(f"💸 **{text}**");lines.append(text)
                        st.caption("Wzajemne należności są kompensowane — nie trzeba rozliczać każdej rozgrywki osobno.")
                        st.code("\n".join(lines),language=None)
                    elif pending>0:
                        st.warning("🎰 W tym zestawie część pieniędzy nie ma jeszcze odbiorcy — jackpot przechodzi do kolejnego płatnego oficjalnego turnieju.")
                    else:
                        st.success("✅ Po wybranych rozgrywkach nikt nikomu nic nie jest winien.")

                    st.markdown("#### ⚖️ Bilans wybranych rozgrywek")
                    balance_rows=[]
                    for row in settlement.get("balances") or []:
                        amount=int(row.get("balance_cents") or 0);sign="+" if amount>0 else ""
                        balance_rows.append({"Gracz":row.get("name"),"Bilans":f"{sign}{pln_cents(amount)} zł"})
                    if balance_rows:st.dataframe(pd.DataFrame(balance_rows),hide_index=True,use_container_width=True)

                    export_lines=["FIFA NIGHT — ROZLICZENIE","","ROZGRYWKI:"]+[f"- {event_label(x)}" for x in used]
                    export_lines += ["",f"WPISOWE: {pln_cents(settlement.get('total_pot_cents',0))} zł"]
                    if pending:export_lines.append(f"JACKPOT DO PRZENIESIENIA: {pln_cents(pending)} zł")
                    elif consumed:export_lines.append(f"JACKPOT WYKORZYSTANY: {pln_cents(consumed)} zł")
                    export_lines += ["","PRZELEWY:"] + ([f"- {line}" for line in lines] if lines else ["- brak"])+["","BILANS:"]
                    for row in settlement.get("balances") or []:
                        amount=int(row.get("balance_cents") or 0);sign="+" if amount>0 else ""
                        export_lines.append(f"- {row.get('name')}: {sign}{pln_cents(amount)} zł")
                    c1,c2=st.columns(2)
                    with c1:
                        st.download_button("⬇️ Rozliczenie TXT",data="\n".join(export_lines),file_name="fifa-night-rozliczenie.txt",mime="text/plain",use_container_width=True,key="settlement_txt_download")
                    with c2:
                        settlement_png=generate_settlement_png(settlement,[event_label(x) for x in used])
                        st.download_button("⬇️ Rozliczenie PNG 1080×1080",data=settlement_png,file_name="fifa-night-rozliczenie.png",mime="image/png",use_container_width=True,key="settlement_png_download")

                    unsettled_used=[str(x["id"]) for x in used if not x.get("settled")]
                    if unsettled_used:
                        st.caption("Gdy przelewy są już wykonane, oznacz te rozgrywki jako rozliczone. Znikną z domyślnej listy, ale nadal zostaną w rankingu finansowym.")
                        if st.button("✅ OZNACZ WYBRANE ROZGRYWKI JAKO ROZLICZONE",use_container_width=True,key="settlement_mark_selected_paid"):
                            changed=db.set_tournaments_settled(unsettled_used,True)
                            if changed:st.success(f"Oznaczono jako rozliczone: {changed} rozgrywki.")
                            rr()
                    else:
                        st.info("Te rozgrywki są już oznaczone jako rozliczone.")
            elif available:
                st.info("Wybierz rozgrywki, które chcesz razem rozliczyć.")




def render_global_milestones(readonly:bool=False):
    st.markdown("### 🏛️ Kamienie milowe FIFA Night")
    ms=db.global_milestones()
    nxt=ms.get("next") or []
    if nxt:
        st.markdown("#### 🎯 Następne jubileusze")
        ncols=st.columns(min(4,len(nxt)))
        for i,x in enumerate(nxt):
            with ncols[i%len(ncols)]:
                st.metric(x["name"],f"{x['current']} / {x['target']}",f"zostało {x['left']}")
    timeline=ms.get("timeline") or []
    if timeline:
        st.markdown("#### 💎 Oś historii")
        grouped={}
        for x in reversed(timeline):
            when=fmt_history_datetime(x.get("earned_at"))
            day,time=(when.split(" ",1)+[""])[:2] if " " in when else (when,"")
            day=(day or "—").replace(".","-")
            grouped.setdefault(day,[]).append((time,x))
        for idx,(day,items) in enumerate(grouped.items()):
            with st.expander(f"📅 {day}",expanded=(idx==0)):
                for tm,x in items:
                    where=(f"FIFA Night #{x.get('tournament_no')}" if x.get("tournament_no") else "")
                    if x.get("match_no") is not None:where+=(" • " if where else "")+f"mecz {x.get('match_no')}"
                    place=f" • {where}" if where else ""
                    detail=f" — {x.get('detail')}" if x.get("detail") else ""
                    clock=f"**{tm}** • " if tm else ""
                    st.markdown(f"- {clock}{x.get('icon','💎')} **{x.get('title','Kamień milowy')}**{place}{detail}")
    else:
        st.info("Pierwsze kamienie milowe pojawią się po rozegraniu oficjalnych spotkań.")
    if ms.get("pending_goal_scorers") and not readonly:
        st.markdown("#### ⚽ Jubileuszowe gole do uzupełnienia")
        st.caption("Jeśli w historycznym meczu nie da się ustalić kolejności bramek automatycznie, organizator może wskazać autora jubileuszowego gola.")
        render_pending_goal_milestones(compact=False)

def award_owner_name(category_key, candidate_id=None, candidate_name=None):
    """Return the FIFA Night player who owns a single-player physical Award.

    Pair/team/non-player Awards deliberately return None so the organizer UI never
    attributes a shared or non-player trophy to one person by accident.
    """
    key=str(category_key or "")
    name=str(candidate_name or "").strip()
    if key in DIRECT_PLAYER_AWARD_KEYS:
        return name or None
    if key=="player_scorers":
        # Scorer candidates are displayed as "footballer — FIFA Night player".
        return (name.rsplit(" — ",1)[1].strip() if " — " in name else name) or None
    return None


def render_awards(readonly:bool=False):
    st.subheader("🏆 FIFA Night Awards")
    section=st.segmented_control("Sekcja",["🏆 Awards","🎯 Klasyfikacje","🏛️ Kamienie milowe","👑 Pas mistrzowski"],default="🏆 Awards",key=f"awards_section_{int(readonly)}",label_visibility="collapsed") or "🏆 Awards"
    if section=="👑 Pas mistrzowski":
        render_belt_view(db.belt_state());return
    if section=="🏛️ Kamienie milowe":
        render_global_milestones(readonly=readonly)
        return
    if section=="🏆 Awards":
        st.info("TOP 5 według wyników. Laureatów wybiera organizator.")
    else:
        st.info("Klasyfikacje sezonu bez statuetek.")
    year=datetime.now().year
    season_info=db.current_awards_season();season_no=int(season_info.get("season_no") or 1);scope_key=f"{year}_s{season_no}"
    started_label=fmt_history_datetime(season_info.get("started_at")) if season_info.get("started_at") else "—"
    st.markdown(f"### 🗓️ Sezon {season_no}")
    st.caption(f"Aktualny okres Awards • start: **{started_label}**. Po zakończeniu Gali możesz zamknąć sezon — statystyki ogólne i historia meczów nie są resetowane.")
    history=db.awards_season_history()
    if history:
        with st.expander(f"📚 Zamknięte sezony ({len(history)})",expanded=False):
            hist_rows=[]
            for h in reversed(history):
                winners=h.get("gala_winner_summary") or []
                player_winner=next((x.get("name") for x in winners if str(x.get("key") or "")=="player_year"),"—")
                hist_rows.append({"Sezon":h.get("label") or f"Sezon {h.get('season_no')}","Od":fmt_history_datetime(h.get("started_at")),"Do":fmt_history_datetime(h.get("ended_at")),"Gracz Sezonu":player_winner})
            st.dataframe(pd.DataFrame(hist_rows),hide_index=True,use_container_width=True)
    data=db.cached_annual_awards(year);overview=data.get("overview") or {};cats=data.get("categories") or [];selections=data.get("selections") or {};nomination_summary=data.get("nomination_summary") or []
    c1,c2,c3,c4,c5=st.columns(5)
    c1.metric("🏆 Turnieje",overview.get("tournaments",0));c2.metric("⚔️ 1v1",overview.get("duels",0));c3.metric("🎮 Mecze",overview.get("matches",0));c4.metric("⚽ Gole",overview.get("goals",0));c5.metric("👥 Gracze",overview.get("players",0))
    if not cats:
        st.warning("Brak wystarczających oficjalnych danych do Awards w tym sezonie.")
        return

    award_cats=[c for c in cats if c.get("award")]
    view_cats=[c for c in cats if not c.get("award")]

    if section=="🎯 Klasyfikacje":
        ranking_priority_index={key:i for i,key in enumerate(CLASSIFICATION_DISPLAY_ORDER)}
        view_cats=sorted(
            view_cats,
            key=lambda c:(ranking_priority_index.get(str(c.get("key")),len(CLASSIFICATION_DISPLAY_ORDER)), str(c.get("title") or "")),
        )
        st.markdown("### 🎯 Klasyfikacje sezonu — TOP 5")
        if not view_cats:
            st.info("Na razie za mało materiału. Sezon jeszcze się rozkręca.")
            return
        cols=st.columns(2)
        for idx,cat in enumerate(view_cats):
            with cols[idx % 2]:
                st.markdown(f"#### {cat['title']}")
                st.caption(cat.get("description") or "")
                candidates=cat.get("candidates") or []
                if candidates:
                    st.dataframe(pd.DataFrame([{"#":i,"Gracz":x.get("name"),"Wynik":x.get("reason") or "—"} for i,x in enumerate(candidates[:5],1)]),hide_index=True,use_container_width=True)
                else:
                    st.caption("Za mało danych.")
        return

    # W zwykłym widoku AWARDS pokazujemy dokładnie tę samą kolejność kategorii,
    # w której organizator później wybiera laureatów. Tutaj lista pozostaje płaska:
    # bez etapów, nagłówków grup i dodatkowych opisów kolejności.
    award_priority_index={key:i for i,key in enumerate(AWARD_DISPLAY_ORDER)}
    award_cats=sorted(
        award_cats,
        key=lambda c:(award_priority_index.get(str(c.get("key")),len(AWARD_DISPLAY_ORDER)), str(c.get("title") or "")),
    )

    st.markdown("### 🏅 Kandydaci LIVE — TOP 5")
    for cat in award_cats:
        candidates=cat.get("candidates") or []
        selected=selections.get(cat["key"]) or {}
        selected_note=f" • 🏅 wybrany laureat: **{selected.get('name')}**" if selected.get("name") else ""
        qualified_label=(" • TOP 5" if len(candidates)>=5 else f" • {len(candidates)} zakwalifikowanych")
        with st.expander(f"{cat['title']}{qualified_label}",expanded=cat.get("key") in ("player_year","offensive","defense")):
            if cat.get("engraving"):
                st.markdown(f"**🏷️ GRAWER:** `{cat['engraving']}`")
            st.caption(cat.get("description") or "")
            if selected_note: st.markdown(selected_note)
            if not candidates:
                st.info("Za mało danych.")
            elif cat.get("key")=="debut":
                def debut_table_rows(items):
                    return [{
                        "#":i,
                        "Gracz":x.get("name"),
                        "W-D-L":f"{x.get('w',0)}-{x.get('d',0)}-{x.get('l',0)}",
                        "W%":x.get("win_pct",0),
                        "Pkt/mecz":x.get("points_per_match",0),
                        "Gole":f"{x.get('gf',0)}:{x.get('ga',0)}",
                        "Bilans":f"{int(x.get('gd',0)):+d}",
                        "SF / finały ścieżki":x.get("deep_runs",0),
                        "Finały":x.get("finals",0),
                        "Tytuły":x.get("titles",0),
                    } for i,x in enumerate((items or [])[:5],1)]

                first5=cat.get("debut_first5") or []
                first10=cat.get("debut_first10") or []
                # Zgodność z sesją / backendem sprzed rozszerzenia Debiutu Sezonu:
                # jeśli główny ranking już ma rekordy z informacją o oknie, nie pokazuj
                # fałszywego komunikatu „nikt nie ma 5/10 meczów”.
                if not first5 and not first10 and candidates:
                    c5=[x for x in candidates if int(x.get("matches") or 0)==5]
                    c10=[x for x in candidates if int(x.get("matches") or 0)==10]
                    if c5:first5=c5
                    if c10:first10=c10
                st.markdown("**⚡ Pierwsze 5 meczów — tempo wejścia do FIFA Night**")
                if first5:
                    st.dataframe(pd.DataFrame(debut_table_rows(first5)),hide_index=True,use_container_width=True)
                else:
                    st.caption("Nikt z tegorocznych debiutantów nie ma jeszcze 5 oficjalnych meczów turniejowych.")
                st.markdown("**🏁 Pierwsze 10 meczów — główna próba Debiutu Sezonu**")
                if first10:
                    st.dataframe(pd.DataFrame(debut_table_rows(first10)),hide_index=True,use_container_width=True)
                else:
                    st.caption("Nikt z tegorocznych debiutantów nie ma jeszcze 10 oficjalnych meczów turniejowych — na razie patrzymy więc na pierwsze 5.")
            else:
                rows=[{"#":i,"Kandydat":x.get("name"),"Dlaczego jest wysoko":x.get("reason") or "—"} for i,x in enumerate(candidates[:5],1)]
                st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)
                secondary=cat.get("secondary")
                if secondary and cat.get("key")=="finance":
                    st.caption(f"📉 Sponsor FIFA Night: **{secondary.get('name')}** — {secondary.get('reason','')}")
                elif secondary and cat.get("key")=="team_best":
                    st.caption(f"📉 Najgorsza drużyna sezonu: **{secondary.get('name')}** — {secondary.get('reason','')}")

    if nomination_summary:
        st.divider();st.markdown("### 🌟 Najczęściej nominowani")
        st.caption("Liczymy wszystkie kategorie Awards, w których nominowany jest gracz FIFA Night — niezależnie od tego, czy dana kategoria ma fizyczną statuetkę. Każda kategoria liczy się maksymalnie raz na gracza. Rywalizacja Sezonu i Mecz Sezonu liczą obu uczestników, a w Królu Strzelców nominacja trafia do gracza, dla którego strzelał dany piłkarz. Drużyna Sezonu i Supersnajper Sezonu nie są przypisane do konkretnego gracza FIFA Night. Z nazw wypisujemy tylko kategorie, w których gracz jest w TOP 2.")

        # Budujemy nazwy kategorii TOP 2 bezpośrednio z aktualnie wyświetlanych
        # rankingów. Dzięki temu kolumna nie zależy od pomocniczego pola zwracanego
        # przez backend i nie może zostać pusta przy poprawnie policzonym TOP 2.
        direct_player_nomination_keys=DIRECT_PLAYER_AWARD_KEYS
        top2_titles_by_player={}
        for cat in award_cats:
            key=str(cat.get("key") or "")
            if key not in PLAYER_NOMINATION_KEYS or key in ("match_year","rivalry"):
                # Nagrody par mają dwóch właścicieli nominacji; listę dla nich
                # bierzemy bezpośrednio z nomination_summary policzonego w backendzie.
                continue
            title=str(cat.get("title") or key)
            # Usuń wyłącznie emoji/pierwszy znacznik z tytułu, zachowując pełną nazwę nagrody.
            clean_title=title.split(" ",1)[1] if " " in title else title
            for cand in (cat.get("candidates") or [])[:2]:
                cid=str(cand.get("id") or "")
                pid=cid.split("|",1)[0] if key=="player_scorers" else cid
                if not pid:
                    continue
                top2_titles_by_player.setdefault(pid,[])
                if clean_title not in top2_titles_by_player[pid]:
                    top2_titles_by_player[pid].append(clean_title)

        rows=[]
        for i,x in enumerate(nomination_summary[:10],1):
            pid=str(x.get("player_id") or "")
            live_titles=list(top2_titles_by_player.get(pid,[]))
            backend_titles=[str(c).split(" ",1)[1] if " " in str(c) else str(c) for c in (x.get("categories_top2") or [])]
            # Backend jest źródłem prawdy dla Meczu Sezonu, bo jedna nominacja należy
            # jednocześnie do obu uczestników. Dla pozostałych kategorii scalamy listy,
            # żeby zachować zgodność przy przejściowym cache/session state.
            for title in backend_titles:
                if title not in live_titles:
                    live_titles.append(title)
            cats_txt=", ".join(live_titles)
            rows.append({"#":i,"Gracz":x.get("name"),"TOP 3":x.get("top3",0),"TOP 5":x.get("top5",0),"#1 w kategorii":x.get("first",0),"Kategorie TOP 2":cats_txt or "brak TOP 2"})
        st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)

    st.divider();st.markdown("### 🔐 Organizator — wybór laureatów")
    st.caption("Wybierz laureatów w całej puli, a następnie zapisz ją jednym kliknięciem.")
    secret_ready=bool(admin_password())
    if readonly:
        st.info("📺 Tryb podglądu — kandydaci i wybrani laureaci są widoczni, ale wyboru dokonuje się na urządzeniu ze sterowaniem.")
    elif not secret_ready:
        st.warning("Brak ADMIN_PASSWORD w Streamlit Secrets — kandydaci są widoczni, ale wybór laureatów jest zablokowany.")
    elif not st.session_state.get("awards_admin_ok"):
        with st.form("awards_unlock"):
            pwd=st.text_input("Hasło administratora",type="password",key="awards_pwd")
            unlock=st.form_submit_button("🔓 ODBLOKUJ WYBÓR LAUREATÓW",use_container_width=True)
        if unlock:
            if admin_ok(pwd):st.session_state.awards_admin_ok=True;rr()
            else:st.error("Nieprawidłowe hasło.")
    else:
        # Kategorie są wybierane w kolejności od najbardziej prestiżowych do bardziej
        # specjalistycznych i zabawowych. Nie blokujemy organizatora: ranking jest
        # podpowiedzią, a licznik nagród pomaga świadomie rozłożyć wyróżnienia.
        notice=st.session_state.pop("awards_pool_saved_notice",None)
        if notice:st.success(notice)
        direct_player_awards=DIRECT_PLAYER_AWARD_KEYS

        cat_by_key={str(c.get("key") or ""):c for c in award_cats}
        trophy_counts_by_id={}
        trophy_names_by_id={}
        for key,sel in selections.items():
            key=str(key or ""); sel=sel or {}
            if key not in AWARD_ENGRAVINGS:
                continue
            cat=cat_by_key.get(key) or {}
            selected_id=str(sel.get("id") or "")
            picked=next((x for x in (cat.get("candidates") or []) if str(x.get("id") or "")==selected_id),None)
            if not picked:
                continue
            owners=award_trophy_player_ids(key,picked)
            for owner_id in dict.fromkeys(owners):
                owner_name=""
                if key in direct_player_awards:
                    owner_name=str(picked.get("name") or sel.get("name") or "")
                elif key=="player_scorers":
                    candidate_name=str(picked.get("name") or sel.get("name") or "")
                    owner_name=(candidate_name.rsplit(" — ",1)[1].strip() if " — " in candidate_name else candidate_name)
                elif key=="match_year":
                    ids=[str(x or "") for x in (picked.get("participant_ids") or [])]
                    names=[str(picked.get("home_name") or ""),str(picked.get("away_name") or "")]
                    try: owner_name=names[ids.index(owner_id)]
                    except Exception: owner_name=owner_id
                trophy_counts_by_id[owner_id]=trophy_counts_by_id.get(owner_id,0)+1
                if owner_name:trophy_names_by_id[owner_id]=owner_name

        counts={trophy_names_by_id.get(pid,pid):n for pid,n in trophy_counts_by_id.items()}

        if counts:
            spread_rows=[{"Gracz":name,"Wybrane statuetki":n} for name,n in sorted(counts.items(),key=lambda x:(-x[1],x[0]))]
            st.markdown("#### 🎁 Rozkład zapisanych statuetek")
            st.dataframe(pd.DataFrame(spread_rows),hide_index=True,use_container_width=True)
            assigned_trophies=sum(counts.values())
            st.caption(f"Łącznie przypisanych statuetek: **{assigned_trophies} / {PHYSICAL_TROPHY_COUNT}**. Rywalizacja Sezonu, Drużyna Sezonu i Supersnajper Sezonu pozostają pełnoprawnymi kategoriami Gali, ale nie zwiększają tego licznika.")
        else:
            st.caption("Nie wybrano jeszcze laureatów.")


        award_priority_groups=AWARD_PRIORITY_GROUPS
        cat_by_key={str(c.get("key")):c for c in award_cats}
        pick_no=0
        for group_no,(group_title,group_desc,keys) in enumerate(award_priority_groups,1):
            group_cats=[cat_by_key[k] for k in keys if k in cat_by_key and (cat_by_key[k].get("candidates") or [])]
            if not group_cats:continue
            expected={cat["key"]:selections.get(cat["key"]) for cat in group_cats}
            # A different saved selection (also after RESET) must not reuse stale widget values.
            fingerprint=hashlib.sha256(json.dumps(expected,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:16]
            form_key=f"award_pool_{scope_key}_{group_no}_{fingerprint}"
            st.markdown(f"#### {group_title}")
            st.caption(f"Zapisani laureaci: {sum(bool((sel or {}).get('id')) for sel in expected.values())}/{len(group_cats)}")
            choices={}
            with st.form(form_key):
                for cat in group_cats:
                    pick_no+=1
                    candidates=(cat.get("candidates") or [])[:3]
                    selected=selections.get(cat["key"]) or {}
                    current_id=str(selected.get("id") or "")
                    candidate_by_id={str(x.get("id")):x for x in candidates}
                    ids=[""]+list(candidate_by_id)
                    label_by={"":"— Nie wybrano / usuń wybór —"}
                    for pos,x in enumerate(candidates,1):
                        cid=str(x.get("id")); cname=str(x.get("name") or "")
                        owner=award_owner_name(cat.get("key"),cid,cname)
                        rank=f"#{pos}"
                        reason=str(x.get("reason") or "").strip()
                        stat_note=f" • {reason}" if reason else ""
                        if owner:
                            won=counts.get(owner,0)
                            award_note="🆕 bez zapisanej nagrody" if won==0 else f"🏅 zapisane: {won}"
                            if cat.get("key")=="player_scorers":
                                label_by[cid]=f"{rank} {cname}{stat_note} • {owner}: {award_note}"
                            else:
                                label_by[cid]=f"{rank} {cname}{stat_note} • {award_note}"
                        else:
                            label_by[cid]=f"{rank} {cname}{stat_note}"
                    # Preserve a previously saved winner even if they fell outside today's TOP 3.
                    if current_id and current_id not in candidate_by_id:
                        ids.append(current_id)
                        candidate_by_id[current_id]=selected
                        label_by[current_id]=f"{selected.get('name') or current_id} • zapisany laureat (poza TOP 3)"
                    default_index=ids.index(current_id) if current_id in ids else 0
                    engraving_note=f" — grawer: {cat['engraving']}" if cat.get("engraving") else ""
                    choice=st.selectbox(f"{pick_no}. {cat['title']}{engraving_note}",options=ids,index=default_index,format_func=lambda x,m=label_by:m.get(x,x),key=f"{form_key}_{cat['key']}")
                    cand=candidate_by_id.get(choice)
                    choices[cat["key"]]={"id":str(cand.get("id")),"name":str(cand.get("name"))} if cand else None
                save=st.form_submit_button(f"🏅 ZAPISZ PULĘ {group_no}/4",use_container_width=True)
            if save:
                try:
                    changed=db.save_award_selection_pool(year,season_no,choices,expected)
                except ValueError as e:
                    st.error(str(e))
                else:
                    st.session_state["awards_pool_saved_notice"]=f"Zapisano pulę {group_no}/4. Zmienione wybory: {changed}."
                    rr()
            st.divider()
        with st.expander("🧹 Reset gali / laureatów",expanded=False):
            st.caption("Opcja administracyjna do prób i korekt. Czyści wszystkich laureatów bieżącego sezonu oraz resetuje stan Gali. Mecze, rankingi, statystyki, odznaki i historia zostają bez zmian.")
            if not GALA_TEST_MODE:
                st.warning("Tryb testowy Gali nie jest włączony, dlatego reset wymaga ręcznego potwierdzenia. Używaj tylko wtedy, gdy naprawdę chcesz powtórzyć wybór laureatów.")
            with st.form(f"awards_reset_all_{scope_key}"):
                confirm=st.text_input("Wpisz RESET, aby potwierdzić",key=f"awards_reset_all_confirm_{scope_key}")
                wipe=st.form_submit_button("🗑️ RESETUJ WSZYSTKICH LAUREATÓW I GALĘ",use_container_width=True)
            if wipe:
                if str(confirm or "").strip().upper()!="RESET":
                    st.error("Wpisz RESET, aby potwierdzić.")
                else:
                    if GALA_TEST_MODE:
                        removed=db.clear_all_award_selections_for_test(year)
                    else:
                        existing=db.award_selections(year) or {}
                        removed=0
                        for award_key in list(existing.keys()):
                            removed += int(bool(db.clear_award_selection(year,award_key)))
                        db.reset_awards_gala(year)
                    st.success(f"Wyczyszczono {removed} wyborów laureatów. Gala wróciła do stanu przed startem.")
                    rr()
        st.markdown("#### 🏁 Zakończenie sezonu")
        gala_state=db._gala_load_state(year)
        gala_finished=str(gala_state.get("status") or "") == "finished"
        with st.expander(f"🏁 Zakończ Sezon {season_no}",expanded=False):
            if not gala_finished:
                status_label=str(gala_state.get("status") or "idle")
                st.info(f"Najpierw zakończ Galę. Aktualny stan Gali: **{status_label}**. Po kliknięciu „ZAKOŃCZ GALĘ” ten przycisk się odblokuje.")
                st.button("🏁 ZAKOŃCZ SEZON I OTWÓRZ NOWY",use_container_width=True,disabled=True,key=f"close_awards_season_disabled_{scope_key}")
            else:
                st.warning("To zamrozi wyniki Awards i Galę tego sezonu. Następny oficjalny mecz/turniej będzie już liczony do nowego sezonu. Historia meczów, statystyki ogólne, H2H, odznaki i kamienie milowe zostają bez zmian.")
                with st.form(f"close_awards_season_{scope_key}"):
                    close_confirm=st.text_input("Wpisz ZAKOŃCZ SEZON",key=f"close_awards_season_confirm_{scope_key}")
                    close_submit=st.form_submit_button("🏁 ZAKOŃCZ SEZON I OTWÓRZ NOWY",use_container_width=True)
                if close_submit:
                    if str(close_confirm or "").strip().upper()!="ZAKOŃCZ SEZON":
                        st.error("Wpisz dokładnie: ZAKOŃCZ SEZON")
                    else:
                        try:
                            result=db.close_current_awards_season()
                            new_no=int((result.get("current") or {}).get("season_no") or season_no+1)
                            st.session_state.awards_admin_ok=False
                            st.success(f"Sezon {season_no} zamknięty. Rozpoczął się Sezon {new_no}.")
                            rr()
                        except ValueError as e:
                            st.error(str(e))
        if st.button("🔒 Zablokuj wybór laureatów",use_container_width=True,key=f"awards_lock_{scope_key}"):
            st.session_state.awards_admin_ok=False;rr()

    # Share cards. The Awards graphic intentionally contains only organizer-selected winners.
    selected_rows=[]
    for cat in award_cats:
        sel=selections.get(cat["key"]) or {}
        if sel.get("name"):
            raw_title=str(cat["title"]);plain_title=raw_title.split(" ",1)[1] if " " in raw_title else raw_title
            selected_rows.append({"title":plain_title,"name":sel["name"]})
    st.divider();st.markdown("### 🖼️ Grafiki sezonu")
    c1,c2=st.columns(2)
    highlights=[]
    if overview.get("top_player"):highlights.append({"label":"Lider kandydatów do Gracza Sezonu","value":overview.get("top_player")})
    if overview.get("top_team"):highlights.append({"label":"Najwyżej sklasyfikowana drużyna","value":overview.get("top_team")})
    match_cat=next((c for c in cats if c.get("key")=="match_year"),None)
    if match_cat and match_cat.get("candidates"):highlights.append({"label":"Mecz Sezonu — lider kandydatów","value":match_cat["candidates"][0].get("name")})
    with c1:
        year_png=generate_year_summary_png(year,overview,highlights)
        st.download_button("⬇️ FIFA Night — Sezon w liczbach (PNG)",data=year_png,file_name=f"fifa-night-sezon-{season_no}-w-liczbach.png",mime="image/png",use_container_width=True,key=f"year_png_{scope_key}")
    with c2:
        awards_png=generate_awards_png(year,selected_rows)
        st.download_button("⬇️ FIFA Night Awards — laureaci (PNG)",data=awards_png,file_name=f"fifa-night-awards-sezon-{season_no}.png",mime="image/png",use_container_width=True,key=f"awards_png_{scope_key}")
        if not selected_rows:st.caption("Grafika Awards będzie uzupełniać się dopiero po wyborze laureatów przez organizatora.")



def render_tournament_archive(readonly:bool=True,selected_tid:str|None=None,widget_prefix:str=""):
    if not readonly and controller_access() and not selected_tid:
        if st.button('🔎 Sprawdź spójność Events',key='history_events_integrity'):
            report=db.events_integrity_report()
            st.write(f"Mecze: {report['matches_checked']} · bez Events: {report['without_events']} · do sprawdzenia: {len(report['issues'])}")
            if report['issues']:st.dataframe(pd.DataFrame(report['issues']),hide_index=True,use_container_width=True)
            if report['known_name_variants']:st.dataframe(pd.DataFrame(report['known_name_variants']),hide_index=True,use_container_width=True)
    st.subheader("🗂️ Historia turniejów")
    if selected_tid:
        row=db.archived_tournament(selected_tid)
        rows=[row] if row and not int(row.get("is_test") or 0) else []
    else:
        show_tests=st.checkbox("Pokaż także turnieje testowe",value=False,key=f"archive_tests_{int(readonly)}")
        rows=db.completed_tournaments(include_tests=show_tests,limit=300)
    if not rows:
        st.info("Nie ma jeszcze zapisanych rozgrywek do pokazania.")
        return
    by_id={str(x["id"]):x for x in rows}
    def label(tid):
        r=by_id[str(tid)];fmt=str(r.get("format_key") or "");unfinished=str(r.get("status") or "")=="abandoned"
        when=fmt_history_datetime(r.get("completed_at") or r.get("created_at"));day=when.split(" ",1)[0]
        if int(r.get("is_test") or 0):prefix="🧪 TEST"
        elif fmt=="duel1v1":prefix="⚔️ DWUMECZ" if r.get("two_leg") else "⚔️ 1 VS 1"
        elif unfinished:prefix=f"⚠️ FIFA Night #{r.get('official_no') or '—'} • NIEDOKOŃCZONY"
        else:prefix=f"🏆 FIFA Night #{r.get('official_no') or '—'}"
        champ=("bez mistrza" if unfinished else (r.get("champion_name") or "—"))
        return f"{prefix} • {day} • {FORMAT_LABELS.get(fmt,fmt)} • {champ}"
    ids=[str(x["id"]) for x in rows]
    selected=selected_tid or st.selectbox("Wybierz turniej",ids,format_func=label,key=f"archive_select_{int(readonly)}")
    if not selected:return
    row=by_id[selected];b=db.bundle(selected);t=b.get("tournament") or row;meta=b.get("meta") or {};fmt=str(meta.get("format_key") or row.get("format_key") or "")
    unfinished=str(t.get("status") or row.get("status") or "")=="abandoned"
    when=fmt_history_datetime(t.get("completed_at") or t.get("created_at"))
    if int(t.get("is_test") or 0):badge="🧪 TURNIEJ TESTOWY"
    elif fmt=="duel1v1":badge="⚔️ DWUMECZ" if row.get("two_leg") else "⚔️ 1 VS 1"
    elif unfinished:badge=f"⚠️ FIFA NIGHT #{row.get('official_no') or '—'} • NIEDOKOŃCZONY"
    else:badge=f"🏆 FIFA NIGHT #{row.get('official_no') or '—'}"
    st.markdown(f"### {badge}")
    st.caption(f"{when} • {FORMAT_LABELS.get(fmt,fmt)} • {int(row.get('player_count') or len(b.get('players') or []))} graczy")
    matches=b.get("matches") or [];played=sum(1 for m in matches if m.get("home_score") is not None);skipped=sum(1 for m in matches if str(m.get("match_status") or "pending")=="skipped")
    if unfinished:
        st.warning(f"Turniej zakończono przed końcem. Rozegrano **{played}** z {len(matches)} zaplanowanych meczów"+(f" • pominięto {skipped}" if skipped else "")+". Rozegrane wyniki i strzelcy pozostają w oficjalnych statystykach oraz danych do Awards. Ten turniej nie ma mistrza, podium, tytułu ani rozliczenia.")
    else:
        summary=db.tournament_summary(selected)
        champ=summary.get("champion") or row.get("champion_name") or "—"
        if fmt=="duel1v1":
            st.success(f"⚔️ **Zwycięzca: {champ}**")
            if (meta.get("extra") or {}).get("two_leg"):render_duel_aggregate(matches)
        else:
            c1,c2,c3=st.columns(3);c1.success(f"🏆 **1. {champ}**");c2.info(f"🥈 **2. {summary.get('runner_up') or '—'}**")
            third=summary.get("third_place") or {};third_places=summary.get("third_places") or ([third] if third else [])
            c3.info("🥉 **3. " + (" / ".join(x.get("name") or "—" for x in third_places) if third_places else "—") + "**")
    players=b.get("players") or []
    if players:
        st.markdown("#### 👥 Uczestnicy")
        st.caption(" • ".join(f"{p.get('name','?')} — {p.get('team') or '—'}" for p in players))
    scorers=db.tournament_live_scorers(selected,5)
    if scorers:
        st.markdown("#### ⚽ Strzelcy turnieju")
        st.caption(" • ".join(f"{x.get('name')} — {x.get('goals')}" for x in scorers))
    st.divider();render_schedule(t,widget_prefix=widget_prefix,allow_event_edit=not readonly)

    if not readonly:
        st.divider()
        is_duel=(fmt=="duel1v1")
        title="🗑️ Usuń ten mecz 1 VS 1" if is_duel else "🗑️ Usuń cały turniej z Historii"
        confirm_text="USUŃ MECZ" if is_duel else "USUŃ TURNIEJ"
        with st.expander(title,expanded=False):
            if is_duel:
                st.warning("Usunięcie skasuje wynik, strzelców, minuty, kartki i pozostałe zdarzenia tego 1 VS 1 ze statystyk oraz Historii.")
            else:
                st.warning("Usunięcie skasuje cały wybrany turniej wraz ze wszystkimi jego meczami, strzelcami i zdarzeniami. Pojedynczego meczu ze środka zamkniętego turnieju nie usuwamy, żeby nie uszkodzić drabinki i końcowego wyniku turnieju.")
            with st.form(f"archive_delete_{selected}"):
                pwd=st.text_input("Hasło administratora",type="password",key=f"archive_delete_pwd_{selected}")
                confirm=st.text_input(f"Wpisz {confirm_text}",key=f"archive_delete_confirm_{selected}")
                go=st.form_submit_button(title.upper(),use_container_width=True)
            if go:
                if not admin_ok(pwd): st.error("Nieprawidłowe hasło.")
                elif confirm.strip()!=confirm_text: st.error(f"Wpisz dokładnie: {confirm_text}")
                else:
                    try:
                        db.delete_archived_tournament(selected)
                        tournament_summary_png_cached.clear();official_player_names_cached.clear()
                        st.success("Mecz został usunięty z Historii." if is_duel else "Turniej został usunięty z Historii.")
                        rr()
                    except ValueError as e: st.error(str(e))


def render_gala_mode(readonly: bool = False):
    year=datetime.now().year
    status=db.awards_gala_status(year)
    st.markdown("<style>.block-container{max-width:1500px!important;padding-top:.55rem!important}</style>",unsafe_allow_html=True)
    render_awards_gala_tv(status,fifa_night_api_url(),year)
    if status.get("test_mode") and controller_access() and not readonly:
        with st.expander("🧪 Sterowanie testowe gali",expanded=False):
            st.caption("Tylko na czas budowy modułu. Docelowo galą steruje wyłącznie telefon, a zakładka pojawi się dopiero po kompletnym wyborze laureatów.")
            st.caption(f"Gotowość: {int(status.get('selected_count') or 0)}/{int(status.get('required_count') or 18)} laureatów.")
            missing=status.get("missing_selection_details") or []
            unavailable=status.get("unavailable") or []
            if missing:st.warning("Brak wyboru: " + " • ".join(str(x.get('label') or x.get('key')) for x in missing))
            if unavailable:st.warning("Brak kandydatów — w próbie kategorie zostaną pominięte: " + " • ".join(str(x.get('label') or x.get('key')) for x in unavailable))
            if status["status"]=="idle" and st.button("▶ WRAPPED NA TV",key=f"wrapped_{year}"):
                try:db.start_awards_wrapped(year,db.current_awards_season()["season_no"]);rr()
                except ValueError as e:st.error(str(e))
            c1,c2,c3=st.columns(3)
            with c1:
                if st.button("▶️ START / OD NOWA",use_container_width=True,key=f"gala_test_start_{year}"):
                    try:db.start_awards_gala(year);rr()
                    except ValueError as e:st.error(str(e))
            with c2:
                if st.button("⏭️ NASTĘPNA",use_container_width=True,key=f"gala_test_next_{year}"):
                    try:db.advance_awards_gala(year);rr()
                    except ValueError as e:st.error(str(e))
            with c3:
                if st.button("↻ POWTÓRZ",use_container_width=True,key=f"gala_test_replay_{year}",disabled=not bool(status.get("can_replay"))):
                    try:db.replay_awards_gala_category(year);rr()
                    except ValueError as e:st.error(str(e))
            if st.button("🧹 RESET GALI",use_container_width=True,key=f"gala_test_reset_{year}"):
                db.reset_awards_gala(year);rr()
    elif not status.get("available"):
        st.info("Gala pojawi się tutaj po wybraniu laureatów wszystkich kategorii.")


def render_public_start():
    render_start(public_mode=True)


def render_tv_special_event(tid:str,b:dict) -> bool:
    """Read-only TV rendering for special draws triggered from the phone."""
    fmt=(b.get("meta") or {}).get("format_key")
    if fmt=="double7":
        state=db.double7_combined_draw_state(tid)
        if state and not state.get("ack"):
            if state.get("selected"):
                render_double7_combined_draw(state.get("pairs",[]),state.get("candidates",[]),state.get("selected_lucky"))
            else:
                st.markdown("### 🎱 Losowanie Double Elimination")
                st.info("📱 Telefon steruje losowaniem. Czekam na odkrycie drabinki…")
            return True
    if fmt=="double8":
        state=db.double_wb_draw_state(tid)
        if state and not state.get("ack"):
            if state.get("selected"):
                render_double_wb_pairing_draw(fmt,state.get("pairs",[]))
            else:
                st.markdown("### 🎱 Losowanie par Winners Bracket")
                st.info("📱 Telefon steruje losowaniem. Czekam na pary…")
            return True
    if fmt=="double5":
        state=db.double5_draw_state(tid)
        if state and not state.get("ack"):
            if state.get("selected"):
                render_double5_mid_draw(state.get("player_name","?"),state.get("candidates",[]),state.get("selected"))
            else:
                st.markdown("### 🎱 Losowanie przeciwnika")
                st.info("📱 Telefon steruje losowaniem. Czekam na wynik…")
            return True
    if fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf"):
        state=db.group_playoff_reveal_state(tid)
        if state:
            render_playoff_reveal(fmt,state.get("pairs",[]),state.get("direct",[]))
            return True
    state=db.big_visible_draw_state(tid)
    if state:
        if state.get("draw_mode")=="tiebreak":
            if state.get("selected"):
                render_tiebreak_draw(state)
            else:
                st.markdown("### 🎲 Losowanie rozstrzygające")
                st.info("📱 Wszystkie kryteria są identyczne. Uruchom losowanie rozstrzygające z telefonu/controllera.")
        elif state.get("selected"):
            render_visible_pair_draw(state)
        else:
            st.markdown("### 🎲 Losowanie drabinki")
            st.info("📱 Losowanie jest gotowe. Uruchom je przyciskiem LOSUJ na telefonie/controllerze.")
        return True
    # Short replay buffer: a phone can acknowledge the draw immediately after its
    # animation, but TV must still finish showing the exact same public result.
    try:
        feed=db.tv_feed(tid,limit=12)
        for ev in reversed(feed.get("events") or []):
            if ev.get("kind")!="special_draw": continue
            p=ev.get("payload") or {}
            if p.get("is_random_draw") is False or not p.get("pairs"): continue
            raw=str(ev.get("created_at") or "").replace("Z","+00:00")
            dt=datetime.fromisoformat(raw)
            if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
            age=(datetime.now(timezone.utc)-dt.astimezone(timezone.utc)).total_seconds()
            ttl=max(9.0,5.0+4.5*len(p.get("pairs") or []))
            if 0 <= age <= ttl:
                render_visible_pair_draw(p,title="Losowanie drabinki")
                return True
            break
    except Exception:
        pass
    return False


@st.fragment(run_every="5s")
def _render_tv_live_fragment(tid:str):
    _render_tv_screen_content(tid,"📺 LIVE")

@st.fragment(run_every="30s")
def _render_tv_auto_fragment(tid:str):
    _render_tv_screen_content(tid,"🔄 AUTO")

def render_tv_screen(tid:str):
    fresh=db.current_tournament()
    if not fresh or str(fresh.get("id"))!=str(tid):
        st.info("Brak aktywnego turnieju.")
        return
    b=db.bundle(tid);fmt=b["meta"]["format_key"]
    if fmt=="duel1v1":
        _render_tv_live_fragment(tid)
        return
    tv_mode=st.segmented_control(
        "Tryb TV",["📺 LIVE","🔄 AUTO"],default="📺 LIVE",
        key=f"tv_display_mode_{tid}",label_visibility="collapsed"
    ) or "📺 LIVE"
    prev_key=f"_tv_display_prev_{tid}"
    start_key=f"_tv_auto_started_{tid}"
    if tv_mode=="🔄 AUTO" and st.session_state.get(prev_key)!="🔄 AUTO":
        st.session_state[start_key]=time.time()
    st.session_state[prev_key]=tv_mode
    if tv_mode=="🔄 AUTO":
        _render_tv_auto_fragment(tid)
    else:
        _render_tv_live_fragment(tid)

def _render_tv_screen_content(tid:str,tv_mode:str):
    fresh=db.current_tournament()
    if not fresh or str(fresh.get("id"))!=str(tid):
        st.info("Brak aktywnego turnieju.")
        return
    b=db.bundle(tid);t=b["tournament"];meta=b["meta"];fmt=meta["format_key"];extra=meta.get("extra") or {}
    status="🧪 TEST" if int(t.get("is_test") or 0) else "🏆 OFICJALNY"
    st.markdown(f"<div style='text-align:center;margin:.2rem 0 .7rem'><span class='status-chip'>{status}</span></div>",unsafe_allow_html=True)
    auto_slide=0
    if tv_mode=="🔄 AUTO":
        started=float(st.session_state.get(f"_tv_auto_started_{tid}") or time.time())
        labels=["🎮 TERAZ / NASTĘPNY","🗺️ SYTUACJA TURNIEJU","⚽ WYNIKI I STRZELCY","📊 FIFA NIGHT NA ŻYWO"]
        if fmt!="duel1v1":labels.append("📈 SZANSE NA TYTUŁ")
        auto_slide=int(max(0,time.time()-started)//30)%len(labels)
        st.caption(f"🔄 TV AUTO • {labels[auto_slide]} • zmiana co około 30 s")
    if t.get("status")=="completed":
        summary=db.tournament_summary(tid);champ=summary.get("champion") or "—"
        label="ZWYCIĘZCA 1 VS 1" if fmt=="duel1v1" else "MISTRZ FIFA NIGHT"
        icon="⚔️" if fmt=="duel1v1" else "🏆"
        st.markdown(f"<div class='winner'><div class='match-no'>{label}</div><div style='font-size:3rem'>{icon}</div><div class='player-big'>{esc(champ)}</div></div>",unsafe_allow_html=True)
        if extra.get("two_leg"):render_duel_aggregate(b.get("matches") or [])
        if fmt!="duel1v1":
            runner=summary.get("runner_up") or "—"
            c1,c2=st.columns(2);c1.success(f"🏆 **{champ}**");c2.info(f"🥈 **{runner}**")
        st.caption("TV odświeża się automatycznie. Sterowanie z telefonu.")
        return
    if str(t.get("phase") or "") in SETUP_PHASES:
        render_synced_setup_tv(tid,MOBILE_API_PUBLIC_URL,compact=True)
        return
    if render_tv_special_event(tid,b):
        st.caption("📺 TV SYNC • losowanie uruchomione z telefonu")
        return
    cur=db.current_match_from(b.get("matches") or [],extra)
    schedule=db.live_schedule_from(b.get("matches") or [],extra)
    ready=[m for m in schedule if m.get("home_player_id") and m.get("away_player_id") and m.get("home_score") is None and str(m.get("match_status") or "pending")!="skipped"]
    absence_targets=_absence_targets_for_schedule(tid,schedule)

    tables=db.standings(tid)
    insights=live_analysis(db,b,cur,tables)
    if tv_mode=="🔄 AUTO" and auto_slide==4:
        st.markdown("### Szanse na finał i tytuł")
        if cur:
            render_forecast(insights.get("forecast"))
            render_scenarios(insights.get("scenarios"))
        else:
            st.caption("Czekamy na parę kolejnego meczu.")
        return
    if tv_mode=="🔄 AUTO" and auto_slide==1:
        st.markdown("### 🗺️ Sytuacja turnieju")
        if fmt in BRACKET_FORMATS:
            cur_no=int(cur.get("match_no")) if cur else None
            render_de_bracket(t,b,fmt,cur_no)
        else:
            if tables:
                render_standings_block(tables)
            else:
                st.info("Tabela pojawi się po rozegraniu pierwszych spotkań.")
        return

    if tv_mode=="🔄 AUTO" and auto_slide==2:
        st.markdown("### ⚽ Wyniki i strzelcy")
        played=[m for m in schedule if m.get("home_score") is not None]
        if played:
            st.markdown("#### 🕘 Ostatnie wyniki")
            for m in played[-4:]:
                st.markdown(
                    f'<div class="mini-card"><span class="match-no">MECZ {int(m.get("display_match_no") or m.get("match_no") or 0)} • {esc(stage_name(m))}</span><br>'
                    f'<b>{esc(m.get("home_name"))} — {esc(m.get("away_name"))}</b>'
                    f'<span style="float:right" class="scoreline">{esc(("PODDANIE • "+result_text(m)) if str(m.get("match_status") or "") == "forfeit" else result_text(m))}</span></div>',
                    unsafe_allow_html=True
                )
        else:
            st.caption("Nie ma jeszcze rozegranych spotkań.")
        scorers=db.tournament_live_scorers(tid,5)
        if scorers:
            st.markdown("#### 🥇 Strzelcy tego FIFA Night")
            for idx,x in enumerate(scorers,1):
                st.markdown(f"**{idx}. {esc(x.get('name'))}** — {int(x.get('goals') or 0)}")
        else:
            st.caption("Strzelcy pojawią się po zapisaniu pierwszych bramek.")
        return

    if tv_mode=="🔄 AUTO" and auto_slide==3:
        live=db.tournament_live_dashboard(tid)
        st.markdown("### 📊 FIFA Night na żywo")
        c1,c2,c3=st.columns(3)
        c1.metric("🎮 Rozegrane mecze",int(live.get("matches_played") or 0))
        c2.metric("⚽ Gole",int(live.get("goals") or 0))
        c3.metric("📈 Gole / mecz",f"{float(live.get('goals_per_match') or 0):.2f}")
        st.divider()
        c1,c2,c3=st.columns(3)
        c1.metric("🎯 Karne w meczu",int(live.get("penalties_awarded") or 0))
        c2.metric("🟨 Żółte kartki",int(live.get("yellow_cards") or 0))
        c3.metric("🟥 Czerwone kartki",int(live.get("red_cards") or 0))
        c1,c2,c3=st.columns(3)
        c1.metric("↩️ Samobóje",int(live.get("own_goals") or 0))
        c2.metric("➕ Gole w dogrywce",int(live.get("extra_time_goals") or 0))
        c3.metric("📸 Szczegółowo śledzone",f"{int(live.get('detailed_matches') or 0)}/{int(live.get('matches_played') or 0)}")
        high=live.get("highest_scoring_match") or {}
        if high:
            st.markdown(
                f'<div class="mini-card"><span class="match-no">🔥 NAJWIĘCEJ GOLI W MECZU • {int(high.get("goals") or 0)} GOLI</span><br>'
                f'<b>{esc(high.get("home_name"))} — {esc(high.get("away_name"))}</b>'
                f'<span style="float:right" class="scoreline">{int(high.get("home_score") or 0)}:{int(high.get("away_score") or 0)}</span></div>',
                unsafe_allow_html=True
            )
        st.caption("Kartki, karne, samobóje i gole w dogrywce są liczone z zapisanych szczegółowych wydarzeń EA FC. Techniczny gol +1 z finału Double Elimination nie jest liczony jako prawdziwy gol.")
        return

    if not cur:
        st.markdown("### ⏳ Czekamy na kolejny mecz")
        st.caption("Para zostanie ustalona po poprzednim etapie.")
        return
    st.markdown(f"<div style='text-align:center;font-weight:900;color:#22c55e;letter-spacing:.08em;margin-bottom:.35rem'>▶️ TERAZ</div>",unsafe_allow_html=True)
    if not int(t.get("is_test") or 0):
        render_live_milestone_alerts(tid,compact=True)
    display_by_no={int(x.get("match_no") or 0):int(x.get("display_match_no") or x.get("match_no") or 0) for x in schedule}
    cur_display_no=display_by_no.get(int(cur.get("match_no") or 0),int(cur.get("match_no") or 0))
    st.markdown(f'<div class="match-no">MECZ {cur_display_no}/{2 if extra.get('two_leg') else max_matches(fmt)} • {stage_name(cur)}</div>',unsafe_allow_html=True)
    stake_card=_match_stake_card(fmt,cur)
    if stake_card:st.markdown(stake_card,unsafe_allow_html=True)
    st.markdown(f'<div class="match-card"><div style="display:flex;justify-content:space-between;gap:20px;align-items:center;text-align:center"><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:6px">{team_visual_html(cur.get("home_team"),112)}<div class="player-big">{esc(cur["home_name"])}</div><div class="team-small">{esc(cur["home_team"])}</div></div><div style="font-size:1.7rem;font-weight:900;color:#94a3b8">VS</div><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:6px">{team_visual_html(cur.get("away_team"),112)}<div class="player-big">{esc(cur["away_name"])}</div><div class="team-small">{esc(cur["away_team"])}</div></div></div></div>',unsafe_allow_html=True)
    ctx=db.match_context(cur["home_player_id"],cur["away_player_id"])
    render_live_form(ctx,cur)
    render_night_facts(ctx)
    render_scenarios(insights.get("scenarios"))
    render_match_absences(cur,absence_targets,compact=True)
    if not int(t.get("is_test") or 0):render_competition_preview(cur)
    # NEXT and the public M1/M2 timetable use the same iterative scheduler projection.
    # If a KO result can immediately unlock a new playable match, NEXT stays unknown
    # until the score is saved rather than advertising a pairing that may become false.
    nxt=db.visible_next_match_from(b.get("matches") or [],int(cur.get("match_no") or 0),extra)
    if nxt:
        st.markdown("### ⏭️ Następny mecz")
        st.markdown(f'<div class="mini-card"><div style="display:flex;justify-content:space-between;gap:14px;align-items:center;text-align:center"><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px">{team_visual_html(nxt.get("home_team"),64)}<b>{esc(nxt.get("home_name"))}</b><span class="team-small">{esc(nxt.get("home_team"))}</span></div><div style="color:#64748b;font-weight:900">VS</div><div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px">{team_visual_html(nxt.get("away_team"),64)}<b>{esc(nxt.get("away_name"))}</b><span class="team-small">{esc(nxt.get("away_team"))}</span></div></div></div>',unsafe_allow_html=True)
        render_match_absences(nxt,absence_targets,compact=True)
        if not int(t.get("is_test") or 0):render_competition_preview(nxt)
        nxt_no=int(nxt.get("match_no") or 0)
        tail=[m for m in ready if int(m.get("match_no") or 0) not in {int(cur.get("match_no") or 0),nxt_no}]
        if tail:
            st.caption(f"Potem: {tail[0].get('home_name')} vs {tail[0].get('away_name')}")
            render_match_absences(tail[0],absence_targets,compact=True)
    else:
        st.caption("Kolejny mecz po zakończeniu spotkania.")
    if tv_mode!="🔄 AUTO" and insights.get("forecast"):
        st.markdown("### Szanse na finał i tytuł")
        render_forecast(insights["forecast"])
    scorers=db.tournament_live_scorers(tid,3)
    if scorers:
        st.markdown("#### ⚽ Strzelcy tego FIFA Night")
        st.caption(" • ".join(f"{x['name']} — {x['goals']}" for x in scorers))
    if tables:
        st.divider()
        render_standings_block(tables)
    st.caption("📺 LIVE odświeża dane co 5 sekund. W trybie AUTO ekran sam przełącza widoki co około 30 sekund.")

def render_viewer_live(t):
    # During phone-controlled setup the laptop is a TV first, not a navigation page.
    # Skip the large hero/nav chrome so the wheel is visible immediately on a laptop.
    if str(t.get("phase") or "") in SETUP_PHASES:
        st.markdown("<style>.block-container{padding-top:.25rem!important}</style>",unsafe_allow_html=True)
        render_synced_setup_tv(t["id"],MOBILE_API_PUBLIC_URL,compact=True)
        return
    title="1 vs 1" if t.get("format_key")=="duel1v1" else f"{t['player_count']} graczy"
    hero(f"{title} • {FORMAT_LABELS[t['format_key']]}")
    gala_visible=gala_nav_visible()
    if not gala_visible and st.session_state.get("viewer_view")=="🎬 GALA":st.session_state["viewer_view"]="📺 LIVE"
    opts=["📺 LIVE","📅 Terminarz","📊 Statystyki","🏆 AWARDS"]
    if gala_visible:opts.append("🎬 GALA")
    opts.append("⚙️ Ustawienia")
    view=st.segmented_control("Widok",opts,default=opts[0],key="viewer_view",label_visibility="collapsed") or opts[0]
    if view=="📺 LIVE":render_tv_screen(t["id"])
    elif view=="📅 Terminarz":render_schedule(t)
    elif view=="📊 Statystyki":render_stats(t,readonly=True)
    elif view=="🏆 AWARDS":render_awards(readonly=True)
    elif view=="🎬 GALA":render_gala_mode(readonly=True)
    else:render_access_settings()

def reset_controls(t,loc):
    if t.get("status") in ("completed","abandoned"): return
    st.divider()
    is_official=not int(t.get("is_test") or 0)
    is_tournament=str(t.get("format_key") or "")!="duel1v1"
    if is_official and is_tournament:
        with st.expander("⏹️ Zakończ FIFA Night jako niedokończony"):
            st.caption("Użyj tego, gdy oficjalny turniej kończy się wcześniej i nie będziecie do niego wracać. Rozegrane mecze, gole, strzelcy, H2H i dane do Awards zostają w historii. Nie ma mistrza, podium, tytułu ani rozliczenia tego turnieju.")
            with st.form(f"abandon_{loc}_{t['id']}"):
                yes=st.checkbox("Tak, kończymy ten oficjalny FIFA Night bez rozgrywania pozostałych meczów")
                go=st.form_submit_button("⏹️ ZAKOŃCZ JAKO NIEDOKOŃCZONY",use_container_width=True)
            if go:
                if not yes:st.error("Najpierw zaznacz potwierdzenie.")
                else:
                    try:
                        result=db.abandon_tournament(t["id"])
                        official_player_names_cached.clear();tournament_summary_png_cached.clear()
                        st.success(f"FIFA Night zapisany jako niedokończony. Zachowano {result.get('played',0)} rozegranych meczów.")
                        rr()
                    except ValueError as e:st.error(str(e))
    with st.expander("🔄 Reset bieżącego turnieju"):
        st.caption("Reset usuwa cały bieżący turniej razem z rozegranymi wynikami. Do oficjalnego turnieju, którego statystyki chcesz zachować, użyj opcji powyżej.")
        with st.form(f"reset_{loc}_{t['id']}"):
            yes=st.checkbox("Tak, usuń bieżący turniej");go=st.form_submit_button("Usuń i zacznij od nowa",use_container_width=True)
        if go:
            if not yes:st.error("Najpierw zaznacz potwierdzenie.")
            else:db.reset_current(t["id"]);st.session_state.pop("last_spin",None);rr()


def render_live(t,public_test:bool=False):
    title="1 vs 1" if t.get("format_key")=="duel1v1" else f"{t['player_count']} graczy"
    hero(f"{title} • {FORMAT_LABELS[t['format_key']]}")
    st.markdown(f'<span class="status-chip">{"🧪 TEST" if t["is_test"] else "🏆 OFICJALNY"}</span>',unsafe_allow_html=True)
    render_tournament_status_control(t,"live")
    if not int(t.get("is_test") or 0):render_pending_goal_milestones(compact=True)
    gala_visible=gala_nav_visible()
    if not gala_visible and st.session_state.get("view")=="🎬 GALA":st.session_state["view"]="🏠 Ekran główny"
    opts=["🏠 Ekran główny","📺 TV","📅 Terminarz","📊 Statystyki","🏆 AWARDS"]
    if gala_visible:opts.append("🎬 GALA")
    opts.append("⚙️ Ustawienia")
    view=st.segmented_control("Widok",opts,default=opts[0],key="view",label_visibility="collapsed") or opts[0]
    if view=="🏠 Ekran główny":live(t["id"]);reset_controls(t,"live")
    elif view=="📺 TV":render_tv_screen(t["id"])
    elif view=="📅 Terminarz":render_schedule(t,allow_event_edit=controller_access())
    elif view=="📊 Statystyki":render_stats(t,readonly=public_test)
    elif view=="🏆 AWARDS":render_awards(readonly=public_test)
    elif view=="🎬 GALA":render_gala_mode(readonly=public_test)
    else:render_access_settings()


@st.fragment(run_every="2s")
def watch_current_tournament(expected_id:str=""):
    """Reload a passive Streamlit viewer when the phone starts/resets another tournament."""
    fresh=db.current_tournament()
    current_id=str((fresh or {}).get("id") or "")
    if current_id!=str(expected_id or ""):
        st.session_state["viewer_view"]="📺 LIVE"
        st.rerun()


t=db.current_tournament()
# From this version onward every 1 vs 1 is official. If an active duel was
# created by an older hotfix as testowy, normalize only that current event.
if t and t.get("format_key")=="duel1v1" and int(t.get("is_test") or 0):
    db.set_test_mode(t["id"],False)
    t["is_test"]=0
if not controller_access():
    watch_current_tournament(str((t or {}).get("id") or ""))
    if not t:
        render_public_start()
    elif int(t.get("is_test") or 0):
        if t["phase"]=="draft_order":render_draft_order_stage(t)
        elif t["phase"]=="team_draft":render_team_draft(t)
        elif t["phase"]=="team_draw":render_team_draw(t)
        elif t["phase"]=="structure_draw":render_structure(t)
        else:render_live(t,public_test=True)
    else:
        if t.get("format_key")=="duel1v1":
            render_live(t,public_test=True)
        else:
            render_viewer_live(t)
elif not t:render_start()
elif t["phase"]=="draft_order":render_draft_order_stage(t)
elif t["phase"]=="team_draft":render_team_draft(t)
elif t["phase"]=="team_draw":render_team_draw(t)
elif t["phase"]=="structure_draw":render_structure(t)
else:render_live(t)
