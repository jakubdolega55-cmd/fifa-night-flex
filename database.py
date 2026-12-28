from __future__ import annotations
from rivalry import belt_replay, match_preview, competition_rows, duel_outcome
from awards_cache import init_revision, read_awards

from collections import defaultdict
from player_ratings import replay_elo, player_dna, pressure_observations, dna_reference
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import hashlib
from event_validation import _normalize_events_for_save
import os
from pathlib import Path
import random
import re
import sqlite3
import uuid
import unicodedata

import psycopg
from psycopg.rows import dict_row
try:
    from psycopg_pool import ConnectionPool
except ImportError:  # Safe fallback if an old Streamlit build has not installed the pool extra yet.
    ConnectionPool = None
import streamlit as st

from logic import (
    BASE_TEAMS, SIX_TEAMS, SEVEN_TEAMS, EIGHT_TEAMS, FIXED_TEAMS, WILDCARD_TEAM_SUGGESTIONS,
    GAME_VERSIONS, TEAM_MODES, REAL_HELPER_TEAM, FRANCE_BANNED_TEAM, normalize_game_version, normalize_team_mode, effective_team_mode,
    fixed_teams_for_version, wildcard_suggestions_for_version, banned_team_names, real_helper_available, is_wildcard_slot, allowed_teams,
    build_draw, draw_signature, structure_match_preview, group_members, group_table,
    schedule_for_format, shuffled_assignments, weighted_team_assignments, weighted_team_assignments_with_unused, weighted_draft_order, reveal_order_with_previous_finalists, winner_from_result, optimize_opening_order, apply_cross_tournament_bye_priority, apply_de_playin_priority, weighted_bye_choice,
)
from scorer_seeds import SCORER_SEEDS
from summary_validation import clean_summary

DB_API_VERSION = 1804


class MatchAlreadyDecidedError(ValueError):
    """Raised when a result write loses the race to another device/client."""


APP_KEY = "flex"
CURRENT_KEY = "flex_current_tournament"
LAST_COUNT_KEY = "flex_last_player_count"
LAST_STAKE_KEY = "flex_last_stake_pln"
TEAM_MODE_KEY = "flex_team_mode"
FC27_REAL_BANNED_KEY = "flex_fc27_real_banned"
FC27_REAL_PLAYER_HANDICAPS_KEY = "flex_fc27_real_player_handicaps"
AWARDS_SEASON_NO_KEY = "flex_awards_current_season_no"
AWARDS_SEASON_START_KEY = "flex_awards_current_season_started_at"
AWARDS_SEASON_HISTORY_KEY = "flex_awards_season_history_v1"

# One canonical Awards order shared by Streamlit and mobile clients.
# Keep selection flow and public display in the same order so the gala reads
# exactly like the organizer's decision process.
AWARD_PRIORITY_GROUPS = [
    (
        "🥇 ETAP 1/4 — Główne nagrody",
        "Najpierw grube ryby. Tu tabelka już naprawdę zaczyna szczypać.",
        ["player_year", "offensive", "defense", "player_scorers", "clutch"],
    ),
    (
        "🥈 ETAP 2/4 — Charakter, styl i mecz sezonu",
        "Tu zaczyna się kino: comebacki, końcówki, show i mecze, po których ktoś jeszcze godzinę marudzi.",
        ["comeback_king", "late_king", "fair_play", "spectacle", "universal", "match_year"],
    ),
    (
        "🥉 ETAP 3/4 — Rozwój i wyróżnienia sezonu",
        "Tu patrzymy, kto odpalił z formą, kto zrobił progres i kto kąsa liderów po kostkach.",
        ["debut", "progress", "outsider", "rivalry"],
    ),
    (
        "🎖️ ETAP 4/4 — Nagrody specjalne",
        "Na koniec rzeczy specjalne, dziwne i trochę prestiżowe. Czyli klasyczny FIFA Night.",
        ["finance", "team_best", "superscorer"],
    ),
]
AWARD_DISPLAY_ORDER = [key for _, _, keys in AWARD_PRIORITY_GROUPS for key in keys]
CLASSIFICATION_DISPLAY_ORDER = [
    "duel", "wildcards", "regular", "sharpest", "first_goals", "nerve_king",
    "clinical", "possession_king", "dominator", "match_thief", "upset_king", "elo_form", "belt_king",
]
DIRECT_PLAYER_AWARD_KEYS = {
    "player_year", "offensive", "defense", "clutch", "comeback_king", "late_king",
    "fair_play", "spectacle", "universal", "debut", "progress", "outsider", "finance",
}
# Awards that create a nomination for a FIFA Night participant. This is
# deliberately independent from the physical-trophy list: Rywalizacja Sezonu
# still counts as a nomination even though it has no statuette. Team of the
# Year and Superscorer are excluded because their candidates are a club and a
# real footballer, not a FIFA Night participant. Pair awards credit both
# participants of the nominated pair/match.
PLAYER_NOMINATION_KEYS = {
    "player_year", "offensive", "defense", "player_scorers", "clutch",
    "comeback_king", "late_king", "fair_play", "spectacle", "universal",
    "debut", "outsider", "finance", "match_year", "progress", "rivalry",
}
PAIR_PLAYER_AWARD_KEYS = {"match_year", "rivalry"}

def award_nomination_player_ids(category_key: str, candidate: dict) -> list[str]:
    """Map one Award candidate to the FIFA Night participant(s) it nominates."""
    key=str(category_key or "")
    if key not in PLAYER_NOMINATION_KEYS:
        return []
    if key in DIRECT_PLAYER_AWARD_KEYS:
        pid=str(candidate.get("id") or "")
        return [pid] if pid else []
    if key=="player_scorers":
        pid=str(candidate.get("id") or "").split("|",1)[0]
        return [pid] if pid else []
    if key in PAIR_PLAYER_AWARD_KEYS:
        return [str(pid or "") for pid in (candidate.get("participant_ids") or []) if str(pid or "")]
    return []

# Physical trophy engraving labels. These are presentation metadata only: they do
# not affect Award scoring, nominations or winner selection. Categories omitted
# from this mapping have no engraving name in the current trophy table.
AWARD_ENGRAVINGS = {
    "player_year": "Player of the Year",
    "offensive": "Best Offensive",
    "defense": "Best Defensive",
    "player_scorers": "Top Scorer",
    "clutch": "Mr. Clutch",
    "comeback_king": "Never Say Die",
    "late_king": "Last Minute King",
    "fair_play": "Fair Play",
    "spectacle": "Showman of the Year",
    "universal": "All-Rounder of the Year",
    "debut": "Flying Start",
    "outsider": "Best of the Rest",
    "finance": "Financial Shark",
    "match_year": "Match of the Year",
    "progress": "Most Improved Player",
}

def award_trophy_player_ids(category_key: str, candidate: dict) -> list[str]:
    """Map a selected Award candidate to recipients of physical statuettes."""
    key=str(category_key or "")
    if key not in AWARD_ENGRAVINGS:
        return []
    if key in DIRECT_PLAYER_AWARD_KEYS:
        pid=str(candidate.get("id") or "")
        return [pid] if pid else []
    if key=="player_scorers":
        pid=str(candidate.get("id") or "").split("|",1)[0]
        return [pid] if pid else []
    if key=="match_year":
        return [str(pid or "") for pid in (candidate.get("participant_ids") or []) if str(pid or "")]
    return []

PHYSICAL_TROPHY_COUNT = sum(2 if key=="match_year" else 1 for key in AWARD_ENGRAVINGS)

# Gala order is deliberately the reverse of the organizer's winner-selection flow:
# lighter/statistical awards first, Player of the Year as the finale.
GALA_AWARD_ORDER = [
    "superscorer", "team_best", "finance", "debut", "progress", "outsider",
    "rivalry", "fair_play", "universal", "comeback_king", "late_king",
    "spectacle", "match_year", "clutch", "player_scorers", "defense",
    "offensive", "player_year",
]
GALA_OPENING_TEXTS = {
    "superscorer": "Nieważne kto trzymał pada. Ten gość po prostu napierdalał gole.",
    "team_best": "Najbardziej opłacalny los na kole.",
    "finance": "Nie wiadomo, czy grał w FIFĘ, czy inwestował.",
    "debut": "Jedni potrzebowali czasu. Inni od pierwszych meczów zachowywali się, jakby grali tu od lat.",
    "progress": "Na początku sezonu był mięsem armatnim. Potem coś się, kurwa, zmieniło.",
    "outsider": "Bez gabloty pełnej pucharów. Za to z wyjątkowym talentem do wkurwiania faworytów.",
    "rivalry": "Losowanie miało wiele opcji. I jakoś ciągle wybierało ich.",
    "fair_play": "Da się podobno wygrać bez koszenia wszystkiego, co się rusza. Mamy dowody.",
    "universal": "Nie pytał, kim gra. Pytał, z kim.",
    "comeback_king": "Przegrywać też trzeba umieć. Zwłaszcza przez pierwsze 70 minut.",
    "late_king": "Najgorszy moment, żeby przeciwko niemu uwierzyć, że już po meczu.",
    "spectacle": "Defensywa była opcjonalna. Rozrywka obowiązkowa.",
    "match_year": "Były mecze dobre. Były mecze pojebane. A potem był ten.",
    "clutch": "Presja? Dla jednych problem. Dla innych sygnał START.",
    "player_scorers": "Obrońcy rywali znali go już zdecydowanie zbyt dobrze.",
    "defense": "Tu nie było autobusu. Tu był parking wielopoziomowy.",
    "offensive": "Obrona? Jest od tego drugi pad.",
    "player_year": "Cały rok pierdolenia, losowań, karnych, comebacków i pretensji do gry sprowadza się do jednego pytania… Kto był najlepszy?",
}
GALA_PLAYER_YEAR_SECOND_LINE = "Nie za jeden mecz. Nie za jeden turniej. Za cały jebany sezon."
GALA_TIMING = {
    "intro_seconds": 9.0,
    "nominees_seconds": 11.0,
    "nominee_interval_seconds": 2.5,
    "suspense_seconds": 4.5,
    "winner_animation_seconds": 4.0,
}
# During implementation/testing the Gala can be opened before all organizer
# selections exist. In the final deployment set FIFA_GALA_TEST_MODE=0. The same
# readiness check then becomes the gate and the Gala navigation is hidden until
# every required laureate is selected.
GALA_TEST_MODE = str(os.getenv("FIFA_GALA_TEST_MODE", "0")).strip().lower() not in {"0", "false", "no", "off"}
GALA_AWARD_LABELS = {
    "superscorer": "Supersnajper Sezonu", "team_best": "Drużyna Sezonu", "finance": "Rekin Finansowy",
    "debut": "Debiut Sezonu", "progress": "Największy Progres", "outsider": "Najlepszy spoza dominatorów",
    "rivalry": "Rywalizacja Sezonu", "fair_play": "Fair Play", "universal": "Najbardziej Uniwersalny Gracz",
    "comeback_king": "Comeback King", "late_king": "Król Końcówek", "spectacle": "Najbardziej Widowiskowy Gracz",
    "match_year": "Mecz Sezonu", "clutch": "Clutch Player Sezonu", "player_scorers": "Król Strzelców FIFA Night",
    "defense": "Beton Sezonu", "offensive": "Ofensywny Gracz Sezonu", "player_year": "Gracz Sezonu",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _database_url() -> str | None:
    value = os.getenv("DATABASE_URL")
    if value: return value
    try:
        value = st.secrets.get("DATABASE_URL")
        return str(value) if value else None
    except Exception:
        return None


@st.cache_resource(show_spinner=False)
def _postgres_pool(url: str):
    """Keep warm Neon connections between Streamlit reruns.

    The setup/draw screens make several short DB calls. Reusing connections removes
    most of the TLS/connection handshake delay without caching live tournament data.
    """
    if ConnectionPool is None:
        return None
    pool = ConnectionPool(
        conninfo=url,
        min_size=1,
        max_size=4,
        max_idle=300,
        max_lifetime=1800,
        kwargs={
            "row_factory": dict_row,
            "autocommit": False,
            "prepare_threshold": None,
        },
        # Neon/Streamlit may leave an idle TCP socket in the pool after the
        # database or app has slept. Validate a connection on checkout so a
        # stale socket is discarded and replaced before application code sees it.
        check=ConnectionPool.check_connection,
        open=True,
    )
    return pool


class Database:
    def __init__(self) -> None:
        self.url = _database_url()
        self.is_postgres = bool(self.url and self.url.startswith(("postgres://", "postgresql://")))
        if not self.is_postgres:
            d = Path(".local"); d.mkdir(exist_ok=True)
            self.sqlite_path = d / "fifa_night_shared.db"

    @contextmanager
    def connect(self):
        if self.is_postgres:
            # Pool is cached by Streamlit, so ordinary reruns reuse an already-open
            # Neon connection instead of paying for a new handshake every click.
            pool = _postgres_pool(self.url)
            if pool is not None:
                # pool.connection() already applies the normal psycopg
                # transaction behaviour: commit on success, rollback on error,
                # and replacement of broken connections. Do not rollback a
                # broken socket manually: doing so can mask the original error.
                with pool.connection() as conn:
                    yield conn
                return
            # Compatibility fallback: app still works if the pool dependency was not
            # installed yet; it simply uses the old per-call connection behaviour.
            conn = psycopg.connect(self.url, row_factory=dict_row, autocommit=False, prepare_threshold=None)
            try:
                yield conn; conn.commit()
            except Exception:
                conn.rollback(); raise
            finally:
                conn.close()
            return

        conn = sqlite3.connect(self.sqlite_path); conn.row_factory = sqlite3.Row
        try:
            yield conn; conn.commit()
        except Exception:
            conn.rollback(); raise
        finally:
            conn.close()

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.is_postgres else sql

    def _fetchall(self, conn, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in conn.execute(self._sql(sql), params).fetchall()]

    def _fetchone(self, conn, sql: str, params: tuple = ()) -> dict | None:
        r = conn.execute(self._sql(sql), params).fetchone(); return dict(r) if r else None

    def init_schema(self) -> None:
        stmts = [
            """CREATE TABLE IF NOT EXISTS players (id TEXT PRIMARY KEY, name TEXT NOT NULL, normalized_name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS tournaments (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, phase TEXT NOT NULL,
                is_test INTEGER NOT NULL DEFAULT 0, is_current INTEGER NOT NULL DEFAULT 0,
                game_version TEXT NOT NULL DEFAULT 'FC26', groups_revealed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
                completed_at TEXT, champion_player_id TEXT)""",
            """CREATE TABLE IF NOT EXISTS tournament_players (
                tournament_id TEXT NOT NULL, player_id TEXT NOT NULL, team TEXT NOT NULL,
                team_reveal_order INTEGER NOT NULL, team_revealed INTEGER NOT NULL DEFAULT 0,
                group_name TEXT NOT NULL, tie_order INTEGER NOT NULL,
                PRIMARY KEY (tournament_id, player_id))""",
            """CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY, tournament_id TEXT NOT NULL, match_no INTEGER NOT NULL,
                stage TEXT NOT NULL, group_name TEXT, home_player_id TEXT, away_player_id TEXT,
                home_score INTEGER, away_score INTEGER, home_penalties INTEGER, away_penalties INTEGER,
                winner_player_id TEXT, played_at TEXT, UNIQUE (tournament_id, match_no))""",
            """CREATE TABLE IF NOT EXISTS flex_tournament_meta (
                tournament_id TEXT PRIMARY KEY, player_count INTEGER NOT NULL, format_key TEXT NOT NULL,
                team_pool_json TEXT NOT NULL, draw_json TEXT NOT NULL, extra_json TEXT NOT NULL,
                draw_revealed INTEGER NOT NULL DEFAULT 0, redraw_count INTEGER NOT NULL DEFAULT 0)""",
            """CREATE TABLE IF NOT EXISTS flex_match_sources (
                tournament_id TEXT NOT NULL, match_no INTEGER NOT NULL,
                home_source TEXT NOT NULL, away_source TEXT NOT NULL,
                PRIMARY KEY (tournament_id, match_no))""",
            """CREATE TABLE IF NOT EXISTS team_scorers (
                id TEXT PRIMARY KEY, team_name TEXT NOT NULL, normalized_team TEXT NOT NULL,
                scorer_name TEXT NOT NULL, normalized_scorer TEXT NOT NULL, seed_rank INTEGER NOT NULL DEFAULT 999,
                created_at TEXT NOT NULL, UNIQUE (normalized_team, normalized_scorer))""",
            """CREATE TABLE IF NOT EXISTS footballer_rosters (
                id TEXT PRIMARY KEY, game_version TEXT NOT NULL, team_name TEXT NOT NULL, normalized_team TEXT NOT NULL,
                scorer_name TEXT NOT NULL, normalized_scorer TEXT NOT NULL, seed_rank INTEGER NOT NULL DEFAULT 999,
                created_at TEXT NOT NULL, UNIQUE (game_version, normalized_team, normalized_scorer))""",
            """CREATE TABLE IF NOT EXISTS match_scorers (
                id TEXT PRIMARY KEY, tournament_id TEXT NOT NULL, match_no INTEGER NOT NULL, side TEXT NOT NULL,
                team_name TEXT NOT NULL, normalized_team TEXT NOT NULL, scorer_name TEXT NOT NULL,
                normalized_scorer TEXT NOT NULL, goals INTEGER NOT NULL,
                UNIQUE (tournament_id, match_no, side, normalized_scorer))""",
            """CREATE TABLE IF NOT EXISTS footballer_aliases (
                id TEXT PRIMARY KEY, game_version TEXT NOT NULL, team_name TEXT NOT NULL, normalized_team TEXT NOT NULL,
                alias_name TEXT NOT NULL, normalized_alias TEXT NOT NULL, canonical_name TEXT NOT NULL, normalized_canonical TEXT NOT NULL,
                created_at TEXT NOT NULL, UNIQUE (game_version, normalized_team, normalized_alias))""",
            """CREATE TABLE IF NOT EXISTS match_events (
                id TEXT PRIMARY KEY, tournament_id TEXT NOT NULL, match_no INTEGER NOT NULL,
                event_order INTEGER NOT NULL, event_type TEXT NOT NULL,
                minute INTEGER, stoppage INTEGER, minute_label TEXT,
                actor_player_id TEXT, credited_player_id TEXT,
                actor_team_name TEXT, credited_team_name TEXT,
                footballer_name TEXT, normalized_footballer TEXT, related_footballer_name TEXT,
                synthetic_de INTEGER NOT NULL DEFAULT 0, confidence TEXT, source_images_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS match_summary_stats (
                tournament_id TEXT NOT NULL, match_no INTEGER NOT NULL, game_version TEXT NOT NULL,
                parser_version TEXT NOT NULL, stats_json TEXT NOT NULL, confidence_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY (tournament_id, match_no))""",
            """CREATE TABLE IF NOT EXISTS tournament_absences (
                id TEXT PRIMARY KEY, tournament_id TEXT NOT NULL, player_id TEXT NOT NULL,
                footballer_name TEXT NOT NULL, normalized_footballer TEXT NOT NULL, reason TEXT NOT NULL,
                source_match_no INTEGER NOT NULL, served_match_no INTEGER,
                created_at TEXT NOT NULL, served_at TEXT,
                UNIQUE (tournament_id, player_id, normalized_footballer, reason, source_match_no))""",
            """CREATE TABLE IF NOT EXISTS flex_live_events (
                id TEXT PRIMARY KEY, tournament_id TEXT NOT NULL, kind TEXT NOT NULL,
                payload_json TEXT NOT NULL, created_at TEXT NOT NULL)""",
            """CREATE INDEX IF NOT EXISTS idx_flex_live_events_tid_created ON flex_live_events (tournament_id, created_at)""",
            """CREATE INDEX IF NOT EXISTS idx_match_events_tid_no_order ON match_events (tournament_id, match_no, event_order)""",
        ]
        with self.connect() as conn:
            # Serialize migrations across API and Streamlit at startup.
            if self.is_postgres:
                conn.execute("SELECT pg_advisory_xact_lock(1830043)")
            for s in stmts: conn.execute(s)
            self._ensure_match_status_column_conn(conn)
            self._ensure_game_version_column_conn(conn)
            self._seed_scorers_conn(conn)
            self._migrate_double_elim_single_final_conn(conn)
            init_revision(self, conn)

    def _ensure_match_status_column_conn(self, conn) -> None:
        """Add a lightweight terminal status for skipped matches without breaking old databases."""
        if self.is_postgres:
            exists=self._fetchone(conn,
                "SELECT 1 AS ok FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='matches' AND column_name='match_status' LIMIT 1")
            if not exists:
                conn.execute("ALTER TABLE matches ADD COLUMN match_status TEXT NOT NULL DEFAULT 'pending'")
        else:
            cols=[dict(r) for r in conn.execute("PRAGMA table_info(matches)").fetchall()]
            if not any(str(c.get("name"))=="match_status" for c in cols):
                conn.execute("ALTER TABLE matches ADD COLUMN match_status TEXT NOT NULL DEFAULT 'pending'")
        # Backfill old played rows. Pending rows remain pending.
        conn.execute(self._sql("UPDATE matches SET match_status='played' WHERE home_score IS NOT NULL AND COALESCE(match_status,'pending')='pending'"))


    def _ensure_game_version_column_conn(self, conn) -> None:
        """Version every tournament; historical rows are FC26 by migration policy."""
        if self.is_postgres:
            exists=self._fetchone(conn, "SELECT 1 AS ok FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='tournaments' AND column_name='game_version' LIMIT 1")
            if not exists:
                conn.execute("ALTER TABLE tournaments ADD COLUMN game_version TEXT NOT NULL DEFAULT 'FC26'")
        else:
            cols=[dict(r) for r in conn.execute("PRAGMA table_info(tournaments)").fetchall()]
            if not any(str(c.get("name"))=="game_version" for c in cols):
                conn.execute("ALTER TABLE tournaments ADD COLUMN game_version TEXT NOT NULL DEFAULT 'FC26'")
        conn.execute(self._sql("UPDATE tournaments SET game_version='FC26' WHERE game_version IS NULL OR TRIM(game_version)=''"))

    def _migrate_double_elim_single_final_conn(self, conn) -> None:
        """Migruje tylko aktywne stare DE do jednego finału; historii nie zmienia."""
        rows=self._fetchall(conn,"""
            SELECT t.id,m.format_key
            FROM tournaments t JOIN flex_tournament_meta m ON m.tournament_id=t.id
            WHERE t.status='active' AND m.format_key IN ('double5','double7','double8')
        """)
        finals={"double5":8,"double7":12,"double8":14}
        resets={"double5":9,"double7":13,"double8":15}
        for row in rows:
            tid=row["id"]; fmt=row["format_key"]; final_no=finals[fmt]; reset_no=resets[fmt]
            final=self._fetchone(conn,"SELECT * FROM matches WHERE tournament_id=? AND match_no=?",(tid,final_no))
            conn.execute(self._sql("DELETE FROM flex_match_sources WHERE tournament_id=? AND match_no=?"),(tid,reset_no))
            conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=? AND match_no=?"),(tid,reset_no))
            conn.execute(self._sql("DELETE FROM tournament_absences WHERE tournament_id=? AND source_match_no=?"),(tid,reset_no))
            conn.execute(self._sql("UPDATE tournament_absences SET served_match_no=NULL,served_at=NULL WHERE tournament_id=? AND served_match_no=?"),(tid,reset_no))
            conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=? AND match_no=?"),(tid,reset_no)); conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=? AND match_no=?"),(tid,reset_no))
            conn.execute(self._sql("DELETE FROM matches WHERE tournament_id=? AND match_no=?"),(tid,reset_no))
            if final and final.get("winner_player_id"):
                conn.execute(self._sql("UPDATE tournaments SET status='completed',phase='completed',champion_player_id=?,completed_at=COALESCE(completed_at,?) WHERE id=?"),
                             (final["winner_player_id"],final.get("played_at") or now_iso(),tid))

    @staticmethod
    def _norm_scorer_name(value: str) -> str:
        return " ".join(str(value or "").strip().casefold().split())

    def _events_with_derived_second_yellow_reds(self, events: list[dict]) -> list[dict]:
        """Return event rows plus one derived red for a same-match double yellow.

        EA FC 27 can represent a dismissal only as two yellow-card rows. The raw
        rows stay untouched; this helper is used only by counters/milestones so
        the dismissal is counted as one red card without inventing a stored event.
        If a direct red row already exists for the same footballer in that match,
        no extra derived red is added.
        """
        rows=[dict(e) for e in (events or [])]
        yellows: dict[tuple[str,int,str,str], list[int]] = defaultdict(list)
        direct_reds: set[tuple[str,int,str,str]] = set()
        for idx,e in enumerate(rows):
            et=str(e.get("event_type") or "")
            if et not in {"yellow_card","red_card"}:
                continue
            pid=str(e.get("actor_player_id") or "").strip()
            norm=str(e.get("normalized_footballer") or "").strip()
            if not norm:
                norm=self._norm_scorer_name(str(e.get("footballer_name") or ""))
            if not pid or not norm:
                continue
            try: match_no=int(e.get("match_no") or 0)
            except Exception: match_no=0
            key=(str(e.get("tournament_id") or ""),match_no,pid,norm)
            if et=="red_card":
                direct_reds.add(key)
            else:
                yellows[key].append(idx)
        derived_after: dict[int,list[dict]] = defaultdict(list)
        for key,positions in yellows.items():
            if len(positions)<2 or key in direct_reds:
                continue
            second_idx=positions[1]
            derived=dict(rows[second_idx])
            derived["event_type"]="red_card"
            derived["_derived_second_yellow_red"]=1
            derived["id"]=f"derived-second-yellow:{key[0]}:{key[1]}:{key[2]}:{key[3]}"
            derived_after[second_idx].append(derived)
        out=[]
        for idx,e in enumerate(rows):
            out.append(e)
            out.extend(derived_after.get(idx,[]))
        return out

    def _is_helper_team(self, team_name: str) -> bool:
        return self._norm_team_name(team_name)==self._norm_team_name(REAL_HELPER_TEAM)

    def _is_wildcard_team(self, team_name: str, game_version: str = "FC26", team_mode: str | None = None) -> bool:
        team=" ".join(str(team_name or "").strip().split())
        version=normalize_game_version(game_version)
        if not team:
            return False
        if team_mode is None:
            # Historical callers may not know the stored mode. Treat every fixed team
            # available in that EA FC version as non-WC; everything else remains WC.
            fixed={self._norm_team_name(x) for x in fixed_teams_for_version(version,"clubs")}
            if version=="FC26":
                fixed|={self._norm_team_name(x) for x in fixed_teams_for_version(version,"national")}
            if self._is_helper_team(team) and version=="FC26":
                return False
            return self._norm_team_name(team) not in fixed
        mode=effective_team_mode(version,team_mode)
        # Real is a helper only in legacy FC26 club mode. In FC27 it is a normal fixed club.
        if self._is_helper_team(team) and real_helper_available(version,mode):
            return False
        fixed={self._norm_team_name(x) for x in fixed_teams_for_version(version,mode)}
        return self._norm_team_name(team) not in fixed

    @staticmethod
    def _plain_name(value: str) -> str:
        raw=" ".join(str(value or "").strip().casefold().split())
        return "".join(ch for ch in unicodedata.normalize("NFKD",raw) if not unicodedata.combining(ch))

    def _seed_canonical_scorer_name(self, team_name: str, raw_name: str) -> str | None:
        """Resolve common EA/manual abbreviations against the curated scorer seed.

        This deliberately uses only an unambiguous match inside one club, so e.g.
        ``B. Saka`` -> ``Bukayo Saka`` and ``H. Kane`` -> ``Harry Kane`` while
        ambiguous initials are left untouched.
        """
        team_norm=self._norm_team_name(team_name)
        seed_names=[]
        for seed_team,names in SCORER_SEEDS.items():
            if self._norm_team_name(seed_team)==team_norm:
                seed_names=list(names);break
        raw=" ".join(str(raw_name or "").strip().split())
        if not raw or not seed_names:return None
        nr=self._norm_scorer_name(raw)
        exact=[n for n in seed_names if self._norm_scorer_name(n)==nr]
        if len(exact)==1:return exact[0]
        parts=[x for x in self._plain_name(raw).replace(".","").split() if x]
        if not parts:return None
        surname=parts[-1]; first=parts[0]
        candidates=[]
        for n in seed_names:
            nparts=[x for x in self._plain_name(n).replace(".","").split() if x]
            if not nparts:continue
            if nparts[-1]!=surname:continue
            if len(parts)==1 or nparts[0].startswith(first[:1]):candidates.append(n)
        return candidates[0] if len(candidates)==1 else None

    def remember_footballer_alias(self, game_version: str, team_name: str, alias_name: str, canonical_name: str) -> None:
        version=normalize_game_version(game_version); team=" ".join(str(team_name or "").strip().split())
        alias=" ".join(str(alias_name or "").strip().split()); canonical=" ".join(str(canonical_name or "").strip().split())
        if not team or not alias or not canonical:return
        nt=self._norm_team_name(team); na=self._norm_scorer_name(alias); nc=self._norm_scorer_name(canonical)
        with self.connect() as conn:
            conn.execute(self._sql("""INSERT INTO footballer_aliases
                (id,game_version,team_name,normalized_team,alias_name,normalized_alias,canonical_name,normalized_canonical,created_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(game_version,normalized_team,normalized_alias) DO UPDATE SET
                canonical_name=excluded.canonical_name,normalized_canonical=excluded.normalized_canonical,team_name=excluded.team_name"""),
                (str(uuid.uuid4()),version,team,nt,alias,na,canonical,nc,now_iso()))

    def learn_saved_event_names(self, game_version: str, team_name: str, event: dict) -> None:
        """Learn explicit corrections and accepted unambiguous aliases only after saving.

        Keep the original OCR name and team, and never train a different team if
        the operator moved the event. An observed name without a known canonical
        counterpart remains an observation, not an invented full name.
        """
        if str(event.get("event_type") or "") not in {"normal_goal","penalty_goal","own_goal","penalty_miss","yellow_card","red_card","injury","substitution"}:return
        for name_key,res_key in (("footballer_name","footballer_resolution"),("related_footballer_name","related_footballer_resolution")):
            res=event.get(res_key) if isinstance(event.get(res_key),dict) else {}
            source_team=str(res.get("team") or "").strip()
            if source_team and self._norm_team_name(source_team)!=self._norm_team_name(team_name):continue
            alias=str(res.get("raw") or "").strip(); canonical=str(event.get(name_key) or "").strip()
            if not alias or not canonical:continue
            # Explicit confirmation of an uncertain name also avoids asking again.
            # Never persist an unconfirmed self-alias from a mere observed name.
            confirmed=(name_key=="footballer_name" and bool(event.get("footballer_confirmed")))
            if self._norm_scorer_name(alias)!=self._norm_scorer_name(canonical) or (confirmed and res.get("status") in {"unresolved","ambiguous","observed"}):
                self.remember_footballer_alias(game_version,team_name,alias,canonical)

    def resolve_footballer_name(self, game_version: str, team_name: str, raw_name: str) -> dict:
        """Resolve EA abbreviations such as ``J. Neves`` against the local team roster.

        A remembered alias wins. Otherwise only unambiguous local matches are auto-applied;
        ambiguous names are returned as candidates so the UI can ask instead of guessing.
        Historical roster entries intentionally remain candidates after transfers.
        """
        version=normalize_game_version(game_version); team=" ".join(str(team_name or "").strip().split())
        raw=" ".join(str(raw_name or "").strip().split())
        if not raw or not team:return {"raw":raw,"name":raw,"status":"empty","candidates":[]}
        nt=self._norm_team_name(team); nr=self._norm_scorer_name(raw)
        with self.connect() as conn:
            remembered=self._fetchone(conn,"""SELECT canonical_name FROM footballer_aliases
                WHERE game_version=? AND normalized_team=? AND normalized_alias=?""",(version,nt,nr))
            if remembered:
                name=str(remembered.get("canonical_name") or raw)
                return {"raw":raw,"name":name,"status":"remembered","candidates":[name]}
            rows=self._fetchall(conn,"SELECT scorer_name FROM footballer_rosters WHERE game_version=? AND normalized_team=? ORDER BY seed_rank,scorer_name",(version,nt))
            if not rows:
                # Legacy/manual scorer lists predate game-version support. Keep them as a
                # historical fallback when no version-specific roster exists for the club.
                rows=self._fetchall(conn,"SELECT scorer_name FROM team_scorers WHERE normalized_team=? ORDER BY seed_rank,scorer_name",(nt,))
        return self._resolve_footballer_candidates(raw, rows)

    def _resolve_footballer_candidates(self, raw: str, rows: list[dict]) -> dict:
        """Same matching rules for live lookups and bulk historical computations."""
        nr=self._norm_scorer_name(raw)
        names=[];seen=set()
        for r in rows:
            n=" ".join(str(r.get("scorer_name") or "").strip().split()); key=self._norm_scorer_name(n)
            if n and key not in seen:seen.add(key);names.append(n)
        exact=[n for n in names if self._norm_scorer_name(n)==nr]
        if exact:return {"raw":raw,"name":exact[0],"status":"exact","candidates":exact[:5]}
        plain=self._plain_name(raw).replace(".","")
        parts=[x for x in plain.split() if x]
        candidates=[]
        if parts:
            surname=parts[-1]; first=parts[0]
            for n in names:
                nparts=[x for x in self._plain_name(n).replace(".","").split() if x]
                if not nparts:continue
                same_surname=(nparts[-1]==surname)
                first_ok=(len(parts)==1 or nparts[0].startswith(first[:1]))
                if same_surname and first_ok:candidates.append(n)
        # Also accept a unique prefix/surname containment for OCR forms such as "J Neves".
        if not candidates and len(parts)>=2:
            for n in names:
                pn=self._plain_name(n)
                if surname in pn and pn.startswith(first[:1]):candidates.append(n)
        candidates=list(dict.fromkeys(candidates))[:8]
        if len(candidates)==1:
            canonical=candidates[0]
            return {"raw":raw,"name":canonical,"status":"auto","candidates":candidates}
        if len(candidates)>1:return {"raw":raw,"name":raw,"status":"ambiguous","candidates":candidates}
        return {"raw":raw,"name":raw,"status":"unresolved","candidates":[]}

    def _seed_scorers_conn(self, conn) -> None:
        # Two bulk reads instead of one database round trip per seed; keep
        # existing user-defined rows and ranks intact. Unique keys arbitrate
        # simultaneous starts of API and Streamlit.
        existing={(r['normalized_team'],r['normalized_scorer']) for r in self._fetchall(conn,"SELECT normalized_team,normalized_scorer FROM team_scorers")}
        roster_existing={(r['game_version'],r['normalized_team'],r['normalized_scorer']) for r in self._fetchall(conn,"SELECT game_version,normalized_team,normalized_scorer FROM footballer_rosters")}
        for team, names in SCORER_SEEDS.items():
            nt=self._norm_team_name(team)
            for rank,name in enumerate(names,1):
                clean=" ".join(str(name or "").strip().split())
                if not clean: continue
                ns=self._norm_scorer_name(clean)
                if (nt,ns) in existing: continue
                conn.execute(self._sql("INSERT INTO team_scorers (id,team_name,normalized_team,scorer_name,normalized_scorer,seed_rank,created_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(normalized_team,normalized_scorer) DO NOTHING"),
                             (str(uuid.uuid4()),team,nt,clean,ns,rank,now_iso()))
                existing.add((nt,ns))
        # Real uses the same scorer seed in both versions: helper-only in FC26, normal wheel club in FC27.
        # Keep a version-aware local roster so abbreviations resolve in the correct EA FC context.
        real_names=SCORER_SEEDS.get(REAL_HELPER_TEAM,[])
        nt=self._norm_team_name(REAL_HELPER_TEAM)
        for version in GAME_VERSIONS:
            for rank,name in enumerate(real_names,1):
                clean=" ".join(str(name or "").strip().split())
                if not clean:continue
                ns=self._norm_scorer_name(clean)
                if (version,nt,ns) in roster_existing:continue
                conn.execute(self._sql("INSERT INTO footballer_rosters (id,game_version,team_name,normalized_team,scorer_name,normalized_scorer,seed_rank,created_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(game_version,normalized_team,normalized_scorer) DO NOTHING"),
                             (str(uuid.uuid4()),version,REAL_HELPER_TEAM,nt,clean,ns,rank,now_iso()))
                roster_existing.add((version,nt,ns))

    def wildcard_team_suggestions(self, game_version: str = "FC26", team_mode: str = "clubs", fc27_real_banned: bool | None = None) -> list[str]:
        version=normalize_game_version(game_version); mode=effective_team_mode(version,team_mode)
        if fc27_real_banned is None:
            fc27_real_banned=self.fc27_real_banned_setting() if version=="FC27" and mode=="clubs" else False
        fixed={self._norm_team_name(x) for x in fixed_teams_for_version(version,mode,bool(fc27_real_banned))}
        banned={self._norm_team_name(x) for x in banned_team_names(version,mode,bool(fc27_real_banned))}
        history=[]
        # Historical free-text choices remain useful only for legacy FC26 club mode.
        # FC27 and national mode use the explicit ranked pools approved for the wheel/WC UI.
        if mode=="clubs" and version=="FC26":
            with self.connect() as conn:
                rows=self._fetchall(conn,"SELECT team,COUNT(*) AS c FROM tournament_players WHERE team<>'' GROUP BY team ORDER BY c DESC,team")
            history=[r["team"] for r in rows]
        out=[]; seen=set()
        for name in wildcard_suggestions_for_version(version,mode,bool(fc27_real_banned))+history:
            clean=" ".join(str(name or "").strip().split()); norm=self._norm_team_name(clean)
            if not clean or is_wildcard_slot(clean) or norm in fixed or norm in banned or norm in seen: continue
            # Do not surface legacy helper Real as a WC suggestion in FC26.
            if real_helper_available(version,mode) and self._is_helper_team(clean): continue
            seen.add(norm); out.append(clean)
        return out

    def _validate_wildcard_team_conn(self, conn, tid: str, team: str, player_id: str | None = None) -> str:
        clean=" ".join(str(team or "").strip().split())
        if not clean: raise ValueError("Wpisz drużynę dla Wild Card.")
        norm=self._norm_team_name(clean)
        trow=self._fetchone(conn,"SELECT game_version FROM tournaments WHERE id=?",(tid,)) or {}
        meta,extra=self._meta_extra_conn(conn,tid)
        version=normalize_game_version(trow.get("game_version")); mode=effective_team_mode(version,extra.get("team_mode") or "clubs")
        real_banned=bool(extra.get("fc27_real_banned")) if version=="FC27" and mode=="clubs" else False
        banned={self._norm_team_name(x) for x in banned_team_names(version,mode,real_banned)}
        if norm in banned:
            banned_label=FRANCE_BANNED_TEAM if mode=="national" else REAL_HELPER_TEAM
            raise ValueError(f"{banned_label} jest banned 🚫")
        pool=meta.get("team_pool") or []
        fixed={self._norm_team_name(x) for x in pool if not is_wildcard_slot(x)}
        if norm in fixed: raise ValueError("Ta drużyna jest już osobnym wyborem w puli.")
        rows=self._fetchall(conn,"SELECT player_id,team FROM tournament_players WHERE tournament_id=? AND team<>''",(tid,))
        for r in rows:
            if player_id and r["player_id"]==player_id: continue
            if self._norm_team_name(r["team"])==norm: raise ValueError("Ta drużyna została już wybrana w tym turnieju.")
        return clean

    def _setting_get_conn(self, conn, key: str) -> str | None:
        r = self._fetchone(conn, "SELECT value FROM app_settings WHERE key = ?", (key,)); return r["value"] if r else None

    def _setting_set_conn(self, conn, key: str, value: str) -> None:
        conn.execute(self._sql("INSERT INTO app_settings (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"), (key, value))

    def _current_awards_season_conn(self, conn) -> dict:
        """Return the active Awards season, initializing Season 1 lazily.

        Season 1 intentionally mirrors the old calendar-year Awards scope so an
        upgrade does not make the current rankings disappear. Later seasons begin
        exactly when the organizer closes the previous Gala.
        """
        raw_no=self._setting_get_conn(conn,AWARDS_SEASON_NO_KEY)
        raw_start=self._setting_get_conn(conn,AWARDS_SEASON_START_KEY)
        try: season_no=max(1,int(raw_no or 1))
        except Exception: season_no=1
        if not raw_start:
            current_year=datetime.now(timezone.utc).year
            raw_start=f"{current_year}-01-01T00:00:00+00:00"
            self._setting_set_conn(conn,AWARDS_SEASON_START_KEY,raw_start)
        if not raw_no:
            self._setting_set_conn(conn,AWARDS_SEASON_NO_KEY,str(season_no))
        return {"season_no":season_no,"label":f"Sezon {season_no}","started_at":str(raw_start),"ended_at":None,"closed":False}

    def current_awards_season(self) -> dict:
        with self.connect() as conn:
            return self._current_awards_season_conn(conn)

    def awards_season_history(self) -> list[dict]:
        with self.connect() as conn:
            raw=self._setting_get_conn(conn,AWARDS_SEASON_HISTORY_KEY)
        try:
            rows=json.loads(raw) if raw else []
            return rows if isinstance(rows,list) else []
        except Exception:
            return []

    def _award_scope_token_conn(self, conn, year: int) -> str:
        """Keep old API signatures while storing the active Gala by season.

        Mobile/PWA still send the current calendar year. Mapping that year to the
        active season lets the backend reset selections/Gala cleanly without a
        client update. Historical/future explicit years keep their legacy keys.
        """
        y=int(year)
        if y==datetime.now(timezone.utc).year:
            season=self._current_awards_season_conn(conn)
            return f"season_{int(season['season_no'])}"
        return str(y)

    def _award_scope_token(self, year: int) -> str:
        with self.connect() as conn:
            return self._award_scope_token_conn(conn,year)

    def _migrate_legacy_awards_scope_conn(self, conn, year: int, kind: str, new_key: str) -> None:
        """Copy the pre-season current-year state once, without deleting it."""
        if int(year)!=datetime.now(timezone.utc).year:
            return
        season=self._current_awards_season_conn(conn)
        if int(season.get("season_no") or 1)!=1 or self._setting_get_conn(conn,new_key) is not None:
            return
        legacy_key=(f"flex_award_selections_{int(year)}" if kind=="selections" else f"flex_awards_gala_{int(year)}")
        legacy=self._setting_get_conn(conn,legacy_key)
        if legacy is not None:
            self._setting_set_conn(conn,new_key,legacy)

    def close_current_awards_season(self) -> dict:
        """Freeze the finished Gala and start a fresh Awards season.

        General match/history statistics are untouched. The boundary is only used
        by Awards/Gala. Closing is blocked while an official event is active so a
        single tournament can never be split across two seasons.
        """
        year=datetime.now(timezone.utc).year
        season=self.current_awards_season()
        with self.connect() as conn:
            active=self._fetchone(conn,"SELECT id FROM tournaments WHERE status='active' AND is_test=0 LIMIT 1")
        if active:
            raise ValueError("Najpierw zakończ aktywny oficjalny turniej / 1 VS 1. Sezonu nie dzielimy w trakcie rozgrywek.")
        gala=self.awards_gala_status(year)
        if str(gala.get("status") or "")!="finished":
            raise ValueError("Sezon można zakończyć dopiero po zakończeniu Gali.")
        snapshot=self.annual_awards(year)
        now=now_iso(); no=int(season.get("season_no") or 1)
        record={
            "season_no":no,"label":f"Sezon {no}","started_at":season.get("started_at"),
            "ended_at":now,"closed_at":now,"gala_winner_summary":list(gala.get("winner_summary") or []),
            "overview":dict(snapshot.get("overview") or {}),
        }
        with self.connect() as conn:
            claim=conn.execute(self._sql("UPDATE app_settings SET value=? WHERE key=? AND value=?"),(str(no+1),AWARDS_SEASON_NO_KEY,str(no)))
            if int(claim.rowcount or 0)!=1:
                raise ValueError("Sezon został już zmieniony na innym urządzeniu. Odśwież Awards.")
            raw=self._setting_get_conn(conn,AWARDS_SEASON_HISTORY_KEY)
            try: history=json.loads(raw) if raw else []
            except Exception: history=[]
            if not isinstance(history,list): history=[]
            history=[x for x in history if int((x or {}).get("season_no") or -1)!=no]
            history.append(record);history.sort(key=lambda x:int((x or {}).get("season_no") or 0))
            self._setting_set_conn(conn,AWARDS_SEASON_HISTORY_KEY,json.dumps(history,ensure_ascii=False))
            self._setting_set_conn(conn,f"flex_awards_season_snapshot_{no}",json.dumps({**snapshot,"season":record,"gala":gala},ensure_ascii=False))
            self._setting_set_conn(conn,AWARDS_SEASON_NO_KEY,str(no+1))
            self._setting_set_conn(conn,AWARDS_SEASON_START_KEY,now)
        return {"closed":record,"current":self.current_awards_season()}

    def awards_season_snapshot(self, season_no: int) -> dict | None:
        with self.connect() as conn:
            raw=self._setting_get_conn(conn,f"flex_awards_season_snapshot_{int(season_no)}")
        try:
            data=json.loads(raw) if raw else None
            return data if isinstance(data,dict) else None
        except Exception:
            return None

    def team_mode_setting(self) -> str:
        """Global default for NEW tournaments. Clubs remain the safe default."""
        with self.connect() as conn:
            return normalize_team_mode(self._setting_get_conn(conn, TEAM_MODE_KEY) or "clubs")

    def set_team_mode(self, mode: str) -> str:
        clean=normalize_team_mode(mode)
        with self.connect() as conn:
            self._setting_set_conn(conn,TEAM_MODE_KEY,clean)
        return clean

    def fc27_real_banned_setting(self) -> bool:
        """Admin switch used only when creating NEW FC27 club tournaments."""
        with self.connect() as conn:
            raw=str(self._setting_get_conn(conn,FC27_REAL_BANNED_KEY) or "0").strip().casefold()
        return raw in {"1","true","yes","on"}

    def set_fc27_real_banned(self, enabled: bool) -> bool:
        value="1" if bool(enabled) else "0"
        with self.connect() as conn:
            self._setting_set_conn(conn,FC27_REAL_BANNED_KEY,value)
        return bool(enabled)

    def _fc27_real_player_handicaps_conn(self, conn) -> dict[str,int]:
        raw=self._setting_get_conn(conn,FC27_REAL_PLAYER_HANDICAPS_KEY)
        if not raw:return {}
        try:data=json.loads(raw)
        except Exception:return {}
        if not isinstance(data,dict):return {}
        out={}
        for pid,value in data.items():
            try:pct=int(round(float(value)))
            except (TypeError,ValueError):continue
            pct=max(0,min(90,pct))
            if pct>0:out[str(pid)]=pct
        return out

    def fc27_real_player_handicaps(self) -> dict[str,int]:
        """Persistent admin-only extra Real reductions by player ID (0-90%)."""
        with self.connect() as conn:
            return self._fc27_real_player_handicaps_conn(conn)

    def fc27_real_handicap_candidates(self) -> list[dict]:
        """Players with history in at least one official FIFA Night tournament."""
        with self.connect() as conn:
            return self._fetchall(conn,"""
                SELECT p.id,p.name,COUNT(DISTINCT t.id) AS tournament_count
                FROM players p
                JOIN tournament_players tp ON tp.player_id=p.id
                JOIN tournaments t ON t.id=tp.tournament_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.is_test=0 AND t.status IN ('completed','abandoned') AND fm.format_key<>'duel1v1'
                GROUP BY p.id,p.name
                ORDER BY p.name
            """)

    def set_fc27_real_player_handicaps(self, reductions_by_player_id: dict[str,int|float]) -> dict[str,int]:
        clean={}
        for pid,value in (reductions_by_player_id or {}).items():
            spid=str(pid or "").strip()
            if not spid:continue
            try:pct=int(round(float(value)))
            except (TypeError,ValueError):raise ValueError("Współczynnik korekcyjny musi być liczbą od 0 do 90%.")
            if pct<0 or pct>90:raise ValueError("Współczynnik korekcyjny musi mieścić się w zakresie 0–90%.")
            if pct>0:clean[spid]=pct
        with self.connect() as conn:
            if clean:
                marks=",".join(["?"]*len(clean))
                rows=self._fetchall(conn,f"""
                    SELECT DISTINCT p.id
                    FROM players p
                    JOIN tournament_players tp ON tp.player_id=p.id
                    JOIN tournaments t ON t.id=tp.tournament_id
                    JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                    WHERE p.id IN ({marks}) AND t.is_test=0 AND t.status IN ('completed','abandoned') AND fm.format_key<>'duel1v1'
                """,tuple(clean))
                eligible={str(r.get("id") or "") for r in rows}
                missing=[pid for pid in clean if pid not in eligible]
                if missing:raise ValueError("Korektę profilu można ustawić tylko graczom, którzy mają już historię oficjalnego turnieju.")
            self._setting_set_conn(conn,FC27_REAL_PLAYER_HANDICAPS_KEY,json.dumps(clean,ensure_ascii=False))
        return clean

    def last_player_count(self) -> int:
        with self.connect() as conn:
            raw = self._setting_get_conn(conn, LAST_COUNT_KEY)
            try: return int(raw) if raw else 6
            except ValueError: return 6

    def last_lineup(self, count: int) -> list[str]:
        with self.connect() as conn:
            raw = self._setting_get_conn(conn, f"flex_last_lineup_{count}")
            if not raw: return []
            try:
                vals = json.loads(raw)
                return [str(x) for x in vals][:count] if isinstance(vals, list) else []
            except Exception: return []

    @staticmethod
    def _stake_cents(value) -> int:
        try:
            dec = Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except Exception:
            raise ValueError("Nieprawidłowa stawka.")
        if dec < 0:
            raise ValueError("Stawka nie może być ujemna.")
        if dec > Decimal("100000"):
            raise ValueError("Stawka jest zbyt wysoka.")
        return int(dec * 100)

    def last_stake(self) -> float:
        with self.connect() as conn:
            raw = self._setting_get_conn(conn, LAST_STAKE_KEY)
            try:
                return self._stake_cents(raw) / 100 if raw is not None else 0.0
            except ValueError:
                return 0.0

    def set_tournament_finance(self, tid: str, stake_per_player: float, settled: bool | None = None) -> None:
        """Update the stake and, optionally, the cash-settlement status of a completed official Flex tournament."""
        cents = self._stake_cents(stake_per_player)
        with self.connect() as conn:
            t = self._fetchone(conn, "SELECT status,is_test FROM tournaments WHERE id=?", (tid,))
            if not t or t.get("status") != "completed" or int(t.get("is_test") or 0) != 0:
                raise ValueError("Rozliczenia można edytować tylko dla zakończonych oficjalnych turniejów.")
            meta, extra = self._meta_extra_conn(conn, tid)
            extra["stake_per_player"] = cents / 100
            if settled is not None:
                extra["cash_settled"] = bool(settled)
                if settled:
                    extra["cash_settled_at"] = now_iso()
                else:
                    extra.pop("cash_settled_at", None)
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"), (json.dumps(extra, ensure_ascii=False), tid))

    def set_tournament_stake(self, tid: str, stake_per_player: float) -> None:
        self.set_tournament_finance(tid, stake_per_player, None)

    def set_tournament_settled(self, tid: str, settled: bool) -> None:
        with self.connect() as conn:
            t = self._fetchone(conn, "SELECT status,is_test FROM tournaments WHERE id=?", (tid,))
            if not t or t.get("status") != "completed" or int(t.get("is_test") or 0) != 0:
                raise ValueError("Rozliczenia można zmieniać tylko dla zakończonych oficjalnych turniejów.")
            meta, extra = self._meta_extra_conn(conn, tid)
            extra["cash_settled"] = bool(settled)
            if settled:
                extra["cash_settled_at"] = now_iso()
            else:
                extra.pop("cash_settled_at", None)
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"), (json.dumps(extra, ensure_ascii=False), tid))

    def set_tournaments_settled(self, tournament_ids: list[str], settled: bool) -> int:
        tids = list(dict.fromkeys(str(x) for x in (tournament_ids or []) if x))
        if not tids:
            return 0
        changed = 0
        with self.connect() as conn:
            for tid in tids:
                t = self._fetchone(conn, "SELECT status,is_test FROM tournaments WHERE id=?", (tid,))
                if not t or t.get("status") != "completed" or int(t.get("is_test") or 0) != 0:
                    continue
                meta, extra = self._meta_extra_conn(conn, tid)
                extra["cash_settled"] = bool(settled)
                if settled:
                    extra["cash_settled_at"] = now_iso()
                else:
                    extra.pop("cash_settled_at", None)
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"), (json.dumps(extra, ensure_ascii=False), tid))
                changed += 1
        return changed

    def official_player_names(self) -> list[str]:
        """Nicki graczy z co najmniej jednej zamkniętej oficjalnej rozgrywki.

        Obejmuje także rozegrane części oficjalnych turniejów zamkniętych jako
        niedokończone; testy pozostają wykluczone.
        """
        with self.connect() as conn:
            rows = self._fetchall(conn, """
                SELECT DISTINCT p.name
                FROM players p
                JOIN tournament_players tp ON tp.player_id = p.id
                JOIN tournaments t ON t.id = tp.tournament_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0
                ORDER BY p.name
            """)
            return [str(r["name"]) for r in rows if r.get("name")]

    def admin_players(self) -> list[dict]:
        """All known player identities for password-protected administrative edits."""
        with self.connect() as conn:
            return self._fetchall(conn, "SELECT id,name,created_at FROM players ORDER BY name")

    def rename_player(self, player_id: str, new_name: str) -> dict:
        """Rename one player identity everywhere, including historical views.

        Matches/tournaments store player IDs, so changing the canonical row updates the
        whole statistical history automatically. We additionally refresh convenience
        snapshots kept in JSON settings/meta so old nick text does not survive in the UI.
        This is a rename only: merging two existing player identities is deliberately
        rejected because it would change historical ownership of results.
        """
        pid=str(player_id or "").strip()
        clean=" ".join(str(new_name or "").strip().split())
        if not pid: raise ValueError("Wybierz gracza.")
        if not clean: raise ValueError("Nowa nazwa nie może być pusta.")
        if len(clean)>60: raise ValueError("Nazwa gracza jest zbyt długa.")
        norm=clean.casefold()
        with self.connect() as conn:
            current=self._fetchone(conn,"SELECT id,name,normalized_name FROM players WHERE id=?",(pid,))
            if not current: raise ValueError("Nie znaleziono gracza.")
            old_name=str(current.get("name") or "")
            collision=self._fetchone(conn,"SELECT id,name FROM players WHERE normalized_name=? AND id<>?",(norm,pid))
            if collision:
                raise ValueError(f"Gracz o nazwie „{collision.get('name')}” już istnieje. Zmiana nazwy nie łączy dwóch profili.")
            if old_name==clean:
                return {"id":pid,"old_name":old_name,"new_name":clean,"changed":False}

            conn.execute(self._sql("UPDATE players SET name=?, normalized_name=? WHERE id=?"),(clean,norm,pid))

            # Historical cash-name snapshots. IDs remain the source of truth.
            metas=self._fetchall(conn,"SELECT tournament_id,extra_json FROM flex_tournament_meta")
            for row in metas:
                try: extra=json.loads(row.get("extra_json") or "{}")
                except Exception: continue
                ids=[str(x) for x in (extra.get("cash_player_ids") or [])]
                names=list(extra.get("cash_player_names") or [])
                changed=False
                for i,x in enumerate(ids):
                    if x==pid and i<len(names) and names[i]!=clean:
                        names[i]=clean; changed=True
                if changed:
                    extra["cash_player_names"]=names
                    conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),row["tournament_id"]))

            # Remembered line-ups are text snapshots used only as start-screen defaults.
            settings=self._fetchall(conn,"SELECT key,value FROM app_settings WHERE key LIKE ?",("flex_last_lineup_%",))
            for row in settings:
                try: values=json.loads(row.get("value") or "[]")
                except Exception: continue
                if not isinstance(values,list): continue
                replaced=[clean if str(v).strip().casefold()==old_name.strip().casefold() else v for v in values]
                if replaced!=values:
                    self._setting_set_conn(conn,row["key"],json.dumps(replaced,ensure_ascii=False))

            # Organizer-selected award names are stored as display snapshots. Refresh the
            # categories where a participant name is embedded in that snapshot.
            award_rows=self._fetchall(conn,"SELECT key,value FROM app_settings WHERE key LIKE ?",("flex_award_selections_%",))
            direct_keys={"player_year","offensive","defense","clutch","penalties","wildcards","progress","regular","debut","outsider","universal","finance","duel"}
            for row in award_rows:
                try: data=json.loads(row.get("value") or "{}")
                except Exception: continue
                if not isinstance(data,dict): continue
                dirty=False
                for cat_key,sel in data.items():
                    if not isinstance(sel,dict): continue
                    sid=str(sel.get("id") or "")
                    if cat_key in direct_keys and sid==pid:
                        if sel.get("name")!=clean: sel["name"]=clean; dirty=True
                    elif cat_key=="player_scorers" and sid.startswith(pid+"|"):
                        scorer=str(sel.get("name") or "").split(" — ",1)[0].strip()
                        new_display=f"{scorer} — {clean}" if scorer else clean
                        if sel.get("name")!=new_display: sel["name"]=new_display; dirty=True
                    elif cat_key=="rivalry" and pid in sid.split("|"):
                        pair_ids=sid.split("|")
                        if len(pair_ids)==2:
                            names2=[]
                            for pair_pid in pair_ids:
                                pr=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(pair_pid,))
                                names2.append(str((pr or {}).get("name") or "?"))
                            new_display=f"{names2[0]} vs {names2[1]}"
                            if sel.get("name")!=new_display: sel["name"]=new_display; dirty=True
                    elif cat_key=="match_year" and ":" in sid:
                        tid,no=sid.rsplit(":",1)
                        try: no_i=int(no)
                        except Exception: no_i=None
                        if no_i is not None:
                            m=self._fetchone(conn,"""SELECT m.home_score,m.away_score,hp.name home_name,ap.name away_name
                                FROM matches m LEFT JOIN players hp ON hp.id=m.home_player_id LEFT JOIN players ap ON ap.id=m.away_player_id
                                WHERE m.tournament_id=? AND m.match_no=?""",(tid,no_i))
                            if m:
                                new_display=f"{m.get('home_name')} {m.get('home_score')}:{m.get('away_score')} {m.get('away_name')}"
                                if sel.get("name")!=new_display: sel["name"]=new_display; dirty=True
                if dirty:
                    self._setting_set_conn(conn,row["key"],json.dumps(data,ensure_ascii=False))

            # Historical scorer selections for global goal milestones also keep a display snapshot.
            milestone_raw=self._setting_get_conn(conn,"flex_global_goal_milestone_scorers")
            if milestone_raw:
                try: milestone_data=json.loads(milestone_raw)
                except Exception: milestone_data={}
                milestone_dirty=False
                if isinstance(milestone_data,dict):
                    for value in milestone_data.values():
                        if isinstance(value,dict) and str(value.get("player_id") or "")==pid and value.get("player_name")!=clean:
                            value["player_name"]=clean;milestone_dirty=True
                if milestone_dirty:self._setting_set_conn(conn,"flex_global_goal_milestone_scorers",json.dumps(milestone_data,ensure_ascii=False))

        return {"id":pid,"old_name":old_name,"new_name":clean,"changed":True}

    def _get_or_create_player_conn(self, conn, name: str) -> str:
        clean = " ".join(name.strip().split()); norm = clean.casefold()
        r = self._fetchone(conn, "SELECT id FROM players WHERE normalized_name = ?", (norm,))
        if r: return r["id"]
        pid = str(uuid.uuid4())
        conn.execute(self._sql("INSERT INTO players (id,name,normalized_name,created_at) VALUES (?,?,?,?)"), (pid, clean, norm, now_iso()))
        return pid

    def _knockout8_third_conn(self, conn, tid: str) -> tuple[list[str], bool]:
        """Rank the two KO8 semifinal losers by tournament GD, then goals scored.

        If both values are identical, both players share 3rd place. No extra
        match, fair-play tie-break or lot is used.
        """
        matches=[m for m in self._matches_conn(conn,tid) if m.get("home_score") is not None]
        sf=[m for m in matches if str(m.get("stage") or "")=="SF"]
        losers=[str(self._loser_of(m) or "") for m in sf]
        losers=[x for x in losers if x]
        if len(losers)<2:return losers,False
        stats=defaultdict(lambda:{"gf":0,"ga":0})
        for m in matches:
            if self._is_forfeit(m):continue
            h,a=str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")
            if not h or not a:continue
            hs,ass=self._stats_score_pair(m,"knockout8")
            stats[h]["gf"]+=hs;stats[h]["ga"]+=ass;stats[a]["gf"]+=ass;stats[a]["ga"]+=hs
        def key(pid):return (stats[pid]["gf"]-stats[pid]["ga"],stats[pid]["gf"])
        a,b=losers[0],losers[1];ka,kb=key(a),key(b)
        if ka==kb:return [a,b],True
        return ([a,b] if ka>kb else [b,a]),False

    def _placement_order_conn(self, conn, tid: str) -> list[str]:
        """Best-effort full final classification for any Flex format.

        Knockout depth decides first; players eliminated in the same round are ordered
        by their whole-tournament record (wins, goal difference, goals scored).
        """
        t=self._fetchone(conn,"SELECT champion_player_id FROM tournaments WHERE id=?",(tid,))
        meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
        if not t or not meta:
            return []
        fmt=str(meta.get("format_key") or "")
        matches=[m for m in self._matches_conn(conn,tid) if m.get("home_score") is not None]
        if not matches:
            return []
        mm={int(m["match_no"]):m for m in matches}
        player_rows=self._fetchall(conn,"SELECT player_id FROM tournament_players WHERE tournament_id=?",(tid,))
        all_pids=[str(r["player_id"]) for r in player_rows]
        stats=defaultdict(lambda:{"w":0,"d":0,"l":0,"gf":0,"ga":0})
        for m in matches:
            h,a=str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")
            if not h or not a or self._is_forfeit(m): continue
            hs,ass=self._stats_score_pair(m,fmt)
            stats[h]["gf"]+=hs; stats[h]["ga"]+=ass; stats[a]["gf"]+=ass; stats[a]["ga"]+=hs
            rh=self._result_for_player(m,h)
            if rh=="W": stats[h]["w"]+=1; stats[a]["l"]+=1
            elif rh=="L": stats[a]["w"]+=1; stats[h]["l"]+=1
            else: stats[h]["d"]+=1; stats[a]["d"]+=1
        def loser(no:int):
            m=mm.get(no)
            return str(self._loser_of(m) or "") if m else ""
        def rank_group(pids):
            vals=[str(pid) for pid in pids if pid]
            return sorted(dict.fromkeys(vals),key=lambda pid:(stats[pid]["w"],stats[pid]["gf"]-stats[pid]["ga"],stats[pid]["gf"],-stats[pid]["ga"]),reverse=True)
        champ=str(t.get("champion_player_id") or "")
        finals=[m for m in matches if m.get("stage") in ("FINAL","RESET_FINAL")]
        final=finals[-1] if finals else None
        runner=str(self._loser_of(final) or "") if final else ""
        order=[]
        def add(pid):
            pid=str(pid or "")
            if pid and pid not in order: order.append(pid)
        add(champ); add(runner)

        if fmt in ("league3_final","league4_final","league5_final"):
            table=self._table_from_conn(conn,tid,"L")
            for row in table: add(row.get("player_id"))
        elif fmt=="double4":
            for no in (5,3): add(loser(no))
        elif fmt=="double5":
            for no in (7,6,4): add(loser(no))
        elif fmt=="double6":
            for no in (9,8,6,5): add(loser(no))
        elif fmt=="double7":
            for no in (11,10,8,7,6): add(loser(no))
        elif fmt=="knockout8":
            thirds,_tied=self._knockout8_third_conn(conn,tid)
            for pid in thirds:add(pid)
            for pid in rank_group([loser(1),loser(2),loser(3),loser(4)]):add(pid)
        elif fmt=="double8":
            add(loser(13)); add(loser(12))
            for pid in rank_group([loser(9),loser(10)]): add(pid)
            for pid in rank_group([loser(7),loser(8)]): add(pid)
        elif fmt=="double9":
            add(loser(15)); add(loser(14)); add(loser(13))
            for pid in rank_group([loser(11),loser(12)]): add(pid)
            for pid in rank_group([loser(9),loser(10)]): add(pid)
        elif fmt=="double10":
            add(loser(17)); add(loser(16))
            for pid in rank_group([loser(14),loser(15)]): add(pid)
            add(loser(13))
            for pid in rank_group([loser(10),loser(11),loser(12)]): add(pid)
        elif fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage"):
            sf_losers=[self._loser_of(m) for m in matches if m.get("stage")=="SF"]
            for pid in rank_group(sf_losers): add(pid)
            q_losers=[self._loser_of(m) for m in matches if m.get("stage") in ("QF","BARRAGE")]
            for pid in rank_group(q_losers): add(pid)
            for pid in rank_group([pid for pid in all_pids if pid not in order]): add(pid)
        elif fmt in ("swiss8","swiss10"):
            sf_losers=[self._loser_of(m) for m in matches if m.get("stage")=="SF"]
            for pid in rank_group(sf_losers): add(pid)
            # Players outside TOP4 keep their order from the completed Swiss phase.
            for row in self._swiss_table_conn(conn,tid): add(row.get("player_id"))
        else:
            for pid in rank_group([pid for pid in all_pids if pid not in order]): add(pid)
        for pid in rank_group([pid for pid in all_pids if pid not in order]): add(pid)
        return order

    def _cross_tournament_priority_conn(self, conn, current_names: list[str], current_pids: list[str], is_test: bool) -> dict:
        """Fairness context from the immediately previous completed tournament.

        Exact-name matches receive their real wait (number of matches played after their
        last appearance). A player absent from the immediately previous tournament is
        treated as a newcomer/returning-after-a-break player and receives the strongest
        opening priority, but only when at least one current player actually played in
        that previous tournament. This keeps an all-new lineup fully random.
        """
        prev=self._fetchone(conn,"""
            SELECT t.id,t.completed_at,t.created_at,fm.format_key
            FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
            WHERE t.status='completed' AND t.is_test=? AND fm.format_key<>'duel1v1'
            ORDER BY COALESCE(t.completed_at,t.created_at) DESC, t.created_at DESC
            LIMIT 1
        """,(int(is_test),))
        if not prev:
            return {}
        prev_players=self._fetchall(conn,"""
            SELECT tp.player_id,p.name,tp.team
            FROM tournament_players tp JOIN players p ON p.id=tp.player_id
            WHERE tp.tournament_id=?
        """,(prev["id"],))
        placement_order=self._placement_order_conn(conn,prev["id"])
        placement_prev={str(pid):i+1 for i,pid in enumerate(placement_order)}
        if str(prev.get("format_key") or "")=="knockout8":
            third_ids,tied=self._knockout8_third_conn(conn,prev["id"])
            if tied:
                for pid in third_ids:placement_prev[str(pid)]=3
        exact_prev={str(r.get("name") or ""):str(r.get("player_id") or "") for r in prev_players}
        prev_team_by_pid={str(r.get("player_id") or ""):str(r.get("team") or "") for r in prev_players}
        played=self._fetchall(conn,"""
            SELECT match_no,played_at,home_player_id,away_player_id
            FROM matches
            WHERE tournament_id=? AND home_score IS NOT NULL AND COALESCE(match_status,'played')<>'forfeit'
            ORDER BY CASE WHEN played_at IS NULL THEN 1 ELSE 0 END, played_at, match_no
        """,(prev["id"],))
        if not played:
            return {}
        last_pos={}
        for pos,m in enumerate(played):
            for pid in (m.get("home_player_id"),m.get("away_player_id")):
                if pid:last_pos[str(pid)]=pos
        wait_by_pid={pid:(len(played)-1-pos) for pid,pos in last_pos.items()}
        max_no=max(int(m["match_no"]) for m in played)

        current_by_name={name:pid for name,pid in zip(current_names,current_pids)}
        matched=[];priority={};placements={};previous_teams={};newcomers=[];previous_finalists=[]
        for name,pid in current_by_name.items():
            prev_pid=exact_prev.get(name)
            if not prev_pid:
                newcomers.append({"name":name,"player_id":pid})
                continue
            wait=int(wait_by_pid.get(prev_pid,0))
            priority[pid]=wait
            if prev_pid in placement_prev: placements[pid]=int(placement_prev[prev_pid])
            if int(placement_prev.get(prev_pid) or 0) in (1,2): previous_finalists.append(str(pid))
            if prev_team_by_pid.get(prev_pid): previous_teams[pid]=prev_team_by_pid[prev_pid]
            matched.append({"name":name,"wait_matches":wait,"place":placements.get(pid),"previous_team":previous_teams.get(pid)})

        # If nobody from the previous tournament is here, everybody is equally fresh.
        # Don't manufacture a priority between a completely new lineup.
        if not matched:
            return {}

        # New/returning-after-a-break players waited longer than anyone who just played
        # the previous tournament. The value only ranks opening order; it is not shown.
        newcomer_priority=len(played)+4
        for item in newcomers:
            priority[str(item["player_id"])]=newcomer_priority
            item["wait_matches"]=newcomer_priority
            item["place"]=None

        matched.sort(key=lambda x:(-int(x["wait_matches"]),x["name"]))
        newcomers.sort(key=lambda x:x["name"])
        return {
            "source_tournament_id":prev["id"],
            "exact_name_match":True,
            "priority_by_player_id":priority,
            "placement_by_player_id":placements,
            "previous_team_by_player_id":previous_teams,
            "source_player_count":len(prev_players),
            "matched":matched,
            "newcomers":newcomers,
            "new_player_ids":[str(x["player_id"]) for x in newcomers],
            "previous_finalist_player_ids":sorted(set(previous_finalists)),
            "source_last_match_no":max_no,
        }

    def _extra_for_format(self, format_key: str, rng: random.Random) -> dict:
        if format_key == "double5":
            return {"d5_opponent_match": None, "d5_draw_ack": False}
        if format_key == "double6":
            return {"big_sources": {}, "visible_draws": []}
        if format_key == "double7":
            return {"d7_wb_draw": None, "d7_wb_draw_ack": False, "d7_lb_bye_match": None, "d7_lb_draw_ack": False, "d7_pairing": None}
        if format_key == "double8":
            return {"d8_wb_draw": None, "d8_wb_draw_ack": False, "d8_lb_cross": None, "visible_draws": []}
        if format_key in ("groups6", "groups6_full", "groups7", "groups7_sf", "groups8_sf", "groups8_barrage"):
            return {"playoff_reveal_ack": False, "playoff_order": None}
        if format_key in ("swiss8","swiss10"):
            return {"swiss_pairings":{},"visible_draws":[]}
        if format_key in ("groups9_final4","groups9_barrage_final3","groups9_top8"):
            return {"big_sources":{},"visible_draws":[]}
        if format_key in ("double9","double10"):
            return {"big_sources":{},"visible_draws":[]}
        return {}

    def _live_team_ratings_for_version_conn(self, conn, game_version: str) -> dict[str,float]:
        """Shrink noisy team results toward 50 and update automatically with history.

        Result component uses W=1/D=.5/L=0 with eight neutral pseudo-matches. Goal
        difference per match contributes only a small bounded correction, so a short hot
        streak never permanently brands a club as overpowered.
        """
        game_version=normalize_game_version(game_version)
        rows=self._fetchall(conn,"""
            SELECT CASE WHEN m.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN m.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team,m.home_score,m.away_score,m.stage,fm.format_key,
                   COALESCE(m.played_at,t.completed_at,t.created_at) AS rating_date
            FROM matches m JOIN tournaments t ON t.id=m.tournament_id
            LEFT JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
            LEFT JOIN tournament_players htp ON htp.tournament_id=m.tournament_id AND htp.player_id=m.home_player_id
            LEFT JOIN tournament_players atp ON atp.tournament_id=m.tournament_id AND atp.player_id=m.away_player_id
            WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0 AND m.home_score IS NOT NULL
              AND COALESCE(m.match_status,'played')<>'forfeit'
              AND COALESCE(t.game_version,'FC26')=?
        """,(game_version,))
        # Mild recency weighting: recent games matter a little more, but older results
        # never disappear. Every 90 days multiplies a match by 0.97, floored at 0.75.
        # 1 VS 1 remains part of the rating on purpose: it is still evidence about a club.
        now=datetime.now(timezone.utc)
        def recency_weight(value) -> float:
            try:
                raw=str(value or "").strip()
                if not raw:return 1.0
                dt=datetime.fromisoformat(raw.replace("Z","+00:00"))
                if dt.tzinfo is None:dt=dt.replace(tzinfo=timezone.utc)
                age_days=max(0.0,(now-dt.astimezone(timezone.utc)).total_seconds()/86400.0)
                return max(0.75,0.97 ** (age_days/90.0))
            except Exception:
                return 1.0

        stats=defaultdict(lambda:{"m":0.0,"points":0.0,"gf":0.0,"ga":0.0})
        real_norm=self._norm_team_name(REAL_HELPER_TEAM)
        exclude_real_helper=(game_version=="FC26")
        for r in rows:
            ht=str(r.get("home_team") or "").strip(); at=str(r.get("away_team") or "").strip()
            if not ht or not at: continue
            hs,ass=self._stats_score_pair(r); w=recency_weight(r.get("rating_date"))
            if not (exclude_real_helper and self._norm_team_name(ht)==real_norm):
                stats[ht]["m"]+=w; stats[ht]["gf"]+=hs*w; stats[ht]["ga"]+=ass*w
                stats[ht]["points"]+=(1.0 if hs>ass else 0.5 if hs==ass else 0.0)*w
            if not (exclude_real_helper and self._norm_team_name(at)==real_norm):
                stats[at]["m"]+=w; stats[at]["gf"]+=ass*w; stats[at]["ga"]+=hs*w
                stats[at]["points"]+=(1.0 if ass>hs else 0.5 if hs==ass else 0.0)*w
        out={}
        for team,v in stats.items():
            m=float(v["m"]); result=(float(v["points"])+4.0)/(m+8.0)
            raw_gdpm=((float(v["gf"])-float(v["ga"]))/m) if m else 0.0
            raw_gdpm=max(-2.0,min(2.0,raw_gdpm))
            # Goal difference gets the same small-sample protection as W/D/L.
            # One or two blowouts can move the rating a little, not dominate it.
            gdpm=raw_gdpm*(m/(m+8.0)) if m else 0.0
            rating=50.0+(result-0.5)*60.0+gdpm*5.0
            out[team]=round(max(20.0,min(80.0,rating)),2)
        return out

    def _live_team_ratings_conn(self, conn, game_version: str = "FC26") -> dict[str,float]:
        game_version=normalize_game_version(game_version)
        if game_version=="FC26":
            return self._live_team_ratings_for_version_conn(conn,"FC26")
        fc26=self._live_team_ratings_for_version_conn(conn,"FC26")
        fc27=self._live_team_ratings_for_version_conn(conn,"FC27")
        counts=self._fetchall(conn,"""
            SELECT tp.team,COUNT(*) AS c
            FROM tournament_players tp JOIN tournaments t ON t.id=tp.tournament_id
            JOIN matches m ON m.tournament_id=t.id AND (m.home_player_id=tp.player_id OR m.away_player_id=tp.player_id)
            WHERE COALESCE(t.game_version,'FC26')='FC27' AND t.is_test=0 AND t.status IN ('active','completed','abandoned')
              AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'
            GROUP BY tp.team
        """)
        nmap={str(r['team']):int(r['c']) for r in counts}
        teams=set(fc26)|set(fc27)|set(fixed_teams_for_version('FC27'))|set(wildcard_suggestions_for_version('FC27'))
        out={}
        for team in teams:
            n=min(5,max(0,nmap.get(team,0)))
            alpha=n/5.0
            out[team]=(1-alpha)*float(fc26.get(team,50.0))+alpha*float(fc27.get(team,50.0))
        return out

    def live_team_ratings(self, game_version: str = "FC26") -> list[dict]:
        game_version=normalize_game_version(game_version)
        with self.connect() as conn:
            ratings=self._live_team_ratings_conn(conn,game_version)
            stats=self.team_stats() if False else None
            rows=self._fetchall(conn,"""
                SELECT CASE WHEN m.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN m.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team,m.home_score,m.away_score,m.stage,fm.format_key
                FROM matches m JOIN tournaments t ON t.id=m.tournament_id
                LEFT JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                LEFT JOIN tournament_players htp ON htp.tournament_id=m.tournament_id AND htp.player_id=m.home_player_id
                LEFT JOIN tournament_players atp ON atp.tournament_id=m.tournament_id AND atp.player_id=m.away_player_id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0 AND m.home_score IS NOT NULL
                  AND COALESCE(m.match_status,'played')<>'forfeit'
                  AND COALESCE(t.game_version,'FC26')=?
            """,(game_version,))
        agg=defaultdict(lambda:{"m":0,"w":0,"d":0,"l":0,"gf":0,"ga":0})
        real_norm=self._norm_team_name(REAL_HELPER_TEAM)
        exclude_real_helper=(game_version=="FC26")
        for r in rows:
            ht=str(r.get("home_team") or "").strip();at=str(r.get("away_team") or "").strip()
            if not ht or not at: continue
            hs,ass=self._stats_score_pair(r)
            valid_ht=not (exclude_real_helper and self._norm_team_name(ht)==real_norm)
            valid_at=not (exclude_real_helper and self._norm_team_name(at)==real_norm)
            for team,gf,ga,valid in ((ht,hs,ass,valid_ht),(at,ass,hs,valid_at)):
                if not valid:continue
                agg[team]["m"]+=1;agg[team]["gf"]+=gf;agg[team]["ga"]+=ga
            if hs>ass:
                if valid_ht:agg[ht]["w"]+=1
                if valid_at:agg[at]["l"]+=1
            elif hs<ass:
                if valid_at:agg[at]["w"]+=1
                if valid_ht:agg[ht]["l"]+=1
            else:
                if valid_ht:agg[ht]["d"]+=1
                if valid_at:agg[at]["d"]+=1
        out=[]
        for team,v in agg.items():
            out.append({"team":team,"rating":float(ratings.get(team,50.0)),**v,"matches":int(v["m"]),"gd":int(v["gf"])-int(v["ga"]),"win_pct":round(v["w"]/v["m"]*100,1) if v["m"] else 0.0})
        out.sort(key=lambda x:(x["rating"],x["m"]),reverse=True)
        return out

    def create_tournament(self, player_names: list[str], player_count: int, format_key: str, teams: list[str], is_test: bool,
                          stake_per_player: float = 0.0, cash_flags: list[bool] | None = None, game_version: str = "FC26",
                          team_mode: str | None = None) -> str:
        game_version=normalize_game_version(game_version)
        requested_mode=team_mode if team_mode is not None else self.team_mode_setting()
        team_mode=effective_team_mode(game_version,requested_mode)
        if player_count not in (3,4,5,6,7,8,9,10): raise ValueError("Obsługiwane są turnieje od 3 do 10 graczy.")
        if len(player_names) != player_count: raise ValueError(f"Turniej wymaga dokładnie {player_count} graczy.")
        clean = [" ".join(str(x or "").strip().split()) for x in player_names]
        if any(not x for x in clean): raise ValueError("Wpisz nick każdego gracza.")
        if len({x.casefold() for x in clean}) != player_count: raise ValueError("Nicki w jednym turnieju muszą być unikalne.")
        # FC27 uses the normal wheel already from 3 players. FC26 keeps the legacy
        # 3–4 player draft. For FC27 3–5 the six-sector pool is larger than the
        # lineup and unused sectors are intentionally left out of the tournament.
        draft_mode = player_count in (3,4) and game_version!="FC27"
        partial_wheel_mode = game_version=="FC27" and player_count in (3,4,5)
        if draft_mode:
            if len(teams) < player_count or len(set(teams)) != len(teams): raise ValueError("Pula draftu drużyn jest nieprawidłowa.")
        elif partial_wheel_mode:
            if len(teams) < player_count or len(set(teams)) != len(teams): raise ValueError("Pula koła drużyn jest nieprawidłowa.")
        elif len(teams) != player_count or len(set(teams)) != player_count:
            raise ValueError(f"Turniej wymaga dokładnie {player_count} różnych drużyn/slotów.")
        allowed={
            3:("league3_final",),
            4:("league4_final","double4"),
            5:("double5","league5_final"),
            6:("groups6","groups6_full","double6"),
            7:("double7","groups7","groups7_sf"),
            8:("groups8_sf","knockout8","double8","groups8_barrage","swiss8"),
            9:("groups9_final4","groups9_barrage_final3","groups9_top8","double9"),
            10:("groups10_sf","swiss10","double10"),
        }
        if format_key not in allowed[player_count]: raise ValueError(f"Nieprawidłowy format dla {player_count} graczy.")

        stake_cents=self._stake_cents(stake_per_player); stake_value=stake_cents/100
        flags=list(cash_flags) if cash_flags is not None else [True]*player_count
        if len(flags)!=player_count: flags=[True]*player_count
        flags=[bool(x) for x in flags]
        if stake_cents>0 and sum(flags)<2:
            raise ValueError("Przy dodatniej stawce co najmniej 2 graczy musi grać za kasę.")

        tid = str(uuid.uuid4()); rng = random.SystemRandom()
        with self.connect() as conn:
            pids = [self._get_or_create_player_conn(conn, n) for n in clean]
            cash_pids=[pid for pid,flag in zip(pids,flags) if flag]
            carry=self._cross_tournament_priority_conn(conn,clean,pids,is_test)
            placements=(carry or {}).get("placement_by_player_id") or {}
            ratings=self._live_team_ratings_conn(conn,game_version)
            previous_teams=(carry or {}).get("previous_team_by_player_id") or {}
            real_reductions=self._fc27_real_player_handicaps_conn(conn) if game_version=="FC27" and team_mode=="clubs" else {}
            real_multipliers={pid:max(0.10,1.0-(float(pct)/100.0)) for pid,pct in real_reductions.items()}
            if draft_mode:
                assignments = {}
            elif partial_wheel_mode:
                assignments = weighted_team_assignments_with_unused(
                    pids, teams, placements, rng, ratings, previous_teams, game_version, team_mode, real_multipliers
                )
            else:
                assignments = weighted_team_assignments(
                    pids, teams, placements, rng, ratings, previous_teams, game_version, team_mode, real_multipliers
                )
            if draft_mode:
                reveal=weighted_draft_order(pids,placements,(carry or {}).get("source_player_count"),player_count,rng)
            else:
                reveal=reveal_order_with_previous_finalists(pids,placements,rng)
            reveal_idx = {p:i+1 for i,p in enumerate(reveal)}
            draw = build_draw(pids, format_key, rng); extra = self._extra_for_format(format_key, rng)
            extra["stake_per_player"]=stake_value
            extra["cash_player_ids"]=cash_pids
            extra["cash_player_names"]=[name for name,flag in zip(clean,flags) if flag]
            extra["team_rating_snapshot"]={k:float(v) for k,v in ratings.items()}
            extra["game_version"]=game_version
            extra["team_mode"]=team_mode
            extra["fc27_real_banned"]=(
                game_version=="FC27" and team_mode=="clubs"
                and any(self._norm_team_name(x)==self._norm_team_name("Manchester City") for x in teams if not is_wildcard_slot(x))
                and not any(self._norm_team_name(x)==self._norm_team_name("Real Madryt") for x in teams if not is_wildcard_slot(x))
            )
            if game_version=="FC27" and team_mode=="clubs":
                extra["fc27_real_player_handicap_snapshot"]={str(pid):int(real_reductions[pid]) for pid in pids if str(pid) in real_reductions}
            if carry:
                draw=apply_cross_tournament_bye_priority(draw,format_key,carry.get("priority_by_player_id") or {},rng,carry.get("new_player_ids") or [])
                draw=apply_de_playin_priority(draw,format_key,carry.get("placement_by_player_id") or {},rng,carry.get("new_player_ids") or [])
                extra["cross_tournament_priority"]=carry
            if draft_mode:
                extra.update({"draft_order_revealed":False,"draft_redraw_count":0})
            if partial_wheel_mode:
                extra["partial_wheel_pool"]=True
                extra["wheel_slot_by_player_id"]={str(pid):str(assignments[pid]) for pid in pids}
            self._setting_set_conn(conn, CURRENT_KEY, tid)
            self._setting_set_conn(conn, LAST_COUNT_KEY, str(player_count))
            self._setting_set_conn(conn, f"flex_last_lineup_{player_count}", json.dumps(clean, ensure_ascii=False))
            self._setting_set_conn(conn, LAST_STAKE_KEY, f"{stake_value:.2f}")
            initial_phase = "draft_order" if draft_mode else "team_draw"
            conn.execute(self._sql("INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at) VALUES (?,'active',?, ?,0,?,0,?)"), (tid, initial_phase, int(is_test), game_version, now_iso()))
            for p in pids:
                team = "" if draft_mode else assignments[p]
                conn.execute(self._sql("INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,0,'',?)"), (tid,p,team,reveal_idx[p],reveal_idx[p]))
            conn.execute(self._sql("INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES (?,?,?,?,?,?,0,0)"), (tid,player_count,format_key,json.dumps(teams,ensure_ascii=False),json.dumps(draw),json.dumps(extra,ensure_ascii=False)))
        return tid

    def assign_real_helper(self, tid: str, player_id: str) -> dict:
        """Assign helper Real only in FC26 club mode, outside wheel/WC."""
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT phase,game_version FROM tournaments WHERE id=?",(tid,))
            if not t or str(t.get("phase")) not in ("team_draft","team_draw"):
                raise ValueError("Real pomocniczy można wybrać tylko przed losowaniem struktury turnieju.")
            meta,extra=self._meta_extra_conn(conn,tid)
            version=normalize_game_version(t.get("game_version")); mode=effective_team_mode(version,extra.get("team_mode") or "clubs")
            if not real_helper_available(version,mode):
                raise ValueError("Real pomocniczy jest dostępny tylko w trybie klubowym EA FC 26.")
            cash={str(x) for x in (extra.get("cash_player_ids") or [])}
            if str(player_id) in cash:
                raise ValueError("Real pomocniczy jest dostępny tylko dla gracza z „Gra za kasę = NIE”.")
            prow=self._fetchone(conn,"SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? AND tp.player_id=?",(tid,player_id))
            if not prow: raise ValueError("Nie znaleziono gracza w tym turnieju.")
            conn.execute(self._sql("UPDATE tournament_players SET team=?,team_revealed=1 WHERE tournament_id=? AND player_id=?"),(REAL_HELPER_TEAM,tid,player_id))
            pending=extra.get("pending_wildcard") or {}
            if str(pending.get("player_id") or "")==str(player_id): extra.pop("pending_wildcard",None)
            extra.setdefault("real_helper_player_ids",[])
            if str(player_id) not in extra["real_helper_player_ids"]: extra["real_helper_player_ids"].append(str(player_id))
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),tid))
            self._publish_live_event_conn(conn,tid,"real_helper",{"player_id":player_id,"name":prow.get("name") or "?","team":REAL_HELPER_TEAM})
            return {"player_id":player_id,"name":prow.get("name") or "?","team":REAL_HELPER_TEAM}

    def create_duel(self, player_names: list[str], team_names: list[str], is_test: bool = False, stake_per_player: float = 0.0,
                    cash_flags: list[bool] | None = None, game_version: str = "FC26", team_mode: str | None = None, two_leg: bool = False) -> str:
        # 1 vs 1 is always an official match. Keep the is_test argument only for
        # backwards compatibility with older callers/API payloads.
        is_test=False
        game_version=normalize_game_version(game_version)
        requested_mode=team_mode if team_mode is not None else self.team_mode_setting()
        team_mode=effective_team_mode(game_version,requested_mode)
        clean=[" ".join(str(x or "").strip().split()) for x in player_names]
        if len(clean)!=2 or any(not x for x in clean): raise ValueError("Wybierz dwóch graczy.")
        if clean[0].casefold()==clean[1].casefold(): raise ValueError("Wybierz dwóch różnych graczy.")
        teams=[" ".join(str(x or "").strip().split()) for x in team_names]
        if len(teams)!=2 or any(not x for x in teams): raise ValueError("Wybierz drużynę dla obu graczy.")
        norms=[self._norm_team_name(x) for x in teams]
        flags=list(cash_flags) if cash_flags is not None else [True,True]
        if len(flags)!=2: flags=[True,True]
        real_banned=self.fc27_real_banned_setting() if game_version=="FC27" and team_mode=="clubs" else False
        banned={self._norm_team_name(x) for x in banned_team_names(game_version,team_mode,real_banned)}
        for i,norm in enumerate(norms):
            if norm in banned:
                banned_label=FRANCE_BANNED_TEAM if team_mode=="national" else REAL_HELPER_TEAM
                raise ValueError(f"{banned_label} jest banned 🚫")
            is_real=(norm in {"real","real madrid","real madryt","rma"} or "real madrid" in norm or "real madryt" in norm)
            if is_real and real_helper_available(game_version,team_mode):
                if bool(flags[i]):
                    raise ValueError("Real Madryt jako pomoc jest dostępny tylko dla gracza z „Gra za kasę = NIE”.")
                teams[i]=REAL_HELPER_TEAM
        norms=[self._norm_team_name(x) for x in teams]
        if two_leg and real_helper_available(game_version,team_mode) and self._norm_team_name(REAL_HELPER_TEAM) in norms: raise ValueError("W dwumeczu pomoc Real Madryt nie jest dostępna — obaj gracze zmieniają drużyny.")
        if norms[0]==norms[1]: raise ValueError("W meczu 1 vs 1 wybierz dwie różne drużyny.")
        # If either player opts out, the duel is automatically free. No one-sided stake.
        effective_stake=float(stake_per_player or 0) if all(bool(x) for x in flags) else 0.0
        tid=str(uuid.uuid4());rng=random.SystemRandom()
        with self.connect() as conn:
            pids=[self._get_or_create_player_conn(conn,n) for n in clean]
            draw={"slots":{"A":pids[0],"B":pids[1]}}
            helper_ids=[pids[i] for i,t in enumerate(teams)
                        if self._norm_team_name(t)==self._norm_team_name(REAL_HELPER_TEAM)
                        and real_helper_available(game_version,team_mode)]
            extra={"stake_per_player":self._stake_cents(effective_stake)/100,"cash_player_ids":pids if effective_stake>0 else [],
                   "cash_player_names":clean if effective_stake>0 else [],"is_duel":True,"two_leg":bool(two_leg),"game_version":game_version,
                   "team_mode":team_mode,"real_helper_player_ids":helper_ids,
                   "fc27_real_banned":bool(real_banned)}
            self._setting_set_conn(conn,CURRENT_KEY,tid); self._setting_set_conn(conn,LAST_STAKE_KEY,f"{extra['stake_per_player']:.2f}")
            conn.execute(self._sql("INSERT INTO tournaments (id,status,phase,is_test,is_current,game_version,groups_revealed,created_at) VALUES (?,'active','active',?,0,?,0,?)"),(tid,int(is_test),game_version,now_iso()))
            for i,(pid,team) in enumerate(zip(pids,teams),1):
                conn.execute(self._sql("INSERT INTO tournament_players (tournament_id,player_id,team,team_reveal_order,team_revealed,group_name,tie_order) VALUES (?,?,?,?,1,'',?)"),(tid,pid,team,i,i))
            conn.execute(self._sql("INSERT INTO flex_tournament_meta (tournament_id,player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count) VALUES (?,?,?,?,?,?,1,0)"),(tid,2,'duel1v1',json.dumps(teams,ensure_ascii=False),json.dumps(draw),json.dumps(extra,ensure_ascii=False)))
            plan=schedule_for_format(draw,'duel1v1',extra,rng)
            for item in plan:
                conn.execute(self._sql("INSERT INTO matches (id,tournament_id,match_no,stage,group_name) VALUES (?,?,?,?,?)"),(str(uuid.uuid4()),tid,item['match_no'],item['stage'],item['group_name']))
                conn.execute(self._sql("INSERT INTO flex_match_sources (tournament_id,match_no,home_source,away_source) VALUES (?,?,?,?)"),(tid,item['match_no'],item['home'],item['away']))
            self._resolve_all_conn(conn,tid,'duel1v1')
        return tid

    def set_test_mode(self, tid: str, is_test: bool) -> None:
        """Switch an existing tournament between test and official classification.

        Official statistics are query-time based on tournaments.is_test, so changing this
        flag is enough even after completion. Existing results, bracket and scorer data
        are never touched.
        """
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT id FROM tournaments WHERE id=?",(tid,))
            if not t: raise ValueError("Nie znaleziono turnieju.")
            conn.execute(self._sql("UPDATE tournaments SET is_test=? WHERE id=?"),(int(bool(is_test)),tid))

    def current_tournament(self) -> dict | None:
        with self.connect() as conn:
            tid = self._setting_get_conn(conn, CURRENT_KEY)
            if not tid: return None
            t = self._fetchone(conn, "SELECT * FROM tournaments WHERE id = ?", (tid,))
            if not t:
                self._setting_set_conn(conn, CURRENT_KEY, "")
                return None
            meta = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id = ?", (tid,))
            if not meta: return None
            extra=json.loads(meta.get("extra_json") or "{}")
            t.update({"player_count": int(meta["player_count"]), "format_key": meta["format_key"], "draw_revealed": int(meta["draw_revealed"]), "redraw_count": int(meta["redraw_count"]), "stake_per_player": float(extra.get("stake_per_player") or 0)})
            return t

    def tournament_players(self, tid: str) -> list[dict]:
        with self.connect() as conn:
            return self._fetchall(conn, """SELECT tp.*,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order""", (tid,))

    def tournament_live_scorers(self, tid: str, limit: int = 3) -> list[dict]:
        """Top entered scorers for the currently viewed event."""
        with self.connect() as conn:
            rows=self._fetchall(conn,"""SELECT scorer_name,SUM(goals) AS goals
                FROM match_scorers WHERE tournament_id=?
                GROUP BY scorer_name ORDER BY SUM(goals) DESC,scorer_name""",(tid,))
        return [{"name":str(r.get("scorer_name") or "?"),"goals":int(r.get("goals") or 0)} for r in rows[:max(1,int(limit or 3))]]

    def tournament_live_dashboard(self, tid: str) -> dict:
        """Compact live counters for the TV AUTO dashboard of one tournament.

        Score-based counters work for every played match. Event counters use only
        detailed EA FC match_events, so older/manual-only matches are never guessed.
        The technical +1 Winners Bracket advantage in a DE Grand Final is excluded
        from the real-goal total and from the highest-scoring-match calculation.
        """
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)) or {}
            fmt=str(meta.get("format_key") or "")
            matches=self._fetchall(conn,"""SELECT m.match_no,m.stage,m.home_score,m.away_score,m.match_status,
                       hp.name AS home_name,ap.name AS away_name
                FROM matches m
                LEFT JOIN players hp ON hp.id=m.home_player_id
                LEFT JOIN players ap ON ap.id=m.away_player_id
                WHERE m.tournament_id=? AND m.home_score IS NOT NULL
                ORDER BY m.match_no""",(tid,))
            events=self._fetchall(conn,"""SELECT me.tournament_id,me.match_no,me.event_type,me.synthetic_de,me.minute,
                       me.actor_player_id,me.footballer_name,me.normalized_footballer
                FROM match_events me
                JOIN matches m ON m.tournament_id=me.tournament_id AND m.match_no=me.match_no
                WHERE me.tournament_id=? AND m.home_score IS NOT NULL
                ORDER BY me.match_no,me.event_order,me.id""",(tid,))

        def real_score(m: dict) -> tuple[int,int]:
            hs=int(m.get("home_score") or 0); ass=int(m.get("away_score") or 0)
            if fmt.startswith("double") and str(m.get("stage") or "")=="FINAL":
                hs=max(0,hs-1)
            return hs,ass

        forfeits=sum(1 for m in matches if self._is_forfeit(m))
        stat_matches=[m for m in matches if not self._is_forfeit(m)]
        played=len(stat_matches)
        total_goals=0
        highest=None
        for m in stat_matches:
            hs,ass=real_score(m); total=hs+ass; total_goals+=total
            candidate={
                "match_no":int(m.get("match_no") or 0),
                "home_name":str(m.get("home_name") or "?"),
                "away_name":str(m.get("away_name") or "?"),
                "home_score":hs,"away_score":ass,"goals":total,
            }
            if highest is None or (total,int(m.get("match_no") or 0))>(highest["goals"],highest["match_no"]):
                highest=candidate

        counters={"penalties_awarded":0,"yellow_cards":0,"red_cards":0,"own_goals":0,"extra_time_goals":0}
        detailed_match_nos=set()
        events_for_stats=self._events_with_derived_second_yellow_reds(events)
        for e in events_for_stats:
            detailed_match_nos.add(int(e.get("match_no") or 0))
            et=str(e.get("event_type") or "")
            synthetic=bool(int(e.get("synthetic_de") or 0))
            if et in {"penalty_goal","penalty_miss"}: counters["penalties_awarded"]+=1
            if et=="yellow_card": counters["yellow_cards"]+=1
            if et=="red_card": counters["red_cards"]+=1
            if et=="own_goal" and not synthetic: counters["own_goals"]+=1
            try: minute=int(e.get("minute") or 0)
            except Exception: minute=0
            if et in {"normal_goal","penalty_goal","own_goal"} and not synthetic and minute>90:
                counters["extra_time_goals"]+=1

        return {
            "matches_played":played,
            "forfeit_count":forfeits,
            "decided_matches":played+forfeits,
            "goals":total_goals,
            "goals_per_match":round(total_goals/played,2) if played else 0.0,
            "detailed_matches":len(detailed_match_nos),
            "highest_scoring_match":highest,
            **counters,
        }

    def match_scorers(self, tid: str, match_no: int) -> list[dict]:
        """Entered scorers for one match, grouped by side for schedule/history details."""
        with self.connect() as conn:
            rows=self._fetchall(conn,"""SELECT side,team_name,scorer_name,goals
                FROM match_scorers WHERE tournament_id=? AND match_no=?
                ORDER BY CASE WHEN side='home' THEN 0 ELSE 1 END,goals DESC,scorer_name""",(tid,int(match_no)))
        return [{"side":str(r.get("side") or ""),"team_name":str(r.get("team_name") or ""),
                 "scorer_name":str(r.get("scorer_name") or "?"),"goals":int(r.get("goals") or 0)} for r in rows]

    def meta(self, tid: str) -> dict:
        with self.connect() as conn:
            r = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id=?", (tid,))
            if not r: raise ValueError("Brak konfiguracji turnieju.")
            r["draw"] = json.loads(r["draw_json"]); r["extra"] = json.loads(r["extra_json"]); r["team_pool"] = json.loads(r["team_pool_json"])
            return r

    def _meta_extra_conn(self, conn, tid: str) -> tuple[dict, dict]:
        meta = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id=?", (tid,))
        if not meta: raise ValueError("Brak konfiguracji turnieju.")
        extra = json.loads(meta["extra_json"] or "{}")
        return meta, extra

    def _publish_live_event_conn(self, conn, tid: str, kind: str, payload: dict | None = None) -> dict:
        """Persist a short-lived broadcast event for the Streamlit TV screen.

        Events are deliberately separate from tournament state.  A TV client may poll
        less frequently than the phone clicks; keeping a small queue means it can play
        every draw animation in order instead of seeing only the final DB state.
        """
        event={
            "id":str(uuid.uuid4()),
            "tournament_id":str(tid),
            "kind":str(kind),
            "payload":payload or {},
            "created_at":now_iso(),
        }
        conn.execute(self._sql("INSERT INTO flex_live_events (id,tournament_id,kind,payload_json,created_at) VALUES (?,?,?,?,?)"),
                     (event["id"],str(tid),event["kind"],json.dumps(event["payload"],ensure_ascii=False),event["created_at"]))
        # Retain a generous queue; cleanup is intentionally simple and portable across
        # SQLite/PostgreSQL.  This also prevents a long-running install growing forever.
        old=self._fetchall(conn,"SELECT id FROM flex_live_events WHERE tournament_id=? ORDER BY created_at DESC",(tid,))
        for row in old[80:]:
            conn.execute(self._sql("DELETE FROM flex_live_events WHERE id=?"),(row["id"],))
        return event

    def publish_live_event(self, tid: str, kind: str, payload: dict | None = None) -> dict:
        with self.connect() as conn:
            return self._publish_live_event_conn(conn,tid,kind,payload)

    def _hydrate_structure_preview(self, format_key: str, draw: dict, names: dict[str,str]) -> list[dict]:
        out=[]
        for row in structure_match_preview(format_key,draw):
            item={k:v for k,v in row.items() if k not in ("home","away")}
            for side in ("home","away"):
                src=row.get(side)
                if not src:
                    item[side]=None; continue
                if src.get("kind")=="player":
                    pid=str(src.get("player_id") or "")
                    item[side]={**src,"name":names.get(pid,"?")}
                else:
                    item[side]={**src,"name":str(src.get("label") or "?")}
            out.append(item)
        return out

    def _structure_live_payload_conn(self, conn, tid: str, format_key: str, draw: dict, redraw_count: int = 0) -> dict:
        rows=self._fetchall(conn,"""SELECT tp.player_id,p.name FROM tournament_players tp
            JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?""",(tid,))
        names={str(r.get("player_id")):str(r.get("name") or "?") for r in rows}
        slots=draw.get("slots") or {}
        items=[{"slot":str(slot),"player_id":str(pid),"name":names.get(str(pid),"?")} for slot,pid in slots.items()]
        preview=self._hydrate_structure_preview(format_key,draw,names)
        return {"format_key":str(format_key),"items":items,"preview":preview,"redraw_count":int(redraw_count or 0)}

    def tv_feed(self, tid: str, limit: int = 40) -> dict:
        """Lightweight feed used by the browser-side TV synchronizer."""
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT id,status,phase,is_test,created_at,completed_at FROM tournaments WHERE id=?",(tid,))
            if not t: return {"tournament":None,"events":[]}
            meta=self._fetchone(conn,"SELECT player_count,format_key,team_pool_json,draw_json,extra_json,draw_revealed,redraw_count FROM flex_tournament_meta WHERE tournament_id=?",(tid,)) or {}
            players=self._fetchall(conn,"""SELECT tp.player_id,tp.team,tp.team_reveal_order,tp.team_revealed,tp.group_name,p.name
                FROM tournament_players tp JOIN players p ON p.id=tp.player_id
                WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order""",(tid,))
            rows=self._fetchall(conn,"SELECT id,kind,payload_json,created_at FROM flex_live_events WHERE tournament_id=? ORDER BY created_at DESC",(tid,))[:max(1,min(int(limit),80))]
            remaining_wheel_pool=self._remaining_wheel_pool_conn(conn,tid) if str(t.get("phase") or "")=="team_draw" else []
        events=[]
        for r in reversed(rows):
            try: payload=json.loads(r.get("payload_json") or "{}")
            except Exception: payload={}
            events.append({"id":r.get("id"),"kind":r.get("kind"),"payload":payload,"created_at":r.get("created_at")})
        try: extra=json.loads(meta.get("extra_json") or "{}")
        except Exception: extra={}
        try: draw=json.loads(meta.get("draw_json") or "{}")
        except Exception: draw={}
        try: pool=json.loads(meta.get("team_pool_json") or "[]")
        except Exception: pool=[]
        return {
            "tournament":{**t,"player_count":int(meta.get("player_count") or 0),"format_key":meta.get("format_key") or ""},
            "players":players,
            "meta":{"team_pool":pool,"remaining_wheel_pool":remaining_wheel_pool,"draw":draw,"draw_revealed":bool(int(meta.get("draw_revealed") or 0)),"redraw_count":int(meta.get("redraw_count") or 0),"extra":extra},
            "events":events,
        }

    def reveal_draft_order(self, tid: str) -> None:
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT phase FROM tournaments WHERE id=?",(tid,))
            if not t or t["phase"]!="draft_order": raise ValueError("Losowanie kolejności nie jest już dostępne.")
            meta,extra=self._meta_extra_conn(conn,tid)
            extra["draft_order_revealed"]=True
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            players=self._fetchall(conn,"SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order",(tid,))
            self._publish_live_event_conn(conn,tid,"draft_order",{"players":[{"player_id":x.get("player_id"),"name":x.get("name")} for x in players],"redraw_count":int(extra.get("draft_redraw_count") or 0)})

    def reroll_draft_order(self, tid: str) -> None:
        rng=random.SystemRandom()
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT phase FROM tournaments WHERE id=?",(tid,))
            if not t or t["phase"]!="draft_order": raise ValueError("Kolejność jest już zamknięta.")
            picked=self._fetchone(conn,"SELECT COUNT(*) AS c FROM tournament_players WHERE tournament_id=? AND team_revealed=1",(tid,))
            if picked and int(picked["c"]): raise ValueError("Draft drużyn już się rozpoczął.")
            rows=self._fetchall(conn,"SELECT player_id FROM tournament_players WHERE tournament_id=? ORDER BY team_reveal_order",(tid,))
            pids=[r["player_id"] for r in rows]; old=pids.copy()
            meta,extra=self._meta_extra_conn(conn,tid)
            carry=extra.get("cross_tournament_priority") or {}
            placements=carry.get("placement_by_player_id") or {}
            current_count=len(pids)
            for _ in range(30):
                pids=weighted_draft_order(old,placements,carry.get("source_player_count"),current_count,rng)
                if pids!=old: break
            for i,pid in enumerate(pids,1):
                conn.execute(self._sql("UPDATE tournament_players SET team_reveal_order=?,tie_order=? WHERE tournament_id=? AND player_id=?"),(i,i,tid,pid))
            meta,extra=self._meta_extra_conn(conn,tid)
            extra["draft_order_revealed"]=True
            extra["draft_redraw_count"]=int(extra.get("draft_redraw_count",0))+1
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            players=self._fetchall(conn,"SELECT tp.*,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order",(tid,))
            self._publish_live_event_conn(conn,tid,"draft_order",{"players":[{"player_id":x.get("player_id"),"name":x.get("name")} for x in players],"redraw_count":int(extra["draft_redraw_count"])})
            return {"players":players,"redraw_count":int(extra["draft_redraw_count"])}

    def confirm_draft_order(self, tid: str) -> None:
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT phase FROM tournaments WHERE id=?",(tid,))
            if not t or t["phase"]!="draft_order": raise ValueError("Kolejność jest już zatwierdzona.")
            meta,extra=self._meta_extra_conn(conn,tid)
            if not extra.get("draft_order_revealed"): raise ValueError("Najpierw wylosuj kolejność.")
            conn.execute(self._sql("UPDATE tournaments SET phase='team_draft' WHERE id=?"),(tid,))

    @staticmethod
    def _norm_team_name(value: str) -> str:
        return " ".join(str(value or "").strip().casefold().replace("ł","l").split())

    def _remaining_wheel_pool_conn(self, conn, tid: str) -> list[str]:
        """Technical wheel slots still visible for the next spin.

        Normal tournaments have one technical slot per player. FC27 3–5 player
        tournaments deliberately keep the full six-sector pool; sectors assigned
        to no player stay visible until the last real player has drawn and then
        simply remain unused.
        """
        meta=self._fetchone(conn,"SELECT team_pool_json,extra_json FROM flex_tournament_meta WHERE tournament_id=?",(tid,)) or {}
        extra=json.loads(meta.get("extra_json") or "{}")
        if extra.get("partial_wheel_pool"):
            pool=[str(x) for x in json.loads(meta.get("team_pool_json") or "[]") if str(x or "").strip()]
            slot_map={str(k):str(v) for k,v in (extra.get("wheel_slot_by_player_id") or {}).items()}
            rows=self._fetchall(conn,"SELECT player_id,team_revealed FROM tournament_players WHERE tournament_id=?",(tid,))
            consumed=[]
            for r in rows:
                if not int(r.get("team_revealed") or 0):
                    continue
                slot=slot_map.get(str(r.get("player_id") or ""))
                if slot:
                    consumed.append(slot)
            remaining=pool.copy()
            for slot in consumed:
                try: remaining.remove(slot)
                except ValueError: pass
            return remaining
        rows=self._fetchall(conn,"""SELECT team FROM tournament_players
            WHERE tournament_id=? AND team_revealed=0
            ORDER BY team_reveal_order""",(tid,))
        return [str(r.get("team") or "") for r in rows if str(r.get("team") or "").strip()]

    def remaining_wheel_pool(self, tid: str) -> list[str]:
        with self.connect() as conn:
            return self._remaining_wheel_pool_conn(conn,tid)

    def available_wildcard_suggestions(self, tid: str) -> list[str]:
        """Unused Wild Card suggestions for this tournament in its version/mode ranking."""
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT game_version FROM tournaments WHERE id=?",(tid,)) or {}
            _meta,extra=self._meta_extra_conn(conn,tid)
            game_version=normalize_game_version(t.get("game_version"))
            team_mode=effective_team_mode(game_version,extra.get("team_mode") or "clubs")
            picked=self._fetchall(conn,"SELECT team FROM tournament_players WHERE tournament_id=? AND team<>''",(tid,))
        real_banned=bool(extra.get("fc27_real_banned")) if game_version=="FC27" and team_mode=="clubs" else False
        suggestions=self.wildcard_team_suggestions(game_version,team_mode,real_banned)
        used={self._norm_team_name(r.get("team") or "") for r in picked}
        return [x for x in suggestions if self._norm_team_name(x) not in used]

    def available_draft_teams(self, tid: str) -> list[str]:
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT team_pool_json FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not meta: return []
            pool=json.loads(meta["team_pool_json"]); fixed=[x for x in pool if not is_wildcard_slot(x)]
            picked=self._fetchall(conn,"SELECT team FROM tournament_players WHERE tournament_id=? AND team_revealed=1",(tid,))
            picked_names=[r["team"] for r in picked]
            fixed_norm={self._norm_team_name(x):x for x in fixed}; used_fixed={self._norm_team_name(x) for x in picked_names if self._norm_team_name(x) in fixed_norm}
            out=[x for x in fixed if self._norm_team_name(x) not in used_fixed]
            # Wild Card is deliberately reusable in 3–5 player drafts. The concrete
            # chosen club must still be unique and then disappears from suggestions.
            out.append("🃏 Wild Card")
            return out

    def draft_pick(self, tid: str, player_id: str, slot: str, wildcard_name: str = "") -> bool:
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT phase FROM tournaments WHERE id=?",(tid,))
            if not t or t["phase"]!="team_draft": raise ValueError("Draft drużyn nie jest aktywny.")
            current=self._fetchone(conn,"SELECT player_id FROM tournament_players WHERE tournament_id=? AND team_revealed=0 ORDER BY team_reveal_order LIMIT 1",(tid,))
            if not current: return True
            if current["player_id"]!=player_id: raise ValueError("Teraz wybiera inny gracz.")
            meta=self._fetchone(conn,"SELECT team_pool_json FROM flex_tournament_meta WHERE tournament_id=?",(tid,)); pool=json.loads(meta["team_pool_json"])
            fixed=[x for x in pool if not is_wildcard_slot(x)]
            picked=self._fetchall(conn,"SELECT team FROM tournament_players WHERE tournament_id=? AND team_revealed=1",(tid,)); picked_names=[r["team"] for r in picked]
            picked_norm={self._norm_team_name(x) for x in picked_names}
            is_wild=(str(slot)=="🃏 Wild Card" or is_wildcard_slot(slot))
            if is_wild:
                team=self._validate_wildcard_team_conn(conn,tid,wildcard_name,player_id)
            else:
                if slot not in fixed: raise ValueError("Nieprawidłowy wybór drużyny.")
                if self._norm_team_name(slot) in picked_norm: raise ValueError("Ta drużyna została już wybrana.")
                team=slot
            conn.execute(self._sql("UPDATE tournament_players SET team=?,team_revealed=1 WHERE tournament_id=? AND player_id=?"),(team,tid,player_id))
            prow=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(player_id,)) or {}
            self._publish_live_event_conn(conn,tid,"draft_pick",{"player_id":player_id,"name":prow.get("name") or "?","team":team})
            left=self._fetchone(conn,"SELECT COUNT(*) AS c FROM tournament_players WHERE tournament_id=? AND team_revealed=0",(tid,))
            finished=not left or int(left["c"])==0
            if finished: conn.execute(self._sql("UPDATE tournaments SET phase='structure_draw' WHERE id=?"),(tid,))
            return finished

    def reveal_next_team(self, tid: str) -> dict | None:
        with self.connect() as conn:
            # One state query instead of separate meta + player queries. This path is
            # hit on every wheel click, so keeping it short matters for perceived speed.
            row=self._fetchone(conn,"""SELECT tp.player_id,tp.team,p.name,fm.extra_json,fm.team_pool_json
                FROM tournament_players tp
                JOIN players p ON p.id=tp.player_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=tp.tournament_id
                WHERE tp.tournament_id=? AND tp.team_revealed=0
                ORDER BY tp.team_reveal_order LIMIT 1""",(tid,))
            if not row: return None
            remaining=self._fetchone(conn,"SELECT COUNT(*) AS c FROM tournament_players WHERE tournament_id=? AND team_revealed=0",(tid,)) or {}
            extra=json.loads(row.get("extra_json") or "{}")
            # Snapshot the wheel *before* this reveal. With FC27 partial wheels the
            # final real player can still have several sectors available, so the
            # no-spin shortcut is allowed only when exactly one sector remains.
            pool=self._remaining_wheel_pool_conn(conn,tid)
            last_assignment=int(remaining.get("c") or 0)==1 and len(pool)==1
            pending=extra.get("pending_wildcard")
            if pending: return {**pending,"wheel_team":pending.get("team"),"pool":pool,"wildcard":True,"auto_assigned":last_assignment}
            if is_wildcard_slot(row.get("team")):
                pending={"player_id":row["player_id"],"name":row["name"],"team":row["team"],"auto_assigned":last_assignment}
                extra["pending_wildcard"]=pending
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
                payload={"player_id":row["player_id"],"name":row["name"],"wheel_team":row["team"],"team":"🃏 Wild Card","pool":pool,"wildcard":True,"auto_assigned":last_assignment}
                self._publish_live_event_conn(conn,tid,"team_auto_wildcard" if last_assignment else "team_wheel",payload)
                return {**pending,"wheel_team":row["team"],"pool":pool,"wildcard":True,"auto_assigned":last_assignment}
            conn.execute(self._sql("UPDATE tournament_players SET team_revealed=1 WHERE tournament_id=? AND player_id=?"),(tid,row["player_id"]))
            payload={"player_id":row["player_id"],"name":row["name"],"wheel_team":row["team"],"team":row["team"],"pool":pool,"wildcard":False,"auto_assigned":last_assignment}
            self._publish_live_event_conn(conn,tid,"team_auto_assign" if last_assignment else "team_wheel",payload)
            return {"player_id":row["player_id"],"name":row["name"],"team":row["team"],"wheel_team":row["team"],"pool":pool,"wildcard":False,"auto_assigned":last_assignment}

    def pending_wildcard(self, tid: str) -> dict | None:
        with self.connect() as conn:
            _meta,extra=self._meta_extra_conn(conn,tid)
            p=extra.get("pending_wildcard")
            return {**p,"wildcard":True} if p else None

    def confirm_wildcard_team(self, tid: str, player_id: str, team_name: str) -> str:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid); pending=extra.get("pending_wildcard")
            if not pending or pending.get("player_id")!=player_id: raise ValueError("Nie ma aktywnego wyboru Wild Card dla tego gracza.")
            team=self._validate_wildcard_team_conn(conn,tid,team_name,player_id)
            conn.execute(self._sql("UPDATE tournament_players SET team=?,team_revealed=1 WHERE tournament_id=? AND player_id=?"),(team,tid,player_id))
            extra.pop("pending_wildcard",None)
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            prow=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(player_id,)) or {}
            self._publish_live_event_conn(conn,tid,"wildcard_confirm",{"player_id":player_id,"name":prow.get("name") or "?","team":team})
            return team

    def start_structure_draw(self, tid: str) -> None:
        with self.connect() as conn:
            left = self._fetchone(conn, "SELECT COUNT(*) AS c FROM tournament_players WHERE tournament_id=? AND team_revealed=0", (tid,))
            if left and int(left["c"]) > 0: raise ValueError("Najpierw zakończ losowanie drużyn.")
            conn.execute(self._sql("UPDATE tournaments SET phase='structure_draw' WHERE id=?"), (tid,))
            self._publish_live_event_conn(conn,tid,"stage",{"phase":"structure_draw","title":"Losowanie struktury turnieju"})

    def _apply_draw_groups_conn(self, conn, tid: str, format_key: str, draw: dict) -> None:
        # Reset group metadata first.
        conn.execute(self._sql("UPDATE tournament_players SET group_name='', tie_order=team_reveal_order WHERE tournament_id=?"), (tid,))
        if format_key in ("groups6", "groups6_full", "groups7", "groups7_sf", "groups8_sf", "groups8_barrage", "groups9_final4", "groups9_barrage_final3", "groups9_top8", "groups10_sf"):
            groups=("A","B","C") if format_key.startswith("groups9_") else ("A","B")
            for g in groups:
                members = group_members(draw, g)
                for i,pid in enumerate(members,1):
                    conn.execute(self._sql("UPDATE tournament_players SET group_name=?, tie_order=? WHERE tournament_id=? AND player_id=?"), (g,i,tid,pid))
        elif format_key in ("league3_final", "league4_final", "league5_final"):
            for i,pid in enumerate(draw["slots"].values(),1):
                conn.execute(self._sql("UPDATE tournament_players SET group_name='L', tie_order=? WHERE tournament_id=? AND player_id=?"), (i,tid,pid))

    def reveal_structure(self, tid: str) -> None:
        # Fast reveal path: the animation already has draw_json in memory. Group/table
        # metadata is only needed once the structure is accepted, so don't perform
        # 6–8 remote UPDATEs before the reveal animation can start.
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT format_key,draw_json,redraw_count FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not meta: raise ValueError("Brak konfiguracji turnieju.")
            conn.execute(self._sql("UPDATE flex_tournament_meta SET draw_revealed=1 WHERE tournament_id=?"), (tid,))
            draw=json.loads(meta.get("draw_json") or "{}")
            self._publish_live_event_conn(conn,tid,"structure_draw",self._structure_live_payload_conn(conn,tid,meta.get("format_key") or "",draw,int(meta.get("redraw_count") or 0)))

    def reroll_structure(self, tid: str) -> None:
        rng = random.SystemRandom()
        with self.connect() as conn:
            meta = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id=?", (tid,))
            t = self._fetchone(conn, "SELECT is_test FROM tournaments WHERE id=?", (tid,))
            rows = self._fetchall(conn, "SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order", (tid,))
            pids = [r["player_id"] for r in rows]
            names = [r["name"] for r in rows]
            old = json.loads(meta["draw_json"]); new = old
            for _ in range(50):
                cand = build_draw(pids, meta["format_key"], rng)
                if draw_signature(cand) != draw_signature(old): new = cand; break
            # Re-read carry-over fairness using the tournament's current Test/Official
            # status, so correcting a mistaken status before the start also corrects
            # the next reroll's BYE weighting and opening-order context.
            carry=self._cross_tournament_priority_conn(conn,names,pids,bool(int((t or {}).get("is_test") or 0)))
            previous_extra=json.loads(meta.get("extra_json") or "{}")
            extra = self._extra_for_format(meta["format_key"], rng)
            for key in ("stake_per_player","cash_player_ids","cash_player_names","team_rating_snapshot","cash_settled","cash_settled_at"):
                if key in previous_extra: extra[key]=previous_extra.get(key)
            extra["stake_per_player"]=float(previous_extra.get("stake_per_player") or 0)
            if carry:
                new=apply_cross_tournament_bye_priority(new,meta["format_key"],carry.get("priority_by_player_id") or {},rng,carry.get("new_player_ids") or [])
                new=apply_de_playin_priority(new,meta["format_key"],carry.get("placement_by_player_id") or {},rng,carry.get("new_player_ids") or [])
                extra["cross_tournament_priority"]=carry
            conn.execute(self._sql("UPDATE flex_tournament_meta SET draw_json=?,extra_json=?,draw_revealed=1,redraw_count=redraw_count+1 WHERE tournament_id=?"), (json.dumps(new),json.dumps(extra),tid))
            new_count=int(meta.get("redraw_count") or 0)+1
            self._publish_live_event_conn(conn,tid,"structure_draw",self._structure_live_payload_conn(conn,tid,meta["format_key"],new,new_count))
            # As above, defer group metadata writes until the draw is accepted.
            return {"draw":new,"redraw_count":new_count,"format_key":meta["format_key"]}

    def confirm_structure(self, tid: str) -> None:
        rng = random.SystemRandom()
        with self.connect() as conn:
            meta = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id=?", (tid,))
            if not int(meta["draw_revealed"]): raise ValueError("Najpierw wykonaj losowanie.")
            draw = json.loads(meta["draw_json"]); extra = json.loads(meta["extra_json"])
            # Persist group/league membership only now, after the user accepts the draw.
            self._apply_draw_groups_conn(conn, tid, meta["format_key"], draw)
            t = self._fetchone(conn, "SELECT is_test FROM tournaments WHERE id=?", (tid,))
            rows = self._fetchall(conn, "SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order", (tid,))
            pids=[r["player_id"] for r in rows]; names=[r["name"] for r in rows]
            carry_info=self._cross_tournament_priority_conn(conn,names,pids,bool(int((t or {}).get("is_test") or 0)))
            if carry_info: extra["cross_tournament_priority"]=carry_info
            else: extra.pop("cross_tournament_priority",None)
            plan = schedule_for_format(draw, meta["format_key"], extra, rng)
            carry=(carry_info.get("priority_by_player_id") or {}) if carry_info else {}
            preferred=optimize_opening_order(
                plan,carry,rng,
                (carry_info.get("new_player_ids") or []) if carry_info else [],
                (carry_info.get("previous_finalist_player_ids") or []) if carry_info else [],
            ) if carry else [dict(x) for x in plan]
            extra["match_play_order"]=[int(x["match_no"]) for x in preferred]
            # Smart scheduler changes only the order among matches that are already legal/ready.
            # It never changes pairings or bracket sources. Rest/fatigue fairness is global:
            # every format benefits whenever 2+ legal matches are simultaneously ready.
            # With only one ready match the scheduler is a no-op, so deterministic brackets
            # and forced dependencies remain untouched.
            extra["smart_scheduler"]=True
            extra["scheduler_tiebreak"]={str(int(x["match_no"])):rng.random() for x in plan}
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            conn.execute(self._sql("DELETE FROM matches WHERE tournament_id=?"), (tid,))
            conn.execute(self._sql("DELETE FROM flex_match_sources WHERE tournament_id=?"), (tid,))
            for item in plan:
                conn.execute(self._sql("INSERT INTO matches (id,tournament_id,match_no,stage,group_name) VALUES (?,?,?,?,?)"), (str(uuid.uuid4()),tid,item["match_no"],item["stage"],item["group_name"]))
                conn.execute(self._sql("INSERT INTO flex_match_sources (tournament_id,match_no,home_source,away_source) VALUES (?,?,?,?)"), (tid,item["match_no"],item["home"],item["away"]))
            conn.execute(self._sql("UPDATE tournaments SET phase='active' WHERE id=?"), (tid,))
            self._resolve_all_conn(conn, tid, meta["format_key"])
            self._publish_live_event_conn(conn,tid,"tournament_start",{"format_key":meta["format_key"]})

    def _matches_conn(self, conn, tid: str) -> list[dict]:
        rows=self._fetchall(conn, """SELECT m.*, hp.name home_name, ap.name away_name, CASE WHEN m.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN m.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team,
                   fms.home_source, fms.away_source
            FROM matches m LEFT JOIN players hp ON hp.id=m.home_player_id LEFT JOIN players ap ON ap.id=m.away_player_id
            LEFT JOIN tournament_players htp ON htp.tournament_id=m.tournament_id AND htp.player_id=m.home_player_id
            LEFT JOIN tournament_players atp ON atp.tournament_id=m.tournament_id AND atp.player_id=m.away_player_id
            LEFT JOIN flex_match_sources fms ON fms.tournament_id=m.tournament_id AND fms.match_no=m.match_no
            WHERE m.tournament_id=? ORDER BY m.match_no""", (tid,))
        if rows and rows[0].get('stage')=='DUEL_LEG1' and len(rows)==2:
            first=rows[0];rows[1]['aggregate_offset']=(int(first['home_score'])-int(first['away_score'])) if first.get('home_score') is not None else None
            rows[1]['first_leg_home_score']=first.get('home_score');rows[1]['first_leg_away_score']=first.get('away_score')
        # Keep the *drawn* route visible even before a symbolic W/L source resolves.
        # This is what makes the bracket match the phone/TV draw instead of falling
        # back to a generic static description such as "czeka na rozstrzygnięcie".
        for m in rows:
            if not m.get("home_player_id"):
                m["home_source_display"]=self._source_label_only_conn(conn,tid,str(m.get("home_source") or ""))
            if not m.get("away_player_id"):
                m["away_source_display"]=self._source_label_only_conn(conn,tid,str(m.get("away_source") or ""))
        return rows

    def matches(self, tid: str) -> list[dict]:
        with self.connect() as conn: return self._matches_conn(conn,tid)

    def setup_bundle(self, tid: str) -> dict:
        """Lightweight state for pre-tournament draw screens (no matches query)."""
        with self.connect() as conn:
            t = self._fetchone(conn, "SELECT * FROM tournaments WHERE id=?", (tid,))
            meta = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id=?", (tid,))
            players = self._fetchall(conn, "SELECT tp.*,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order", (tid,))
            preview=[]
            if meta:
                meta["draw"] = json.loads(meta["draw_json"]); meta["extra"] = json.loads(meta["extra_json"]); meta["team_pool"] = json.loads(meta["team_pool_json"])
                names={str(r.get("player_id")):str(r.get("name") or "?") for r in players}
                preview=self._hydrate_structure_preview(str(meta.get("format_key") or ""),meta.get("draw") or {},names)
            return {"tournament":t,"meta":meta,"players":players,"structure_preview":preview}

    def bundle(self, tid: str) -> dict:
        with self.connect() as conn:
            t = self._fetchone(conn, "SELECT * FROM tournaments WHERE id=?", (tid,))
            meta = self._fetchone(conn, "SELECT * FROM flex_tournament_meta WHERE tournament_id=?", (tid,))
            players = self._fetchall(conn, "SELECT tp.*,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? ORDER BY tp.team_reveal_order", (tid,))
            matches = self._matches_conn(conn,tid)
            if meta:
                meta["draw"] = json.loads(meta["draw_json"]); meta["extra"] = json.loads(meta["extra_json"]); meta["team_pool"] = json.loads(meta["team_pool_json"])
            return {"tournament":t,"meta":meta,"players":players,"matches":matches}

    def _loser_of(self, match: dict | None) -> str | None:
        if not match or not match.get("winner_player_id"): return None
        h,a = match.get("home_player_id"), match.get("away_player_id")
        return a if match["winner_player_id"] == h else h

    @staticmethod
    def _group_advancement_cutoff(format_key: str, group: str) -> int | None:
        """Local qualification boundary for the special last-group-match decider.

        Return only boundaries where one player is definitely IN and the next one is
        definitely OUT of the tournament phase. Formats with cross-group wildcards or
        where everyone advances deliberately return None.
        """
        fmt=str(format_key or ""); g=str(group or "")
        if fmt=="groups6": return 2
        if fmt=="groups7": return 3 if g=="A" else None
        if fmt=="groups7_sf": return 2
        if fmt=="groups8_sf": return 2
        if fmt=="groups8_barrage": return 3
        if fmt=="groups9_barrage_final3": return 2
        if fmt=="groups10_sf": return 2
        return None

    def _group_fair_play_conn(self, conn, tid: str, group: str, extra: dict | None=None, matches: list[dict] | None=None) -> dict[str,int]:
        """Fair-play penalty points from group-stage card events.

        Yellow = 1, red = 3. If the event feed contains a yellow followed by a red
        for the same dismissal, both events naturally total 4. Lower is better.
        """
        players=self._fetchall(conn,"SELECT player_id FROM tournament_players WHERE tournament_id=? AND group_name=?",(tid,group))
        out={str(r["player_id"]):0 for r in players}
        rows=self._fetchall(conn,"""
            SELECT me.actor_player_id,me.event_type,m.match_no,m.played_at
            FROM match_events me
            JOIN matches m ON m.tournament_id=me.tournament_id AND m.match_no=me.match_no
            WHERE me.tournament_id=? AND m.group_name=? AND me.event_type IN ('yellow_card','red_card')
        """,(tid,group))
        if extra is None: _,extra=self._meta_extra_conn(conn,tid)
        frozen=extra.get('historical_event_fair_play') or {}
        active_frozen={}
        if frozen:
            if matches is None: matches=self._fetchall(conn,"SELECT match_no,played_at FROM matches WHERE tournament_id=? AND group_name=? AND home_score IS NOT NULL",(tid,group))
            for m in matches:
                key=str(m['match_no']);saved=frozen.get(key) or {}
                if saved and saved.get('played_at')==str(m.get('played_at') or ''): active_frozen[key]=saved.get('points') or {}
        for r in rows:
            if str(r['match_no']) in active_frozen: continue
            pid=str(r.get("actor_player_id") or "")
            if pid not in out: continue
            out[pid]+=1 if str(r.get("event_type"))=="yellow_card" else 3
        for points in active_frozen.values():
            for pid,value in points.items():
                if pid in out: out[pid]+=int(value)
        return out

    def _group_is_complete_conn(self, conn, tid: str, group: str) -> bool:
        rows=self._fetchall(conn,"SELECT home_score,match_status FROM matches WHERE tournament_id=? AND group_name=?",(tid,group))
        return bool(rows) and all(r.get("home_score") is not None or str(r.get("match_status") or "")=='skipped' for r in rows)

    def _ensure_group_lot_order_conn(self, conn, tid: str, group: str) -> dict[str,int]:
        # Visible/manual tiebreak draws own the final lot now.  This helper remains
        # backward-compatible for old tournaments that already persisted an order.
        _meta,extra=self._meta_extra_conn(conn,tid)
        stored=((extra.get("group_lot_order") or {}).get(group) or {})
        return {str(k):int(v) for k,v in stored.items()} if isinstance(stored,dict) else {}

    def _ensure_cross_group_lot_order_conn(self, conn, tid: str) -> dict[str,int]:
        # Do not silently create a tournament-wide random order.  New tournaments
        # create a visible tiebreak event only when an exact tie actually matters.
        _meta,extra=self._meta_extra_conn(conn,tid)
        stored=extra.get("cross_group_lot_order") or {}
        return {str(k):int(v) for k,v in stored.items()} if isinstance(stored,dict) else {}

    @staticmethod
    def _relevant_group_positions(format_key: str, group: str) -> set[int]:
        fmt=str(format_key or "")
        mapping={
            "league3_final":{1,2},"league4_final":{1,2},"league5_final":{1,2},
            "groups6":{1,2},"groups6_full":{1,2,3},"groups7":{1,2,3},
            "groups7_sf":{1,2},"groups8_sf":{1,2},"groups8_barrage":{1,2,3},
            "groups10_sf":{1,2},"groups9_final4":{1,2},
            "groups9_barrage_final3":{1,2},"groups9_top8":{1,2,3},
        }
        return set(mapping.get(fmt,set()))

    @staticmethod
    def _lot_needed_for_positions(table: list[dict], positions: set[int]) -> list[str]:
        wanted=set(int(x) for x in positions)
        ids=[]
        for idx,row in enumerate(table,1):
            block=[str(x) for x in (row.get("lot_needed_ids") or []) if x]
            if idx in wanted and len(block)>1:
                ids.extend(block)
        return sorted(set(ids))

    def _create_tiebreak_draw_conn(self, conn, tid: str, extra: dict, *, key: str, title: str,
                                   subtitle: str, candidate_ids: list[str], apply_scope: str,
                                   group: str | None = None) -> bool:
        ids=[str(x) for x in candidate_ids if x]
        ids=list(dict.fromkeys(ids))
        if len(ids)<2:return False
        for ev in (extra.get("visible_draws") or []):
            if not ev.get("ack") and str(ev.get("special_kind") or "")==f"tiebreak_{key}":
                return True
        names={str(r["id"]):str(r.get("name") or "?") for r in self._fetchall(conn,"SELECT id,name FROM players")}
        shuffled=ids[:]; random.SystemRandom().shuffle(shuffled)
        selected=[{"player_id":pid,"name":names.get(pid,"?"),"order":i} for i,pid in enumerate(shuffled,1)]
        candidates=[{"player_id":pid,"name":names.get(pid,"?")} for pid in ids]
        event={
            "special_kind":f"tiebreak_{key}","draw_mode":"tiebreak","candidate_count":len(ids),
            "ack":False,"revealed":False,"is_random_draw":True,
            "title":title,"subtitle":subtitle,"candidates":candidates,"selected_order":selected,
            "apply_scope":apply_scope,"group":group,
        }
        extra.setdefault("visible_draws",[]).append(event)
        conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),tid))
        return True

    def _prepare_required_tiebreaks_conn(self, conn, tid: str, fmt: str) -> bool:
        meta,extra=self._meta_extra_conn(conn,tid)
        if any(not ev.get("ack") and ev.get("draw_mode")=="tiebreak" for ev in (extra.get("visible_draws") or [])):
            return True

        def group_check(group: str, label: str) -> bool:
            if not self._group_is_complete_conn(conn,tid,group):return False
            positions=self._relevant_group_positions(fmt,group)
            if not positions:return False
            table=self._table_from_conn(conn,tid,group)
            ids=self._lot_needed_for_positions(table,positions)
            if not ids:return False
            return self._create_tiebreak_draw_conn(
                conn,tid,extra,key=f"{fmt}_{group}",
                title=f"Losowanie rozstrzygające — {label}",
                subtitle="Wszystkie sportowe kryteria są identyczne. Losowanie ustala kolejność potrzebną do dalszej fazy.",
                candidate_ids=ids,apply_scope="group",group=group)

        if fmt in ("league3_final","league4_final","league5_final"):
            if group_check("L","tabela ligowa"):return True
        elif fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf"):
            if all(self._group_is_complete_conn(conn,tid,g) for g in ("A","B")):
                for g in ("A","B"):
                    if group_check(g,f"grupa {g}"):return True
        elif fmt.startswith("groups9_"):
            if all(self._group_is_complete_conn(conn,tid,g) for g in ("A","B","C")):
                for g in ("A","B","C"):
                    if group_check(g,f"grupa {g}"):return True
                tabs={g:self._table_from_conn(conn,tid,g) for g in ("A","B","C")}
                runners=[tabs[g][1] for g in ("A","B","C")]
                thirds=[tabs[g][2] for g in ("A","B","C")]
                def cross_key(r):
                    return (int(r.get("pts",0)),int(r.get("gd",0)),int(r.get("gf",0)),-int(r.get("fair_play",0) or 0))
                def boundary_draw(rows: list[dict], cutoff: int, key: str, title: str) -> bool:
                    ordered=sorted(rows,key=cross_key,reverse=True)
                    if cutoff<=0 or cutoff>=len(ordered):return False
                    boundary=cross_key(ordered[cutoff-1])
                    if cross_key(ordered[cutoff])!=boundary:return False
                    ids=[str(r["player_id"]) for r in ordered if cross_key(r)==boundary]
                    existing={str(k):int(v) for k,v in (extra.get("cross_group_lot_order") or {}).items()}
                    if ids and all(pid in existing for pid in ids): return False
                    return self._create_tiebreak_draw_conn(
                        conn,tid,extra,key=key,title=title,
                        subtitle="Punkty, bilans bramek, gole strzelone i Fair Play są identyczne. O awansie/rozstawieniu decyduje jawne losowanie.",
                        candidate_ids=ids,apply_scope="cross_group")
                if fmt in ("groups9_final4","groups9_top8"):
                    if boundary_draw(runners,1,f"{fmt}_runner","Losowanie — najlepsze 2. miejsce"):return True
                if fmt=="groups9_top8":
                    if boundary_draw(thirds,2,f"{fmt}_third","Losowanie — awans z 3. miejsca"):return True
                if fmt=="groups9_barrage_final3":
                    final3=[m for m in self._matches_conn(conn,tid) if str(m.get("stage") or "")=="FINAL3"]
                    if final3 and all(m.get("home_score") is not None for m in final3):
                        table=self._final3_table_conn(conn,tid)
                        ids=self._lot_needed_for_positions(table,{1,2,3})
                        if ids:
                            return self._create_tiebreak_draw_conn(
                                conn,tid,extra,key="groups9_final3",title="Losowanie rozstrzygające — Final Three",
                                subtitle="Final Three zakończyło się absolutnym remisem. Losowanie ustala końcową kolejność podium.",
                                candidate_ids=ids,apply_scope="final3")
        elif fmt in ("swiss8","swiss10"):
            rows=self._matches_conn(conn,tid)
            swiss=[m for m in rows if str(m.get("stage") or "").startswith("SWISS_")]
            if swiss and all(m.get("home_score") is not None for m in swiss):
                table=self._swiss_table_conn(conn,tid)
                ids=self._lot_needed_for_positions(table,{1,2,3,4})
                if ids:
                    return self._create_tiebreak_draw_conn(
                        conn,tid,extra,key=f"{fmt}_top4",title="Losowanie rozstrzygające — Swiss TOP4",
                        subtitle="Punkty, Buchholz, bilans, gole i H2H nie rozstrzygnęły kolejności TOP4.",
                        candidate_ids=ids,apply_scope="swiss")
        return False

    def _group_match_tiebreak_context_conn(self, conn, tid: str, match_no: int) -> dict:
        m=self._fetchone(conn,"SELECT * FROM matches WHERE tournament_id=? AND match_no=?",(tid,int(match_no)))
        if not m or str(m.get("stage") or "")!="GROUP" or not m.get("group_name"):
            return {"required":False}
        if not m.get("home_player_id") or not m.get("away_player_id") or m.get("home_score") is not None:
            return {"required":False}
        meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)) or {}
        cutoff=self._group_advancement_cutoff(str(meta.get("format_key") or ""),str(m.get("group_name") or ""))
        if not cutoff:
            return {"required":False}
        group=str(m["group_name"])
        others=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? AND group_name=? AND match_no<>? ORDER BY match_no",(tid,group,int(match_no)))
        if any(x.get("home_score") is None and str(x.get("match_status") or "pending")!='skipped' for x in others):
            return {"required":False}
        prows=self._fetchall(conn,"SELECT player_id,tie_order FROM tournament_players WHERE tournament_id=? AND group_name=?",(tid,group))
        ids=[str(x["player_id"]) for x in prows]; ties={str(x["player_id"]):int(x.get("tie_order") or 9999) for x in prows}
        table=group_table(ids,[x for x in others if x.get("home_score") is not None],ties)
        by={str(r["player_id"]):r for r in table}
        h=str(m["home_player_id"]); a=str(m["away_player_id"])
        if h not in by or a not in by:return {"required":False}
        keyh=(int(by[h]["pts"]),int(by[h]["gd"]),int(by[h]["gf"]))
        keya=(int(by[a]["pts"]),int(by[a]["gd"]),int(by[a]["gf"]))
        if keyh!=keya:return {"required":False}
        tied=[pid for pid,r in by.items() if (int(r["pts"]),int(r["gd"]),int(r["gf"]))==keyh]
        if set(tied)!={h,a}:return {"required":False}
        above=sum(1 for r in table if (int(r["pts"]),int(r["gd"]),int(r["gf"]))>keyh)
        if above!=int(cutoff)-1:return {"required":False}
        return {
            "required":True,"group":group,"cutoff":int(cutoff),
            "home_player_id":h,"away_player_id":a,
            "message":"Remis po 90 minutach oznacza dogrywkę. Jeśli po dogrywce nadal będzie remis, o awansie decydują karne.",
        }

    def group_match_tiebreak_context(self, tid: str, match_no: int) -> dict:
        with self.connect() as conn:
            return self._group_match_tiebreak_context_conn(conn,tid,int(match_no))

    def _table_from_conn(self, conn, tid: str, group: str) -> list[dict]:
        players = self._fetchall(conn, "SELECT tp.*,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=? AND tp.group_name=?", (tid,group))
        # Tables must only use their own league/group phase. Knockout matches must never alter an already-finished table.
        matches = [m for m in self._matches_conn(conn,tid) if m.get("group_name") == group]
        ids = [p["player_id"] for p in players]; ties = {p["player_id"]:int(p["tie_order"]) for p in players}; names={p["player_id"]:p["name"] for p in players}; teams={p["player_id"]:p["team"] for p in players}
        lot={};_extra={}
        if group not in ("S","F3"):
            _meta,_extra=self._meta_extra_conn(conn,tid)
            lot=dict(((_extra.get("group_lot_order") or {}).get(group) or {}))
        fair=self._group_fair_play_conn(conn,tid,group,_extra,matches) if group not in ("L","S","F3") else {}
        rows = group_table(ids,matches,ties,fair,lot)
        for r in rows: r["name"]=names[r["player_id"]]; r["team"]=teams[r["player_id"]]
        return rows

    @staticmethod
    def _perfect_matchings(items: list[str]) -> list[list[tuple[str,str]]]:
        items=[str(x) for x in items if x]
        if not items: return [[]]
        a=items[0]; out=[]
        for i in range(1,len(items)):
            b=items[i]
            for rest in Database._perfect_matchings(items[1:i]+items[i+1:]):
                out.append([(a,b)]+rest)
        return out

    def _last_match_no_for_player(self, pid: str, mm: dict[int,dict]) -> int:
        return max([no for no,m in mm.items() if m.get("home_score") is not None and pid in (m.get("home_player_id"),m.get("away_player_id"))] or [0])

    def _last_play_rank_for_player(self, pid: str, mm: dict[int,dict]) -> int:
        """Return recency in *actual* play order (not logical match number).

        Dynamic formats may be deferred/reordered, so ``match_no`` is not a reliable
        proxy for rest.  ``played_at`` is the primary clock; legacy rows without a
        timestamp fall back to match number.  A larger rank means the player played
        more recently.
        """
        played=[m for m in mm.values() if m.get("home_score") is not None]
        played.sort(key=lambda m:(str(m.get("played_at") or "0000"),int(m.get("match_no") or 0)))
        last=0
        for idx,m in enumerate(played,1):
            if pid in (m.get("home_player_id"),m.get("away_player_id")): last=idx
        return last

    def _order_pairs_for_rest(self, pairs: list[tuple[str,str]], mm: dict[int,dict]) -> list[tuple[str,str]]:
        """Play the longest-waiting Swiss pairs first.

        Every Swiss player appears once per round, so pairing quality is decided
        separately.  Here we only choose the order of those already-selected pairs,
        pushing anyone who just finished the previous round towards the end.
        """
        keyed=[]
        for a,b in pairs:
            ra=self._last_play_rank_for_player(a,mm); rb=self._last_play_rank_for_player(b,mm)
            keyed.append(((max(ra,rb),min(ra,rb)),(a,b)))
        keyed.sort(key=lambda x:x[0])
        return [pair for _key,pair in keyed]

    def _choose_pairing_conn(self, conn, tid: str, players: list[str], mm: dict[int,dict], points: dict[str,int] | None=None,
                             group_by: dict[str,str] | None=None, cross_group: bool=False) -> tuple[list[tuple[str,str]],int]:
        """Choose among complete pairings.

        Cross-group legality is hard.  An *immediate* rematch is worse than an older
        rematch, then total rematches are minimized.  Swiss points still dominate the
        small all-time-ranking nudge.
        """
        candidates=self._perfect_matchings(players); played=[m for m in mm.values() if m.get("home_score") is not None]
        # All-time ranking is deliberately only a soft tie breaker.
        hist=self._official_matches_conn(conn); hstat=defaultdict(lambda:[0,0])
        for m in hist:
            for pid in (m.get("home_player_id"),m.get("away_player_id")):
                if pid: hstat[str(pid)][1]+=1
            w=m.get("winner_player_id")
            if w: hstat[str(w)][0]+=1
        ranked=sorted(players,key=lambda x:(hstat[str(x)][0]/max(1,hstat[str(x)][1]),hstat[str(x)][0]),reverse=True)
        rank={str(pid):i for i,pid in enumerate(ranked)}
        last_for={}
        for pid in players:
            own=[m for m in played if str(pid) in (str(m.get("home_player_id") or ""),str(m.get("away_player_id") or ""))]
            last_for[str(pid)]=max((int(m.get("match_no") or 0) for m in own),default=-1)
        pair_last={}
        for m in played:
            a=str(m.get("home_player_id") or ""); b=str(m.get("away_player_id") or "")
            if a and b: pair_last[frozenset((a,b))]=max(pair_last.get(frozenset((a,b)),-1),int(m.get("match_no") or 0))

        scored=[]
        for pairs in candidates:
            rem=sum(self._pair_seen(a,b,played) for a,b in pairs)
            immediate=sum(1 for a,b in pairs if pair_last.get(frozenset((str(a),str(b))),-99)==last_for.get(str(a),-1)==last_for.get(str(b),-2))
            group_conf=sum(1 for a,b in pairs if cross_group and group_by and group_by.get(a)==group_by.get(b))
            pdiff=sum(abs(int((points or {}).get(a,0))-int((points or {}).get(b,0))) for a,b in pairs)
            rdiff=sum(abs(rank.get(a,0)-rank.get(b,0)) for a,b in pairs)
            # Cross-group legality / immediate rematches / rematches are hard-first.
            # Swiss points dominate the soft ranking factor afterwards.
            score=(group_conf,immediate,rem,pdiff,round(rdiff*0.12,3))
            scored.append((score,pairs))
        best=min(x[0] for x in scored); pool=[pairs for score,pairs in scored if score==best]
        return random.SystemRandom().choice(pool),len(pool)

    def _is_immediate_rematch(self, a: str, b: str, mm: dict[int,dict]) -> bool:
        """True only when A and B's latest played match was against each other."""
        a=str(a); b=str(b)
        last_a=self._last_match_no_for_player(a,mm); last_b=self._last_match_no_for_player(b,mm)
        if last_a<=0 or last_a!=last_b:return False
        m=mm.get(int(last_a)) or {}
        return {str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")}=={a,b}

    def _choose_de_pairing(self, players: list[str], mm: dict[int,dict]) -> tuple[list[tuple[str,str]],int]:
        """Random DE pairing with one rule only: avoid an immediate rematch.

        Older H2H meetings are deliberately ignored. Once players have gone through
        another bracket match, a later rematch is a normal random draw outcome.
        """
        vals=[str(x) for x in players if x]
        candidates=self._perfect_matchings(vals)
        if not candidates:return [],0
        def immediate_count(pairs):
            return sum(1 for a,b in pairs if self._is_immediate_rematch(a,b,mm))
        best=min(immediate_count(pairs) for pairs in candidates)
        pool=[pairs for pairs in candidates if immediate_count(pairs)==best]
        return random.SystemRandom().choice(pool),len(pool)

    def _swiss_table_conn(self, conn, tid: str) -> list[dict]:
        prows=self._fetchall(conn,"SELECT tp.player_id,tp.tie_order,p.name,tp.team FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))
        ids=[str(x["player_id"]) for x in prows]; names={str(x["player_id"]):x.get("name") for x in prows}; teams={str(x["player_id"]):x.get("team") for x in prows}; ties={str(x["player_id"]):int(x.get("tie_order") or 9999) for x in prows}
        _meta,_extra=self._meta_extra_conn(conn,tid); lot={str(k):int(v) for k,v in ((_extra.get("swiss_lot_order") or {}).items())}
        stats={pid:{"player_id":pid,"m":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"gd":0,"pts":0,"opponents":[]} for pid in ids}
        swiss=[m for m in self._matches_conn(conn,tid) if str(m.get("stage") or "").startswith("SWISS_") and m.get("home_score") is not None]
        h2h={}
        for m in swiss:
            h,a=str(m.get("home_player_id")),str(m.get("away_player_id")); hs,aw=int(m["home_score"]),int(m["away_score"]); w=str(m.get("winner_player_id") or "")
            if h not in stats or a not in stats: continue
            stats[h]["m"]+=1;stats[a]["m"]+=1;stats[h]["gf"]+=hs;stats[h]["ga"]+=aw;stats[a]["gf"]+=aw;stats[a]["ga"]+=hs;stats[h]["opponents"].append(a);stats[a]["opponents"].append(h)
            if w==h:
                stats[h]["w"]+=1;stats[a]["l"]+=1;stats[h]["pts"]+=3
            elif w==a:
                stats[a]["w"]+=1;stats[h]["l"]+=1;stats[a]["pts"]+=3
            else:
                # Swiss rounds are league-style: a draw is final and gives 1 point each.
                stats[h]["d"]+=1;stats[a]["d"]+=1;stats[h]["pts"]+=1;stats[a]["pts"]+=1
            h2h[frozenset((h,a))]=w
        for r in stats.values(): r["gd"]=r["gf"]-r["ga"]
        for pid,r in stats.items(): r["buchholz"]=sum(stats[o]["pts"] for o in r["opponents"] if o in stats)
        rows=list(stats.values()); rows.sort(key=lambda r:(r["pts"],r["buchholz"],r["gd"],r["gf"],-lot.get(r["player_id"],10**9),-ties.get(r["player_id"],9999)),reverse=True)
        # Exact two-player blocks use H2H after points/Buchholz/GD/GF, per spec.
        # If H2H still does not resolve the block, mark it for a visible draw.
        i=0
        while i<len(rows):
            key=(rows[i]["pts"],rows[i]["buchholz"],rows[i]["gd"],rows[i]["gf"]); j=i+1
            while j<len(rows) and (rows[j]["pts"],rows[j]["buchholz"],rows[j]["gd"],rows[j]["gf"])==key:j+=1
            block=rows[i:j]
            resolved_by_h2h=False
            if j-i==2:
                a,b=rows[i],rows[i+1]; w=h2h.get(frozenset((a["player_id"],b["player_id"])))
                if w==b["player_id"]: rows[i],rows[i+1]=b,a; resolved_by_h2h=True
                elif w==a["player_id"]: resolved_by_h2h=True
            if j-i>1 and not resolved_by_h2h and not all(str(r["player_id"]) in lot for r in block):
                lot_ids=sorted(str(r["player_id"]) for r in block)
                for r in block:r["lot_needed_ids"]=lot_ids
            i=j
        for r in rows: r["name"]=names.get(r["player_id"],"?"); r["team"]=teams.get(r["player_id"],"")
        return rows

    def _source_label_only_conn(self, conn, tid: str, source: str, depth: int = 0) -> str:
        """Human label for an unresolved match source, including already-drawn routes.

        Unlike ``_resolve_source_conn`` this helper never needs the source match to be
        finished.  It follows saved draw mappings and returns labels such as
        ``Przegrany M5`` / ``Zwycięzca M13`` or the concrete player selected by a BYE.
        """
        text=str(source or "")
        if not text or depth>6: return "Czeka na rozstrzygnięcie"
        parts=text.split(":"); kind=parts[0]
        if kind=="P" and len(parts)>1:
            row=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(parts[1],))
            return str((row or {}).get("name") or "Gracz")
        if kind in ("W","L") and len(parts)>1 and str(parts[1]).isdigit():
            return f"{'Zwycięzca' if kind=='W' else 'Przegrany'} M{parts[1]}"
        if kind=="POS" and len(parts)>=3:
            return f"{parts[2]}. miejsce grupy {parts[1]}"
        try:
            meta,extra=self._meta_extra_conn(conn,tid)
        except Exception:
            meta,extra={},{}
        # BIG PATCH symbolic maps (Swiss, 9/10, DE6, etc.).
        mapped=(extra.get("big_sources") or {}).get(text)
        if mapped:
            return self._source_label_only_conn(conn,tid,str(mapped),depth+1)
        if kind=="D5":
            chosen=extra.get("d5_opponent_match")
            if chosen:
                no=int(chosen) if len(parts)>1 and parts[1]=="E_OPP" else (2 if int(chosen)==1 else 1)
                return self._source_label_only_conn(conn,tid,f"W:{no}",depth+1)
        if kind in ("D7W","D8W"):
            draw=extra.get("d7_wb_draw" if kind=="D7W" else "d8_wb_draw") or {}
            mapped=draw.get(parts[1] if len(parts)>1 else "")
            if mapped:return self._source_label_only_conn(conn,tid,str(mapped),depth+1)
        if kind=="D8":
            pairing=extra.get("d8_lb_cross") or {}; no=pairing.get(parts[1] if len(parts)>1 else "")
            if no:return self._source_label_only_conn(conn,tid,f"L:{int(no)}",depth+1)
        if kind=="D7":
            bye=extra.get("d7_lb_bye_match")
            if bye:
                bye=int(bye); remaining=[x for x in (1,2,3) if x!=bye]; key=parts[1] if len(parts)>1 else ""
                if key=="LB1A":return self._source_label_only_conn(conn,tid,f"L:{remaining[0]}",depth+1)
                if key=="LB1B":return self._source_label_only_conn(conn,tid,f"L:{remaining[1]}",depth+1)
                if key=="LB_BYE":return self._source_label_only_conn(conn,tid,f"L:{bye}",depth+1)
                pairing=extra.get("d7_pairing") or {}
                if key=="PAIR_BYE" and pairing.get("bye_vs_sf"):
                    return self._source_label_only_conn(conn,tid,f"L:{int(pairing['bye_vs_sf'])}",depth+1)
                if key=="PAIR_W6" and pairing.get("w6_vs_sf"):
                    return self._source_label_only_conn(conn,tid,f"L:{int(pairing['w6_vs_sf'])}",depth+1)
        if kind in ("G6","G6F","G7","G7S","G8S","G8B"):
            mapped=(extra.get("playoff_sources") or {}).get(text)
            if mapped:return self._source_label_only_conn(conn,tid,str(mapped),depth+1)
        return "Czeka na rozstrzygnięcie"

    def _source_display_conn(self, conn, tid: str, source: str, mm: dict[int,dict] | None=None) -> dict:
        """Readable label for a concrete player or an unresolved bracket source.

        Early DE route draws may intentionally be revealed before every source match
        has a loser/winner.  The UI must then show e.g. ``Przegrany M5`` rather than
        a fake ``?``.  As soon as that source resolves, the normal match resolver
        fills the real player into the scheduled match.
        """
        text=str(source or "")
        if mm is None:
            rows=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,))
            mm={int(m["match_no"]):m for m in rows}
        pid=self._resolve_source_conn(conn,tid,text,mm) if text else None
        if pid:
            row=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(pid,))
            return {"player_id":str(pid),"name":str((row or {}).get("name") or "?"),"source":text,"resolved":True}
        parts=text.split(":")
        if len(parts)>=2 and parts[0] in ("W","L") and parts[1].isdigit():
            return {"player_id":None,"name":f"{'Zwycięzca' if parts[0]=='W' else 'Przegrany'} M{parts[1]}","source":text,"resolved":False}
        if len(parts)>=3 and parts[0]=="POS":
            return {"player_id":None,"name":f"{parts[2]}. miejsce grupy {parts[1]}","source":text,"resolved":False}
        return {"player_id":None,"name":text or "?","source":text,"resolved":False}

    def _save_big_sources_conn(self, conn, tid: str, extra: dict, updates: dict[str,str], draw_kind: str | None=None, candidates: int=1, event_extra: dict | None=None, force_visible: bool=False) -> None:
        changed=False; src=extra.setdefault("big_sources",{})
        for k,v in updates.items():
            if k not in src: src[k]=v; changed=True
        if not changed:return
        if draw_kind and (candidates>1 or force_visible):
            manual_de_reveal=bool(str(draw_kind or "").startswith("double"))
            event={"special_kind":draw_kind,"sources":updates,"source_keys":list(updates),"candidate_count":candidates,"ack":False,"is_random_draw":bool(candidates>1),"revealed":not manual_de_reveal}
            if event_extra: event.update(event_extra)
            # Build readable pair rows for both phone and synchronized TV.  This
            # deliberately supports unresolved symbolic sources so an early DE draw
            # can display "Przegrany M5" before M5 itself is known.
            mm={int(m["match_no"]):m for m in self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,))}
            pairmap={}
            for key,val in updates.items():
                base=key[:-1] if key.endswith(("H","A")) else key
                side=key[-1] if key.endswith(("H","A")) else ""
                if side:
                    pairmap.setdefault(base,{})[side]=self._source_display_conn(conn,tid,str(val),mm)
            def _event_match_no(key: str):
                text=str(key)
                if text.startswith("SWISS:"): return None
                tail=""
                for ch in reversed(text):
                    if ch.isdigit(): tail=ch+tail
                    elif tail: break
                return int(tail) if tail else None
            def _stage_label(no: int | None, key: str) -> tuple[str|None,str|None]:
                if no and mm.get(no):
                    stage=str(mm[no].get("stage") or "")
                    labels={"PLAY_IN":"PLAY-IN","WB":"WINNERS BRACKET","WB_FINAL":"FINAŁ WINNERS","LB":"LOSERS BRACKET","LB_BRIDGE":"LOSERS • BRIDGE","LB_FINAL":"FINAŁ LOSERS","SF":"PÓŁFINAŁ","QF":"ĆWIERĆFINAŁ","BARRAGE":"BARAŻ","FINAL":"WIELKI FINAŁ"}
                    return stage,labels.get(stage,stage)
                text=str(key)
                if text.startswith("SWISS:R2:"): return "SWISS_R2","SWISS • RUNDA 2"
                if text.startswith("SWISS:R3:"): return "SWISS_R3","SWISS • RUNDA 3"
                return None,None
            pairs=[]
            for k,v in pairmap.items():
                if not (v.get("H") and v.get("A")): continue
                no=_event_match_no(k); stage,stage_label=_stage_label(no,k)
                pairs.append({
                    "key":k,"match_no":no,"stage":stage,"stage_label":stage_label,
                    "home_player_id":v.get("H",{}).get("player_id"),"home_name":v.get("H",{}).get("name"),"home_source":v.get("H",{}).get("source"),
                    "away_player_id":v.get("A",{}).get("player_id"),"away_name":v.get("A",{}).get("name"),"away_source":v.get("A",{}).get("source"),
                })
            event["pairs"]=pairs
            extra.setdefault("visible_draws",[]).append(event)
            if not manual_de_reveal:
                self._publish_live_event_conn(conn,tid,"special_draw",event)
        conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),tid))

    def big_visible_draw_state(self, tid: str) -> dict | None:
        with self.connect() as conn:
            _meta,extra=self._meta_extra_conn(conn,tid)
            pending=next((x for x in (extra.get("visible_draws") or []) if not x.get("ack")),None)
            if not pending:return None
            revealed=bool(pending.get("revealed", True))
            return {**pending,"kind":pending.get("special_kind"),"selected":revealed}

    def reveal_big_visible_draw(self, tid: str, kind: str) -> dict:
        with self.connect() as conn:
            _meta,extra=self._meta_extra_conn(conn,tid);found=None
            for item in (extra.get("visible_draws") or []):
                if not item.get("ack") and str(item.get("special_kind"))==str(kind):
                    found=item;break
            if not found: raise ValueError("Nie ma aktywnego losowania tego typu.")
            if not bool(found.get("revealed", True)):
                found["revealed"]=True
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),tid))
                self._publish_live_event_conn(conn,tid,"special_draw",found)
            return {**found,"kind":found.get("special_kind"),"selected":True}

    def ack_big_visible_draw(self, tid: str, kind: str) -> None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid);found=None
            for item in (extra.get("visible_draws") or []):
                if not item.get("ack") and str(item.get("special_kind"))==str(kind):
                    if not bool(item.get("revealed", True)): raise ValueError("Najpierw uruchom losowanie z telefonu.")
                    found=item;break
            if not found:raise ValueError("Nie ma aktywnego losowania tego typu.")
            if found.get("draw_mode")=="tiebreak":
                order={str(x.get("player_id")):int(x.get("order") or 9999) for x in (found.get("selected_order") or []) if x.get("player_id")}
                scope=str(found.get("apply_scope") or "")
                if scope=="group":
                    group=str(found.get("group") or "")
                    lots=extra.setdefault("group_lot_order",{})
                    existing=dict(lots.get(group) or {}); existing.update(order); lots[group]=existing
                elif scope=="cross_group":
                    existing=dict(extra.get("cross_group_lot_order") or {}); existing.update(order); extra["cross_group_lot_order"]=existing
                elif scope=="swiss":
                    existing=dict(extra.get("swiss_lot_order") or {}); existing.update(order); extra["swiss_lot_order"]=existing
                elif scope=="final3":
                    existing=dict(extra.get("final3_lot_order") or {}); existing.update(order); extra["final3_lot_order"]=existing
            found["ack"]=True
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),tid))
            self._resolve_all_conn(conn,tid,meta["format_key"])
            self._maybe_finish_conn(conn,tid,meta["format_key"])


    @staticmethod
    def _in_tournament_bye_repeat_multiplier(previous_byes: int) -> float:
        """Soft anti-repeat penalty for BYEs inside one tournament.

        A previous lucky draw must make another one much less likely, but never
        impossible because some bracket states can leave only a tiny legal pool.
        """
        n=max(0,int(previous_byes or 0))
        if n<=0:return 1.0
        if n==1:return 0.25
        if n==2:return 0.10
        return 0.05

    def _dynamic_lb_bye_choice(self, candidates: list[str], mm: dict[int,dict], previous_byes: list[str] | tuple[str,...] | None = None) -> tuple[str | None,list[str]]:
        """Weighted in-tournament LB BYE with rest + anti-repeat fairness.

        A player who has just played may reasonably get the short rest; someone who has
        waited a long time should normally be pulled into a match. A player who already
        received a BYE in this tournament gets a strong additional weight reduction.
        Nobody is excluded completely. Returns the selected player and the complete
        candidate list for the visible reveal.
        """
        vals=[str(x) for x in candidates if x]
        if not vals:return None,[]
        history=[str(x) for x in (previous_byes or []) if x]
        repeat_count={pid:history.count(pid) for pid in vals}
        # Rest must follow the *actual* order in which matches were played.
        # Smart scheduling can play M10 before M7, so logical match numbers are
        # not a reliable clock for who has been sitting longest.
        last={pid:self._last_play_rank_for_player(pid,mm) for pid in vals}
        newest=max(last.values())
        weights=[]
        for pid in vals:
            idle=max(0,newest-last[pid])
            # recent: 1.00, one match older: .55, two: .38, then gently decreasing
            rest_weight=1.0/(1.0+0.82*idle)
            repeat_weight=self._in_tournament_bye_repeat_multiplier(repeat_count.get(pid,0))
            weights.append(rest_weight*repeat_weight)
        total=sum(weights); pick=random.SystemRandom().random()*total; acc=0.0
        for pid,w in zip(vals,weights):
            acc+=w
            if pick<=acc:return pid,vals
        return vals[-1],vals

    def _draw_candidate_rows_conn(self, conn, player_ids: list[str]) -> list[dict]:
        ids=[str(x) for x in player_ids if x]
        if not ids:return []
        rows=self._fetchall(conn,"SELECT id,name FROM players")
        names={str(r["id"]):str(r.get("name") or "?") for r in rows}
        return [{"player_id":pid,"name":names.get(pid,"?")} for pid in ids]

    def _prepare_big_patch_sources_conn(self, conn, tid: str, fmt: str) -> None:
        meta,extra=self._meta_extra_conn(conn,tid); src=extra.setdefault("big_sources",{})
        rows=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,)); mm={int(m["match_no"]):m for m in rows}
        def played(*nos): return all(self._match_played(mm.get(int(n))) for n in nos)
        def P(pid): return f"P:{pid}" if pid else ""
        def loser(no): return self._loser_of(mm.get(no))
        def winner(no): return (mm.get(no) or {}).get("winner_player_id")

        if fmt=="double6":
            # Once both WB semifinals are known, there are two equally legal ways to
            # route their losers through LB.  Draw the route immediately, even if M5
            # is still pending; symbolic W:5/W:6 lets the live scheduler use it later.
            if played(3,4) and "D6:M6H" not in src:
                options=[("L:3","L:4"),("L:4","L:3")]
                first,second=random.SystemRandom().choice(options)
                upd={"D6:M6H":"W:5","D6:M6A":first,"D6:M8H":"W:6","D6:M8A":second}
                self._save_big_sources_conn(conn,tid,extra,upd,"double6_lb_cross",len(options))
            return

        if fmt in ("swiss8","swiss10"):
            n=8 if fmt=="swiss8" else 10; per=n//2
            prows=self._fetchall(conn,"SELECT player_id FROM tournament_players WHERE tournament_id=? ORDER BY tie_order",(tid,)); ids=[str(x["player_id"]) for x in prows]
            for rnd in (2,3):
                prev_end=(rnd-1)*per
                keys=[f"SWISS:R{rnd}:{slot}:H" for slot in range(per)]
                if all(k in src for k in keys): continue
                if not played(*range(1,prev_end+1)): continue
                table=self._swiss_table_conn(conn,tid); points={r["player_id"]:int(r["pts"]) for r in table}
                pairs,cnt=self._choose_pairing_conn(conn,tid,ids,mm,points=points)
                # Pairing itself follows Swiss score/rematch/ranking rules.  Only after
                # that do we order the selected games by rest, so a player from the
                # last game of the previous round is not immediately sent back on.
                pairs=self._order_pairs_for_rest(pairs,mm)
                upd={}
                for slot,(a,b) in enumerate(pairs): upd[f"SWISS:R{rnd}:{slot}:H"]=P(a);upd[f"SWISS:R{rnd}:{slot}:A"]=P(b)
                self._save_big_sources_conn(conn,tid,extra,upd,f"{fmt}_round_{rnd}",cnt,force_visible=True); src=extra.setdefault("big_sources",{})
            sfbase=3*per+1
            if played(*range(1,3*per+1)) and "SWISS:SF:1:H" not in src:
                table=self._swiss_table_conn(conn,tid); top=[r["player_id"] for r in table[:4]]
                upd={"SWISS:SF:1:H":P(top[0]),"SWISS:SF:1:A":P(top[3]),"SWISS:SF:2:H":P(top[1]),"SWISS:SF:2:A":P(top[2])}
                self._save_big_sources_conn(conn,tid,extra,upd,None,1)
            return

        if fmt.startswith("groups9_"):
            if played(*range(1,10)) and not any(k.startswith(("G9F4:","G9B:B","G9T:")) for k in src):
                tabs={g:self._table_from_conn(conn,tid,g) for g in ("A","B","C")}
                group_by={r["player_id"]:g for g,t in tabs.items() for r in t}
                winners=[tabs[g][0] for g in ("A","B","C")]; runners=[tabs[g][1] for g in ("A","B","C")]; thirds=[tabs[g][2] for g in ("A","B","C")]
                cross_lot=self._ensure_cross_group_lot_order_conn(conn,tid)
                rank=lambda r:(int(r.get("pts",0)),int(r.get("gd",0)),int(r.get("gf",0)),-int(r.get("fair_play",0) or 0),-int(cross_lot.get(str(r.get("player_id") or ""),9999)))
                runners_sorted=sorted(runners,key=rank,reverse=True); thirds_sorted=sorted(thirds,key=rank,reverse=True)
                if fmt=="groups9_final4":
                    four=[r["player_id"] for r in winners]+[runners_sorted[0]["player_id"]]
                    pairs,cnt=self._choose_pairing_conn(conn,tid,four,mm,group_by=group_by,cross_group=True)
                    # Longer-waiting pair first, reducing instant back-to-back after M9.
                    pairs.sort(key=lambda q:max(self._last_match_no_for_player(x,mm) for x in q))
                    upd={"G9F4:SF10H":P(pairs[0][0]),"G9F4:SF10A":P(pairs[0][1]),"G9F4:SF11H":P(pairs[1][0]),"G9F4:SF11A":P(pairs[1][1])}
                    self._save_big_sources_conn(conn,tid,extra,upd,"groups9_final4_sf",cnt)
                elif fmt=="groups9_barrage_final3":
                    # Exactly two legal derangements: each group winner meets a runner-up from another group.
                    opts=[]
                    for perm in __import__('itertools').permutations(runners):
                        if all(group_by[w["player_id"]]!=group_by[r["player_id"]] for w,r in zip(winners,perm)): opts.append(list(zip(winners,perm)))
                    chosen=random.SystemRandom().choice(opts); upd={}
                    for i,(w,r) in enumerate(chosen,10): upd[f"G9B:B{i}H"]=P(w["player_id"]);upd[f"G9B:B{i}A"]=P(r["player_id"])
                    self._save_big_sources_conn(conn,tid,extra,upd,"groups9_barrage",len(opts))
                else:
                    pot1=[r["player_id"] for r in winners]+[runners_sorted[0]["player_id"]]
                    pot2=[r["player_id"] for r in runners_sorted[1:]]+[r["player_id"] for r in thirds_sorted[:2]]
                    opts=[]
                    for perm in __import__('itertools').permutations(pot2):
                        conf=sum(group_by[a]==group_by[b] for a,b in zip(pot1,perm)); opts.append((conf,list(zip(pot1,perm))))
                    best=min(x[0] for x in opts); pool=[x[1] for x in opts if x[0]==best]; chosen=random.SystemRandom().choice(pool); upd={}
                    for no,(a,b) in zip(range(10,14),chosen):upd[f"G9T:Q{no}H"]=P(a);upd[f"G9T:Q{no}A"]=P(b)
                    self._save_big_sources_conn(conn,tid,extra,upd,"groups9_top8_qf",len(pool))
            if fmt=="groups9_barrage_final3" and played(10,11,12) and "G9B:F13H" not in src:
                finalists=[str(winner(i)) for i in (10,11,12)]
                # The player who waited longest takes the unavoidable M14+M15 back-to-back role.
                # If 2+ finalists are equally suitable, the first Final Three pairing is a real visible draw.
                last={pid:self._last_match_no_for_player(pid,mm) for pid in finalists}
                best_wait=min(last.values()); candidates=[pid for pid in finalists if last[pid]==best_wait]
                third=random.SystemRandom().choice(candidates); first=[x for x in finalists if x!=third]
                random.SystemRandom().shuffle(first)
                upd={"G9B:F13H":P(first[0]),"G9B:F13A":P(first[1]),"G9B:F14THIRD":P(third)}
                self._save_big_sources_conn(conn,tid,extra,upd,"groups9_final3_order",len(candidates))
            return

        if fmt=="double10":
            # Draw the first LB routes as soon as two players have actually dropped
            # out of M1-M6.  The remaining slots stay symbolic (e.g. ``L:5``), so
            # phone/TV can reveal "Przegrany M5" before M5 is played.  This gives
            # the live scheduler useful information earlier: if the two known losers
            # happen to be paired together, their LB match can become ready at once.
            # No rest/H2H optimisation is applied here; after the immediate-rematch
            # rule, DE routing is deliberately a genuine random draw.
            if sum(1 for i in range(1,7) if self._match_played(mm.get(i)))>=2 and "D10:L10H" not in src:
                route_sources=[f"L:{i}" for i in range(1,7)]
                candidates=self._perfect_matchings(route_sources)
                pairs=random.SystemRandom().choice(candidates); upd={}
                for no,(a,b) in zip((10,11,12),pairs):
                    upd[f"D10:L{no}H"]=a;upd[f"D10:L{no}A"]=b
                self._save_big_sources_conn(conn,tid,extra,upd,"double10_lb_r1",len(candidates)); src=extra["big_sources"]
            if played(10,11,12) and "D10:L13H" not in src:
                winners=[str(winner(i)) for i in (10,11,12)]; bye,cands=self._dynamic_lb_bye_choice(winners,mm); bridge=[x for x in winners if x!=bye]
                extra["d10_lb_bye_player"]=bye
                # One public draw instead of two consecutive screens: choose the LB BYE,
                # show the Bridge (M13) and immediately draw the future M14/M15 routes
                # with symbolic W13/L7/L8 sources. The scheduler therefore knows the
                # path early, while the user confirms only one coherent reveal.
                route_sources=[P(bye),"W:13","L:7","L:8"]
                cross_candidates=self._perfect_matchings(route_sources)
                cross_pairs=random.SystemRandom().choice(cross_candidates)
                upd={"D10:L13H":P(bridge[0]),"D10:L13A":P(bridge[1])}
                for no,(a,b) in zip((14,15),cross_pairs):
                    upd[f"D10:L{no}H"]=a; upd[f"D10:L{no}A"]=b
                event_extra={"bye_player_id":bye,"bye_candidates":self._draw_candidate_rows_conn(conn,cands),"combined_bye_cross":True}
                self._save_big_sources_conn(conn,tid,extra,upd,"double10_lb_bye_cross",max(len(cands),len(cross_candidates)),event_extra); src=extra["big_sources"]
            # Backward-compatible fallback for a tournament created by an older build
            # where M13 was already drawn but M14/M15 were not yet routed.
            pending_draw=any(not e.get("ack") for e in (extra.get("visible_draws") or []))
            if extra.get("d10_lb_bye_player") and "D10:L13H" in src and "D10:L14H" not in src and not pending_draw:
                bye=str(extra.get("d10_lb_bye_player") or "")
                route_sources=[P(bye),"W:13","L:7","L:8"]
                candidates=self._perfect_matchings(route_sources)
                pairs=random.SystemRandom().choice(candidates);upd={}
                for no,(a,b) in zip((14,15),pairs):upd[f"D10:L{no}H"]=a;upd[f"D10:L{no}A"]=b
                self._save_big_sources_conn(conn,tid,extra,upd,"double10_lb_cross",len(candidates))
            return

        if fmt=="double9":
            # Successive 5->3 lower-bracket reductions. The most recently active player gets the BYE;
            # long-waiting players are therefore pulled into a match first.
            def stage(prefix_nos, out_nos, bye_key, deps):
                nonlocal src,extra
                if not played(*deps) or f"D9:L{out_nos[0]}H" in src:return
                pool=[str(x) for x in prefix_nos if x]
                previous=[extra.get('d9_bye1'),extra.get('d9_bye2'),extra.get('d9_bye3'),extra.get('d9_bye4')]; bye,cands=self._dynamic_lb_bye_choice(pool,mm,previous); rest=[x for x in pool if x!=bye]
                pairs,cnt=self._choose_de_pairing(rest,mm); extra[bye_key]=bye;upd={}
                for no,(a,b) in zip(out_nos,pairs):upd[f"D9:L{no}H"]=P(a);upd[f"D9:L{no}A"]=P(b)
                event_extra={"bye_player_id":bye,"bye_candidates":self._draw_candidate_rows_conn(conn,cands)}
                self._save_big_sources_conn(conn,tid,extra,upd,f"double9_{bye_key}",max(cnt,len(cands)),event_extra);src=extra["big_sources"]
            if played(1,2,3,4,5) and "D9:L9H" not in src:
                stage([loser(i) for i in range(1,6)],(9,10),"d9_bye1",(1,2,3,4,5))
            if played(6,7,9,10) and "D9:L11H" not in src:
                stage([winner(9),winner(10),extra.get("d9_bye1"),loser(6),loser(7)],(11,12),"d9_bye2",(6,7,9,10))
            if played(11,12) and "D9:L13H" not in src:
                pool=[str(winner(11)),str(winner(12)),str(extra.get("d9_bye2"))];previous=[extra.get('d9_bye1'),extra.get('d9_bye2')];bye,cands=self._dynamic_lb_bye_choice(pool,mm,previous);rest=[x for x in pool if x!=bye];extra["d9_bye3"]=bye
                event_extra={"bye_player_id":bye,"bye_candidates":self._draw_candidate_rows_conn(conn,cands)}
                self._save_big_sources_conn(conn,tid,extra,{"D9:L13H":P(rest[0]),"D9:L13A":P(rest[1])},"double9_lb_bye3",len(cands),event_extra);src=extra["big_sources"]
            if played(8,13) and "D9:L14H" not in src:
                pool=[str(winner(13)),str(extra.get("d9_bye3")),str(loser(8))];previous=[extra.get('d9_bye1'),extra.get('d9_bye2'),extra.get('d9_bye3')];bye,cands=self._dynamic_lb_bye_choice(pool,mm,previous);rest=[x for x in pool if x!=bye];extra["d9_bye4"]=bye
                event_extra={"bye_player_id":bye,"bye_candidates":self._draw_candidate_rows_conn(conn,cands)}
                self._save_big_sources_conn(conn,tid,extra,{"D9:L14H":P(rest[0]),"D9:L14A":P(rest[1]),"D9:L15H":"W:14","D9:L15A":P(bye)},"double9_lb_bye4",len(cands),event_extra)
            return

    def _resolve_source_conn(self, conn, tid: str, source: str, match_map: dict[int,dict]) -> str | None:
        kind,*rest = source.split(":")
        if kind == "P": return rest[0]
        if kind == "W":
            m=match_map.get(int(rest[0])); return m.get("winner_player_id") if m else None
        if kind == "L": return self._loser_of(match_map.get(int(rest[0])))
        if kind == "POS":
            group,pos = rest[0],int(rest[1])
            _meta,_extra=self._meta_extra_conn(conn,tid)
            if any(not e.get("ack") and e.get("draw_mode")=="tiebreak" and e.get("apply_scope")=="group" and str(e.get("group") or "")==str(group) for e in (_extra.get("visible_draws") or [])):
                return None
            # Pozycja w tabeli może zasilić fazę pucharową dopiero po zamknięciu
            # wszystkich meczów tej ligi/grupy. Sam warunek „każdy zagrał choć raz”
            # był zbyt słaby: po awaryjnym przesunięciu meczu mógł przedwcześnie
            # odblokować finał ligi, mimo że jeden mecz ligowy nadal czekał.
            group_matches=[m for m in match_map.values() if str(m.get("group_name") or "")==group and str(m.get("stage") or "") in ("GROUP","LEAGUE")]
            group_closed=bool(group_matches) and all(m.get("home_score") is not None or str(m.get("match_status") or "pending")=="skipped" for m in group_matches)
            if not group_closed:return None
            table=self._table_from_conn(conn,tid,group)
            return table[pos-1]["player_id"] if len(table)>=pos else None
        if kind == "D5":
            _,extra=self._meta_extra_conn(conn,tid)
            chosen=extra.get("d5_opponent_match")
            # The early DE5 draw is visible/acknowledged before it may unlock M3.
            if not chosen or not extra.get("d5_draw_ack"): return None
            no=int(chosen) if rest[0]=="E_OPP" else (2 if int(chosen)==1 else 1)
            m=match_map.get(no); return m.get("winner_player_id") if m else None
        if kind == "D6":
            _,extra=self._meta_extra_conn(conn,tid)
            for event in (extra.get("visible_draws") or []):
                if not event.get("ack") and source in (event.get("source_keys") or []): return None
            mapped=(extra.get("big_sources") or {}).get(source)
            return self._resolve_source_conn(conn,tid,mapped,match_map) if mapped else None
        if kind in ("D7W","D8W"):
            _,extra=self._meta_extra_conn(conn,tid)
            draw=extra.get("d7_wb_draw" if kind=="D7W" else "d8_wb_draw") or {}
            mapped=draw.get(rest[0])
            return self._resolve_source_conn(conn,tid,mapped,match_map) if mapped else None
        if kind == "D8":
            _,extra=self._meta_extra_conn(conn,tid)
            if any(not e.get("ack") and e.get("special_kind")=="double8_lb_cross" for e in (extra.get("visible_draws") or [])):
                return None
            pairing=extra.get("d8_lb_cross") or {}
            no=pairing.get(rest[0])
            return self._loser_of(match_map.get(int(no))) if no else None
        if kind == "D7":
            _,extra=self._meta_extra_conn(conn,tid); bye=extra.get("d7_lb_bye_match")
            if any(not e.get("ack") and e.get("special_kind")=="double7_lb_cross" for e in (extra.get("visible_draws") or [])) and rest[0] in ("PAIR_BYE","PAIR_W6"):
                return None
            if not bye: return None
            bye=int(bye); remaining=[x for x in (1,2,3) if x!=bye]
            key=rest[0]
            if key=="LB1A": return self._loser_of(match_map.get(remaining[0]))
            if key=="LB1B": return self._loser_of(match_map.get(remaining[1]))
            if key=="LB_BYE": return self._loser_of(match_map.get(bye))
            pairing=extra.get("d7_pairing") or {}
            if key=="PAIR_BYE":
                no=pairing.get("bye_vs_sf")
                return self._loser_of(match_map.get(int(no))) if no else None
            if key=="PAIR_W6":
                no=pairing.get("w6_vs_sf")
                return self._loser_of(match_map.get(int(no))) if no else None
        if kind in ("G6","G6F","G7","G7S","G8S","G8B"):
            _,extra=self._meta_extra_conn(conn,tid); mapped=(extra.get("playoff_sources") or {}).get(source)
            return self._resolve_source_conn(conn,tid,mapped,match_map) if mapped else None
        if kind in ("SWISS","G9F4","G9B","G9T","D9","D10"):
            _,extra=self._meta_extra_conn(conn,tid)
            for event in (extra.get("visible_draws") or []):
                if not event.get("ack") and source in (event.get("source_keys") or []): return None
            mapped=(extra.get("big_sources") or {}).get(source)
            return self._resolve_source_conn(conn,tid,mapped,match_map) if mapped else None
        return None

    def _resolve_all_conn(self, conn, tid: str, format_key: str) -> None:
        # Before resolving any table-derived source, stop for a visible/manual lot if
        # all sporting criteria are exhausted and the exact tie affects advancement
        # or a bracket position used downstream.
        if self._prepare_required_tiebreaks_conn(conn,tid,format_key):
            return
        # Iterate because resolving one match may make later W/L sources available.
        for _ in range(6):
            if format_key=="double7":
                self._prepare_double7_pairing_conn(conn,tid)
            if format_key=="double8":
                self._prepare_double8_pairing_conn(conn,tid)
            if format_key in ("double6","swiss8","swiss10","groups9_final4","groups9_barrage_final3","groups9_top8","double9","double10"):
                self._prepare_big_patch_sources_conn(conn,tid,format_key)
            rows = self._fetchall(conn, "SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no", (tid,)); mm={int(m["match_no"]):m for m in rows}
            srcs = self._fetchall(conn, "SELECT * FROM flex_match_sources WHERE tournament_id=? ORDER BY match_no", (tid,))
            changed=False
            for src in srcs:
                no=int(src["match_no"]); m=mm[no]
                # Conditional reset final is hidden unless the losers-bracket challenger won the first final.
                if m["stage"] == "RESET_FINAL":
                    if format_key not in ("double5", "double7", "double8"):
                        continue
                    first_no = {"double5":8,"double7":12,"double8":14}[format_key]
                    first = mm.get(first_no)
                    if not first or not first.get("winner_player_id") or first.get("winner_player_id") != first.get("away_player_id"):
                        continue
                if m.get("home_score") is not None: continue
                h=self._resolve_source_conn(conn,tid,src["home_source"],mm); a=self._resolve_source_conn(conn,tid,src["away_source"],mm)
                # Resolve each bracket slot independently.  A DE BYE can make one side
                # concrete several matches before the opponent is known; keeping that
                # player hidden until both sources resolve made the public schedule show
                # only a symbolic ``Przegrany Mx`` route even though the BYE winner was
                # already known.  Readiness still requires both player ids, so this does
                # not unlock a match prematurely.
                updates=[]; params=[]
                if h and m.get("home_player_id")!=h:
                    updates.append("home_player_id=?"); params.append(h); m["home_player_id"]=h
                if a and m.get("away_player_id")!=a:
                    updates.append("away_player_id=?"); params.append(a); m["away_player_id"]=a
                if updates:
                    params.extend([tid,no])
                    conn.execute(self._sql(f"UPDATE matches SET {','.join(updates)} WHERE tournament_id=? AND match_no=?"),tuple(params)); changed=True
            if not changed: break

    @staticmethod
    def _match_played(match: dict | None) -> bool:
        return bool(match and match.get("home_score") is not None)

    def double5_draw_state(self, tid: str) -> dict | None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double5": return None
            mm={int(m["match_no"]):m for m in self._matches_conn(conn,tid)}
            # DE5 draw is intentionally available from the start of the active bracket.
            # We can draw symbolic W1/W2 before either match has a winner; this may make
            # M3 ready as soon as the selected source match finishes.
            if self._match_played(mm.get(3)): return None
            chosen=extra.get("d5_opponent_match")
            players={r["player_id"]:r["name"] for r in self._fetchall(conn,"SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))}
            draw=json.loads(meta["draw_json"]); e_id=draw["slots"]["E"]
            candidates=[]
            for no in (1,2):
                m=mm.get(no) or {}; pid=m.get("winner_player_id")
                candidates.append({"match_no":no,"player_id":pid,"name":players.get(pid) if pid else f"Zwycięzca M{no}"})
            selected=next((c for c in candidates if chosen and int(c["match_no"])==int(chosen)),None)
            pairs=[]
            if selected:
                pairs=[{"match_no":3,"home_name":players.get(e_id,"?"),"away_name":selected.get("name") or f"Zwycięzca M{int(chosen)}"}]
            return {"player_id":e_id,"player_name":players.get(e_id,"?"),"candidates":candidates,"selected":selected,"pairs":pairs,"ack":bool(extra.get("d5_draw_ack")),"is_random_draw":True}

    def reveal_double5_opponent(self, tid: str) -> dict:
        rng=random.SystemRandom()
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double5": raise ValueError("To losowanie nie dotyczy tego formatu.")
            mm={int(m["match_no"]):m for m in self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,))}
            if self._match_played(mm.get(3)): raise ValueError("Mecz ze Szczęśliwym losem został już rozegrany.")
            if not extra.get("d5_opponent_match"):
                extra["d5_opponent_match"]=rng.choice([1,2]); extra["d5_draw_ack"]=False
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            self._resolve_all_conn(conn,tid,"double5")
            chosen=int(extra["d5_opponent_match"]); m=mm.get(chosen) or {}
            pid=m.get("winner_player_id"); name=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(pid,)) if pid else None
            result={"match_no":chosen,"player_id":pid,"name":name["name"] if name else f"Zwycięzca M{chosen}"}
            self._publish_live_event_conn(conn,tid,"special_draw",{"special_kind":"double5_opponent",**result})
            return result

    def ack_double5_draw(self, tid: str) -> None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if extra.get("d5_opponent_match"):
                extra["d5_draw_ack"]=True
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
                # If the selected source match is already known, M3 can become ready
                # immediately after the reveal is accepted.
                self._resolve_all_conn(conn,tid,"double5")

    def double7_combined_draw_state(self, tid: str) -> dict | None:
        """One combined post-R1 draw for DE7: Winners pairs + Losers lucky pass."""
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double7": return None
            mm={int(m["match_no"]):m for m in self._matches_conn(conn,tid)}
            if not all(self._match_played(mm.get(i)) for i in (1,2,3)) or self._match_played(mm.get(4)): return None
            players={r["player_id"]:r["name"] for r in self._fetchall(conn,"SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))}
            candidates=[]
            for no in (1,2,3):
                pid=self._loser_of(mm.get(no))
                if pid: candidates.append({"match_no":no,"player_id":pid,"name":players.get(pid,"?")})
            bye=extra.get("d7_lb_bye_match")
            selected_lucky=next((c for c in candidates if bye and int(c["match_no"])==int(bye)),None)
            pairs=[]
            if extra.get("d7_wb_draw"):
                for no in (4,5):
                    m=mm.get(no)
                    if m and m.get("home_player_id") and m.get("away_player_id"):
                        pairs.append({"match_no":no,"stage":"WB","home_name":m.get("home_name"),"away_name":m.get("away_name")})
            selected=bool(extra.get("d7_wb_draw") and extra.get("d7_lb_bye_match"))
            ack=bool(extra.get("d7_wb_draw_ack") and extra.get("d7_lb_draw_ack"))
            return {"pairs":pairs,"candidates":candidates,"selected_lucky":selected_lucky,"selected":selected,"ack":ack}

    def reveal_double7_combined_draw(self, tid: str) -> dict:
        """Atomically reveal Winners pairings and the first Losers lucky pass for DE7."""
        rng=random.SystemRandom()
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double7": raise ValueError("To losowanie nie dotyczy tego formatu.")
            mm={int(m["match_no"]):m for m in self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,))}
            if not all(self._match_played(mm.get(i)) for i in (1,2,3)):
                raise ValueError("Najpierw dokończ pierwszą rundę Winners Bracket.")

            if not extra.get("d7_wb_draw"):
                sources=["W:1","W:2","W:3"]
                draw=json.loads(meta["draw_json"]); sources.append(f"P:{draw['slots']['G']}")
                rng.shuffle(sources)
                pairs=[sources[:2],sources[2:4]]
                # Pair composition stays random; only their play order may be swapped for rest.
                if "W:3" in pairs[0]: pairs=[pairs[1],pairs[0]]
                extra["d7_wb_draw"]={"M4H":pairs[0][0],"M4A":pairs[0][1],"M5H":pairs[1][0],"M5A":pairs[1][1]}
            extra["d7_wb_draw_ack"]=False

            if not extra.get("d7_lb_bye_match"):
                carry=(extra.get("cross_tournament_priority") or {}).get("priority_by_player_id") or {}
                loser_by_match={no:self._loser_of(mm.get(no)) for no in (1,2,3)}
                new_ids=(extra.get("cross_tournament_priority") or {}).get("new_player_ids") or []
                chosen_pid=weighted_bye_choice([pid for pid in loser_by_match.values() if pid],carry,rng,new_ids) if carry else None
                chosen_no=next((no for no,pid in loser_by_match.items() if chosen_pid and pid==chosen_pid),None)
                extra["d7_lb_bye_match"]=int(chosen_no or rng.choice([1,2,3]))
                extra["d7_pairing"]=None
            extra["d7_lb_draw_ack"]=False

            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            self._resolve_all_conn(conn,tid,"double7")

            rows=self._matches_conn(conn,tid); by_no={int(m["match_no"]):m for m in rows}
            pairs=[]
            for no in (4,5):
                m=by_no[no]; pairs.append({"match_no":no,"stage":"WB","home_name":m.get("home_name"),"away_name":m.get("away_name")})
            players={r["player_id"]:r["name"] for r in self._fetchall(conn,"SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))}
            candidates=[]
            for no in (1,2,3):
                pid=self._loser_of(mm.get(no))
                if pid: candidates.append({"match_no":no,"player_id":pid,"name":players.get(pid,"?")})
            lucky_no=int(extra["d7_lb_bye_match"]); lucky=next((c for c in candidates if int(c["match_no"])==lucky_no),None)
            result={"pairs":pairs,"candidates":candidates,"selected_lucky":lucky}
            self._publish_live_event_conn(conn,tid,"special_draw",{"special_kind":"double7_combined",**result})
            return result

    def ack_double7_combined_draw(self, tid: str) -> None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double7": return
            if extra.get("d7_wb_draw") and extra.get("d7_lb_bye_match"):
                extra["d7_wb_draw_ack"]=True
                extra["d7_lb_draw_ack"]=True
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
                # The later LB cross can already be drawn on symbolic W/L sources.
                self._resolve_all_conn(conn,tid,"double7")

    def double_wb_draw_state(self, tid: str) -> dict | None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid); fmt=meta["format_key"]
            if fmt not in ("double7","double8"): return None
            mm={int(m["match_no"]):m for m in self._matches_conn(conn,tid)}
            first_nos=(1,2,3) if fmt=="double7" else (1,2,3,4)
            first_next=4 if fmt=="double7" else 5
            if not all(self._match_played(mm.get(i)) for i in first_nos) or self._match_played(mm.get(first_next)): return None
            key="d7_wb_draw" if fmt=="double7" else "d8_wb_draw"; ack_key=key+"_ack"
            draw=extra.get(key)
            if not draw:return {"format_key":fmt,"pairs":[],"ack":False,"selected":False}
            pairs=[]
            for no in ((4,5) if fmt=="double7" else (5,6)):
                m=mm.get(no)
                if m and m.get("home_player_id") and m.get("away_player_id"):
                    pairs.append({"match_no":no,"stage":"WB","home_name":m.get("home_name"),"away_name":m.get("away_name")})
            return {"format_key":fmt,"pairs":pairs,"ack":bool(extra.get(ack_key)),"selected":True}

    def reveal_double_wb_draw(self, tid: str) -> dict:
        rng=random.SystemRandom()
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid); fmt=meta["format_key"]
            if fmt not in ("double7","double8"): raise ValueError("To losowanie nie dotyczy tego formatu.")
            mm={int(m["match_no"]):m for m in self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,))}
            first_nos=(1,2,3) if fmt=="double7" else (1,2,3,4)
            if not all(self._match_played(mm.get(i)) for i in first_nos): raise ValueError("Najpierw dokończ pierwszą rundę Winners Bracket.")
            key="d7_wb_draw" if fmt=="double7" else "d8_wb_draw"; ack_key=key+"_ack"
            if not extra.get(key):
                sources=[f"W:{i}" for i in first_nos]
                if fmt=="double7":
                    draw=json.loads(meta["draw_json"]); sources.append(f"P:{draw['slots']['G']}")
                rng.shuffle(sources)
                pairs=[sources[:2],sources[2:4]]
                # Zwycięzca ostatniego meczu pierwszej rundy powinien dostać jeden pełny mecz odpoczynku.
                last_source=f"W:{first_nos[-1]}"
                if last_source in pairs[0]: pairs=[pairs[1],pairs[0]]
                if fmt=="double7":
                    mapped={"M4H":pairs[0][0],"M4A":pairs[0][1],"M5H":pairs[1][0],"M5A":pairs[1][1]}
                else:
                    mapped={"M5H":pairs[0][0],"M5A":pairs[0][1],"M6H":pairs[1][0],"M6A":pairs[1][1]}
                extra[key]=mapped; extra[ack_key]=False
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            self._resolve_all_conn(conn,tid,fmt)
            rows=self._matches_conn(conn,tid); by_no={int(m["match_no"]):m for m in rows}
            out=[]
            for no in ((4,5) if fmt=="double7" else (5,6)):
                m=by_no[no];out.append({"match_no":no,"stage":"WB","home_name":m.get("home_name"),"away_name":m.get("away_name")})
            result={"format_key":fmt,"pairs":out}
            self._publish_live_event_conn(conn,tid,"special_draw",{"special_kind":"double_wb","format_key":fmt,"pairs":out})
            return result

    def ack_double_wb_draw(self, tid: str) -> None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid);fmt=meta["format_key"]
            if fmt not in ("double7","double8"): return
            key="d7_wb_draw" if fmt=="double7" else "d8_wb_draw"; ack_key=key+"_ack"
            if extra.get(key):
                extra[ack_key]=True
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
                # For DE8 this immediately enables the symbolic LB cross reveal;
                # DE7 also benefits when WB/LB acknowledgements are done separately.
                self._resolve_all_conn(conn,tid,fmt)

    def double7_lb_draw_state(self, tid: str) -> dict | None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double7": return None
            mm={int(m["match_no"]):m for m in self._matches_conn(conn,tid)}
            if not all(self._match_played(mm.get(i)) for i in (1,2,3)) or self._match_played(mm.get(4)): return None
            players={r["player_id"]:r["name"] for r in self._fetchall(conn,"SELECT tp.player_id,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))}
            candidates=[]
            for no in (1,2,3):
                pid=self._loser_of(mm.get(no))
                if pid: candidates.append({"match_no":no,"player_id":pid,"name":players.get(pid,"?")})
            bye=extra.get("d7_lb_bye_match"); selected=next((c for c in candidates if bye and int(c["match_no"])==int(bye)),None)
            return {"candidates":candidates,"selected":selected,"ack":bool(extra.get("d7_lb_draw_ack"))}

    def reveal_double7_lb_bye(self, tid: str) -> dict:
        rng=random.SystemRandom()
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if meta["format_key"]!="double7": raise ValueError("To losowanie nie dotyczy tego formatu.")
            mm={int(m["match_no"]):m for m in self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,))}
            if not all(self._match_played(mm.get(i)) for i in (1,2,3)): raise ValueError("Najpierw rozegraj trzy mecze pierwszej rundy.")
            if not extra.get("d7_lb_bye_match"):
                carry=(extra.get("cross_tournament_priority") or {}).get("priority_by_player_id") or {}
                loser_by_match={no:self._loser_of(mm.get(no)) for no in (1,2,3)}
                new_ids=(extra.get("cross_tournament_priority") or {}).get("new_player_ids") or []
                chosen_pid=weighted_bye_choice([pid for pid in loser_by_match.values() if pid],carry,rng,new_ids) if carry else None
                chosen_no=next((no for no,pid in loser_by_match.items() if chosen_pid and pid==chosen_pid),None)
                extra["d7_lb_bye_match"]=int(chosen_no or rng.choice([1,2,3])); extra["d7_lb_draw_ack"]=False; extra["d7_pairing"]=None
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            self._resolve_all_conn(conn,tid,"double7")
            no=int(extra["d7_lb_bye_match"]); pid=self._loser_of(mm.get(no)); name=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(pid,)) if pid else None
            result={"match_no":no,"player_id":pid,"name":name["name"] if name else "?"}
            self._publish_live_event_conn(conn,tid,"special_draw",{"special_kind":"double7_lb_bye",**result})
            return result

    def ack_double7_lb_draw(self, tid: str) -> None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid)
            if extra.get("d7_lb_bye_match"):
                extra["d7_lb_draw_ack"]=True
                conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
                self._resolve_all_conn(conn,tid,"double7")

    @staticmethod
    def _pair_seen(a: str | None, b: str | None, matches: list[dict]) -> int:
        if not a or not b: return 99
        return sum(1 for m in matches if m.get("home_player_id") and {m.get("home_player_id"),m.get("away_player_id")}=={a,b} and m.get("home_score") is not None)

    def _prepare_double7_pairing_conn(self, conn, tid: str) -> None:
        """Pre-draw the DE7 LB cross as soon as the combined R1 reveal is accepted.

        The two legal routes are source-level equivalents:
        LB-BYE player vs L4/L5 and W6 vs the other WB-SF loser.  At this junction
        an immediate rematch is structurally impossible: the BYE player has not
        played M4/M5, and W6 comes from the separate first LB match.  Therefore the
        two routes are a genuine random draw and can be revealed before M4/M5/M6
        finish, using readable winner/loser placeholders.
        """
        meta,extra=self._meta_extra_conn(conn,tid)
        if meta["format_key"]!="double7" or extra.get("d7_pairing") or not extra.get("d7_lb_bye_match"):
            return
        if not (extra.get("d7_wb_draw_ack") and extra.get("d7_lb_draw_ack")):
            return
        rows=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,)); mm={int(m["match_no"]):m for m in rows}
        bye_player=self._loser_of(mm.get(int(extra["d7_lb_bye_match"])))
        if not bye_player:return
        options=[(4,5),(5,4)]
        bye_sf,w6_sf=random.SystemRandom().choice(options)
        extra["d7_pairing"]={"bye_vs_sf":bye_sf,"w6_vs_sf":w6_sf}
        names={str(r["id"]):str(r.get("name") or "?") for r in self._fetchall(conn,"SELECT id,name FROM players")}
        event={
            "special_kind":"double7_lb_cross","candidate_count":2,"ack":False,"is_random_draw":True,"revealed":False,
            "pairs":[
                {"match_no":7,"stage":"LB","home_player_id":str(bye_player),"home_name":names.get(str(bye_player),"?"),"home_source":f"P:{bye_player}",
                 "away_player_id":None,"away_name":f"Przegrany M{bye_sf}","away_source":f"L:{bye_sf}"},
                {"match_no":8,"stage":"LB","home_player_id":None,"home_name":"Zwycięzca M6","home_source":"W:6",
                 "away_player_id":None,"away_name":f"Przegrany M{w6_sf}","away_source":f"L:{w6_sf}"},
            ],
        }
        extra.setdefault("visible_draws",[]).append(event)
        conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))

    def _prepare_double8_pairing_conn(self, conn, tid: str) -> None:
        """Pre-draw the DE8 LB cross immediately after the WB-SF draw is accepted.

        Routes are W7 vs L5/L6 and W8 vs the other loser.  These branches cannot
        produce an immediate back-to-back rematch at this junction, so both legal
        crossings remain equal and are genuinely randomized.  Drawing them early
        lets the live scheduler know the future route before M5-M8 are complete.
        """
        meta,extra=self._meta_extra_conn(conn,tid)
        if meta["format_key"]!="double8" or extra.get("d8_lb_cross"):
            return
        if not extra.get("d8_wb_draw_ack"):
            return
        a_no,b_no=random.SystemRandom().choice([(5,6),(6,5)])
        extra["d8_lb_cross"]={"PAIR7":a_no,"PAIR8":b_no}
        event={
            "special_kind":"double8_lb_cross","candidate_count":2,"ack":False,"is_random_draw":True,"revealed":False,
            "pairs":[
                {"match_no":9,"stage":"LB","home_player_id":None,"home_name":"Zwycięzca M7","home_source":"W:7",
                 "away_player_id":None,"away_name":f"Przegrany M{a_no}","away_source":f"L:{a_no}"},
                {"match_no":10,"stage":"LB","home_player_id":None,"home_name":"Zwycięzca M8","home_source":"W:8",
                 "away_player_id":None,"away_name":f"Przegrany M{b_no}","away_source":f"L:{b_no}"},
            ],
        }
        extra.setdefault("visible_draws",[]).append(event)
        conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))

    def _prepare_group_playoffs_conn(self, conn, tid: str) -> dict | None:
        meta,extra=self._meta_extra_conn(conn,tid); fmt=meta["format_key"]
        group_formats=("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf")
        if fmt not in group_formats: return None
        if extra.get("playoff_sources"): return extra
        if self._prepare_required_tiebreaks_conn(conn,tid,fmt): return None
        rows=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,)); mm={int(m["match_no"]):m for m in rows}
        if fmt in ("groups6","groups6_full"): group_end=6
        elif fmt in ("groups7","groups7_sf"): group_end=9
        elif fmt in ("groups8_sf","groups8_barrage"): group_end=12
        else: group_end=20
        if not all(self._match_played(mm.get(i)) for i in range(1,group_end+1)): return None
        ta=self._table_from_conn(conn,tid,"A"); tb=self._table_from_conn(conn,tid,"B")

        def last_play(pid):
            nums=[i for i in range(1,group_end+1) if pid in (mm[i].get("home_player_id"),mm[i].get("away_player_id"))]
            return max(nums) if nums else 0

        last_group={mm[group_end].get("home_player_id"),mm[group_end].get("away_player_id")}
        orders=[[0,1],[1,0]]

        if fmt in ("groups6","groups7_sf","groups8_sf","groups10_sf"):
            pairings=[("POS:A:1","POS:B:2"),("POS:B:1","POS:A:2")]
            ids=[(ta[0]["player_id"],tb[1]["player_id"]),(tb[0]["player_id"],ta[1]["player_id"])]
            start_no={"groups6":7,"groups7_sf":10,"groups8_sf":13,"groups10_sf":21}[fmt]

            def cost(order):
                waits=[]
                for slot,i in enumerate(order):
                    mno=start_no+slot
                    waits += [mno-last_play(pid)-1 for pid in ids[i]]
                b2b=sum(pid in last_group for pid in ids[order[0]])
                if fmt=="groups8_sf":
                    return (b2b, -min(waits), -sum(waits))
                return (max(waits),b2b,sum(waits))

            # In groups10_sf the semifinal identities are part of the format itself:
            # M21 = A1-B2, M22 = B1-A2.  We reveal them, never reshuffle them.
            order=[0,1] if fmt=="groups10_sf" else min(orders,key=cost)
            p1,p2=[pairings[i] for i in order]
            if fmt=="groups6":
                src={"G6:SF7H":p1[0],"G6:SF7A":p1[1],"G6:SF8H":p2[0],"G6:SF8A":p2[1]}
            elif fmt=="groups7_sf":
                src={"G7S:SF10H":p1[0],"G7S:SF10A":p1[1],"G7S:SF11H":p2[0],"G7S:SF11A":p2[1]}
            elif fmt=="groups8_sf":
                src={"G8S:SF13H":p1[0],"G8S:SF13A":p1[1],"G8S:SF14H":p2[0],"G8S:SF14A":p2[1]}
            else:
                # Marker/data for the deterministic reveal. The actual M21/M22 sources
                # remain POS:A:1/POS:B:2 and POS:B:1/POS:A:2 in the schedule.
                src={"G10:SF21H":p1[0],"G10:SF21A":p1[1],"G10:SF22H":p2[0],"G10:SF22A":p2[1]}
            display=[p1,p2]

        elif fmt=="groups8_barrage":
            # Ścieżka A: 1A czeka na zwycięzcę 2B–3A. Ścieżka B analogicznie.
            paths=[("POS:B:2","POS:A:3","POS:A:1"),("POS:A:2","POS:B:3","POS:B:1")]
            ids=[(tb[1]["player_id"],ta[2]["player_id"],ta[0]["player_id"]),(ta[1]["player_id"],tb[2]["player_id"],tb[0]["player_id"])]

            def cost(order):
                first=ids[order[0]][:2]
                b2b=sum(pid in last_group for pid in first)
                waits=[]
                for slot,i in enumerate(order):
                    bno=13+slot; sfno=15+slot; bh,ba,direct=ids[i]
                    waits += [bno-last_play(bh)-1,bno-last_play(ba)-1,sfno-last_play(direct)-1]
                return (b2b, -min(waits), -sum(waits))

            order=min(orders,key=cost); p1,p2=[paths[i] for i in order]
            src={
                "G8B:B13H":p1[0],"G8B:B13A":p1[1],"G8B:B14H":p2[0],"G8B:B14A":p2[1],
                "G8B:SF15H":p1[2],"G8B:SF16H":p2[2],
            }
            display=[p1[:2],p2[:2]]

        else:
            pairings=[("POS:A:2","POS:B:3","POS:B:1"),("POS:B:2","POS:A:3","POS:A:1")]
            ids=[(ta[1]["player_id"],tb[2]["player_id"],tb[0]["player_id"]),(tb[1]["player_id"],ta[2]["player_id"],ta[0]["player_id"])]
            qbase,sfbase=(7,9) if fmt=="groups6_full" else (10,12)

            def cost(order):
                waits=[]
                for slot,i in enumerate(order):
                    qno=qbase+slot; sfno=sfbase+slot; qh,qa,direct=ids[i]
                    waits += [qno-last_play(qh)-1,qno-last_play(qa)-1,sfno-last_play(direct)-1]
                b2b=sum(pid in last_group for pid in ids[order[0]][:2])
                return (max(waits),b2b,sum(waits))

            order=min(orders,key=cost); q1,q2=[pairings[i] for i in order]
            if fmt=="groups6_full":
                src={"G6F:QF7H":q1[0],"G6F:QF7A":q1[1],"G6F:QF8H":q2[0],"G6F:QF8A":q2[1],"G6F:SF9H":q1[2],"G6F:SF10H":q2[2]}
            else:
                src={"G7:QF10H":q1[0],"G7:QF10A":q1[1],"G7:QF11H":q2[0],"G7:QF11A":q2[1],"G7:SF12H":q1[2],"G7:SF13H":q2[2]}
            display=[q1[:2],q2[:2]]

        extra["playoff_sources"]=src; extra["playoff_display_sources"]=display
        conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
        self._resolve_all_conn(conn,tid,fmt)
        rows2=self._matches_conn(conn,tid); mm2={int(m["match_no"]):m for m in rows2}
        if fmt in ("groups6","groups6_full"): start=7
        elif fmt in ("groups7","groups7_sf"): start=10
        elif fmt in ("groups8_sf","groups8_barrage"): start=13
        else: start=21
        pairs=[]
        for no in range(start,start+2):
            m=mm2.get(no) or {}
            if m.get("home_player_id") and m.get("away_player_id"):
                pairs.append({"match_no":no,"stage":m.get("stage"),"home_name":m.get("home_name"),"away_name":m.get("away_name")})
        direct=[]
        if fmt in ("groups6_full","groups7","groups8_barrage"):
            direct=[{"group":"A","name":ta[0]["name"]},{"group":"B","name":tb[0]["name"]}]
        self._publish_live_event_conn(conn,tid,"special_draw",{"special_kind":"group_playoffs","format_key":fmt,"pairs":pairs,"direct":direct,"is_random_draw":False})
        return extra

    def group_playoff_reveal_state(self, tid: str) -> dict | None:
        with self.connect() as conn:
            extra=self._prepare_group_playoffs_conn(conn,tid)
            if not extra or extra.get("playoff_reveal_ack"): return None
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)); fmt=meta["format_key"]
            rows=self._matches_conn(conn,tid); mm={int(m["match_no"]):m for m in rows}
            if fmt in ("groups6","groups6_full"): start=7
            elif fmt in ("groups7","groups7_sf"): start=10
            elif fmt in ("groups8_sf","groups8_barrage"): start=13
            else: start=21
            pairs=[]
            for no in range(start,start+2):
                m=mm[no]
                if m.get("home_player_id") and m.get("away_player_id"):
                    pairs.append({"match_no":no,"stage":m["stage"],"home_name":m.get("home_name"),"away_name":m.get("away_name")})
            tables={"A":self._table_from_conn(conn,tid,"A"),"B":self._table_from_conn(conn,tid,"B")}
            direct=[]
            if fmt in ("groups6_full","groups7","groups8_barrage"):
                direct=[{"group":"A","name":tables["A"][0]["name"]},{"group":"B","name":tables["B"][0]["name"]}]
            return {"format_key":fmt,"pairs":pairs,"direct":direct,"is_random_draw":False}

    def ack_group_playoffs(self, tid: str) -> None:
        with self.connect() as conn:
            meta,extra=self._meta_extra_conn(conn,tid); extra=self._prepare_group_playoffs_conn(conn,tid) or extra
            extra["playoff_reveal_ack"]=True
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            self._resolve_all_conn(conn,tid,meta["format_key"])

    def match_ai_context(self, tid: str, match_no: int) -> dict:
        """Authoritative FIFA Night context for a vision scan.

        The physical EA FC screen may place either club on the left/right.  The app
        therefore identifies participants by the club assigned in tournament_players,
        not by UI side.  home/away is kept only as an internal bracket slot needed by
        the existing result engine.
        """
        with self.connect() as conn:
            row=self._fetchone(conn,"""
                SELECT m.*,fm.format_key,t.game_version,
                       hp.name AS home_player_name,ap.name AS away_player_name,
                       CASE WHEN m.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN m.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team
                FROM matches m
                JOIN tournaments t ON t.id=m.tournament_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=m.tournament_id
                LEFT JOIN players hp ON hp.id=m.home_player_id
                LEFT JOIN players ap ON ap.id=m.away_player_id
                LEFT JOIN tournament_players htp ON htp.tournament_id=m.tournament_id AND htp.player_id=m.home_player_id
                LEFT JOIN tournament_players atp ON atp.tournament_id=m.tournament_id AND atp.player_id=m.away_player_id
                WHERE m.tournament_id=? AND m.match_no=?
            """,(tid,int(match_no)))
        if not row:
            raise ValueError("Nie znaleziono meczu.")
        if not row.get("home_player_id") or not row.get("away_player_id"):
            raise ValueError("Ten mecz nie ma jeszcze ustalonych graczy.")
        fmt=str(row.get("format_key") or "")
        stage=str(row.get("stage") or "")
        is_de_final=fmt.startswith("double") and stage=="FINAL"
        participants=[
            {"slot":"home","player_id":str(row.get("home_player_id") or ""),"player_name":str(row.get("home_player_name") or ""),"team":str(row.get("home_team") or "")},
            {"slot":"away","player_id":str(row.get("away_player_id") or ""),"player_name":str(row.get("away_player_name") or ""),"team":str(row.get("away_team") or "")},
        ]
        return {
            "tournament_id":str(tid),"match_no":int(match_no),"stage":stage,"format_key":fmt,"game_version":normalize_game_version(row.get("game_version")),
            "participants":participants,
            # Existing DE logic stores the Winners Bracket +1 on the internal home slot.
            "de_wb_advantage_player_id":str(row.get("home_player_id") or "") if is_de_final else None,
            "de_wb_advantage_team":str(row.get("home_team") or "") if is_de_final else None,
            "de_wb_bonus":1 if is_de_final else 0,
        }

    def match_events(self, tid: str, match_no: int) -> list[dict]:
        """Detailed event timeline available for new scanned/confirmed matches."""
        with self.connect() as conn:
            rows=self._fetchall(conn,"""
                SELECT * FROM match_events
                WHERE tournament_id=? AND match_no=?
                ORDER BY event_order,id
            """,(tid,int(match_no)))
        for r in rows:
            try:r["source_images"]=json.loads(r.get("source_images_json") or "[]")
            except Exception:r["source_images"]=[]
            r["synthetic_de"]=bool(int(r.get("synthetic_de") or 0))
        return rows

    def _event_edit_snapshot_conn(self, conn, tid: str, match_no: int) -> dict:
        t=self._fetchone(conn,"SELECT status,game_version FROM tournaments WHERE id=?",(tid,))
        if not t or t.get("status") not in ("active","completed","abandoned"):
            raise ValueError("Nie znaleziono rozegranej rozgrywki.")
        m=next((x for x in self._matches_conn(conn,tid) if int(x["match_no"])==int(match_no)),None)
        if not m or m.get("home_score") is None or m.get("away_score") is None or m.get("match_status") in ("forfeit","skipped","saving"):
            raise ValueError("Events można edytować tylko w faktycznie rozegranym meczu.")
        meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)) or {}
        events=self._fetchall(conn,"SELECT * FROM match_events WHERE tournament_id=? AND match_no=? ORDER BY event_order,id",(tid,match_no))
        scorers=self._fetchall(conn,"SELECT * FROM match_scorers WHERE tournament_id=? AND match_no=? ORDER BY id",(tid,match_no))
        revision=hashlib.sha256(json.dumps([m.get(k) for k in ('home_score','away_score','home_penalties','away_penalties','home_player_id','away_player_id','home_team','away_team','played_at','match_status')]+[events,scorers],sort_keys=True,default=str).encode()).hexdigest()
        for e in events:
            try:e['source_images']=json.loads(e.get('source_images_json') or '[]')
            except (TypeError,ValueError):e['source_images']=[]
            e['synthetic_de']=bool(e.get('synthetic_de'))
        return {'match':m,'events':events,'scorers':scorers,'revision':revision,'format_key':meta.get('format_key',''),'game_version':t.get('game_version')}

    def event_edit_snapshot(self, tid: str, match_no: int) -> dict:
        with self.connect() as conn:
            return self._event_edit_snapshot_conn(conn,tid,int(match_no))

    def edit_completed_events(self, tid: str, match_no: int, revision: str, events: list[dict]) -> dict:
        """Edit only timeline/scorers. No result, bracket, finance or absence replay.

        Preserve the original group fair-play contribution for already adjudicated
        play, separately from corrected statistics. Reject stale edits atomically.
        """
        match_no=int(match_no)
        if not isinstance(events,list) or len(events)>250: raise ValueError("Za dużo zdarzeń.")
        allowed={'normal_goal','penalty_goal','own_goal','penalty_miss','yellow_card','red_card','injury','substitution'}
        if any(not isinstance(e,dict) or e.get('event_type') not in allowed for e in events):
            raise ValueError("Nieprawidłowy rodzaj zdarzenia.")
        for e in events:
            label=str(e.get('minute_label') or '').strip().rstrip("’′'")
            if label and not re.fullmatch(r'\d{1,3}(?:\s*\+\s*\d{1,2})?',label):raise ValueError("Nieprawidłowa minuta zdarzenia.")
        with self.connect() as conn:
            if self.is_postgres:
                self._fetchone(conn,"SELECT match_no FROM matches WHERE tournament_id=? AND match_no=? FOR UPDATE",(tid,match_no))
            else: conn.execute("BEGIN IMMEDIATE")
            old=self._event_edit_snapshot_conn(conn,tid,match_no)
            if old['revision']!=revision: raise MatchAlreadyDecidedError("Events lub wynik zmieniły się na innym urządzeniu. Otwórz edycję ponownie.")
            m=old['match'];fmt=str(old['format_key']);hs=int(m['home_score']);ass=int(m['away_score'])
            # Compare editable goal fields before validation. An existing bad timeline
            # must not block a card-only correction, nor be silently rewritten.
            goal_types={'normal_goal','penalty_goal','own_goal'}
            def goal_signature(e):
                label=str(e.get('minute_label') or '').strip().rstrip("’′'").replace(' ','')
                if not label and e.get('minute') is not None:
                    label=str(e['minute'])+('+'+str(e['stoppage']) if e.get('stoppage') is not None else '')
                return (str(e.get('event_type')),str(e.get('actor_player_id') or '').strip(),
                        ' '.join(str(e.get('footballer_name') or '').split()),label,
                        ' '.join(str(e.get('related_footballer_name') or '').split()))
            old_goals=[e for e in old['events'] if e.get('event_type') in goal_types]
            new_goals=[e for e in events if e.get('event_type') in goal_types]
            changed_goals=[goal_signature(e) for e in old_goals]!=[goal_signature(e) for e in new_goals]
            if changed_goals:
                # Any actual goal change still requires a complete, valid timeline.
                normalized,validation=_normalize_events_for_save(m,fmt,hs,ass,events,allow_incomplete=True)
                if not validation['complete']:
                    raise ValueError("Aby zmienić gole, uzupełnij wszystkie bramki zgodnie z zapisanym wynikiem. Same kartki można poprawić bez uzupełniania starych strzelców.")
            else:
                # Preserve the stored goal credit/DE marker and scorer list, never
                # trusting client-supplied derived fields. Validate non-goals alone.
                normalized=[];saved_goals=iter(old_goals)
                for order,raw in enumerate(events):
                    if raw['event_type'] in goal_types:
                        event=dict(next(saved_goals))
                    else:
                        single,_=_normalize_events_for_save(m,fmt,0,0,[raw])
                        event=single[0]
                    normalized.append((order,event))
                normalized.sort(key=lambda pair:(999 if pair[1].get('minute') is None else int(pair[1]['minute']),-1 if pair[1].get('stoppage') is None else int(pair[1]['stoppage']),pair[0]))
                normalized=[e for _,e in normalized]
                for order,e in enumerate(normalized,1):e['event_order']=order
            # Keep the original contribution per played match, not a whole group:
            # future matches and replays still contribute normally.
            if m.get('stage')=='GROUP' and m.get('group_name'):
                if self.is_postgres: self._fetchone(conn,"SELECT tournament_id FROM flex_tournament_meta WHERE tournament_id=? FOR UPDATE",(tid,))
                _,extra=self._meta_extra_conn(conn,tid)
                freeze=extra.setdefault('historical_event_fair_play',{})
                key=str(match_no);stamp=str(m.get('played_at') or '')
                if freeze.get(key,{}).get('played_at')!=stamp:
                    counts={}
                    for e in old['events']:
                        if e.get('event_type') in ('yellow_card','red_card'):
                            pid=str(e.get('actor_player_id') or '')
                            counts[pid]=counts.get(pid,0)+(1 if e['event_type']=='yellow_card' else 3)
                    freeze[key]={'played_at':stamp,'points':counts}
                    conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            self._save_match_events_conn(conn,tid,match_no,normalized)
            if changed_goals:
                scorers=self._aggregate_scorers_from_events(normalized,str(m['home_player_id']),str(m['away_player_id']),str(m.get('home_team') or ''),str(m.get('away_team') or ''))
                self._save_scorers_conn(conn,tid,match_no,hs,ass,scorers)
        # Learn only after successful commit, using original club provenance.
        for raw in events:
            actor=str(raw.get('actor_player_id') or '')
            side='home' if actor==str(m['home_player_id']) else 'away'
            team=str(m.get(side+'_team') or '')
            if team:
                try: self.learn_saved_event_names(old['game_version'],team,raw)
                except Exception: pass  # The committed correction is authoritative.
        return self.event_edit_snapshot(tid,match_no)

    def events_integrity_report(self) -> dict:
        """Read-only inspection of stored official Events. No guesses about card color."""
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            statuses={str(x['id']):x['status'] for x in self._fetchall(conn,"SELECT id,status FROM tournaments WHERE is_test=0")}
            events=self._fetchall(conn,"SELECT me.* FROM match_events me JOIN tournaments t ON t.id=me.tournament_id WHERE t.is_test=0 AND t.status IN ('active','completed','abandoned')")
            scorers=self._fetchall(conn,"SELECT ms.* FROM match_scorers ms JOIN tournaments t ON t.id=ms.tournament_id WHERE t.is_test=0 AND t.status IN ('active','completed','abandoned')")
        event_by=defaultdict(list);scorer_by=defaultdict(list)
        for e in events:event_by[(str(e['tournament_id']),int(e['match_no']))].append(e)
        for e in scorers:scorer_by[(str(e['tournament_id']),int(e['match_no']))].append(e)
        issues=[];legacy=0;aliases={};name_variants=defaultdict(set)
        def add(m,kind,detail):
            issues.append({'tournament_id':m['tournament_id'],'match_no':m['match_no'],'tournament_status':statuses.get(str(m['tournament_id'])),'played_at':m.get('played_at'),'home_name':m.get('home_name'),'away_name':m.get('away_name'),'kind':kind,'detail':detail})
        for m in matches:
            key=(str(m['tournament_id']),int(m['match_no']));rows=event_by[key];stored=scorer_by[key]
            if not rows:legacy+=1
            home,away=str(m['home_player_id']),str(m['away_player_id']);expected=self._stats_score_pair(m)
            counts=[0,0];actual=defaultdict(int);seen=set()
            for e in rows:
                typ=e.get('event_type');actor=str(e.get('actor_player_id') or '');credit=str(e.get('credited_player_id') or '')
                if actor not in (home,away):add(m,'invalid_actor','Zdarzenie bez poprawnego przypisania do uczestnika.')
                sig=(typ,e.get('minute'),e.get('stoppage'),actor,self._norm_scorer_name(e.get('footballer_name')),self._norm_scorer_name(e.get('related_footballer_name')))
                if sig in seen:add(m,'possible_duplicate','Powtórzony identyczny wpis Events — do sprawdzenia na zdjęciu.')
                seen.add(sig)
                if typ in ('normal_goal','penalty_goal','own_goal') and not e.get('synthetic_de'):
                    if credit not in (home,away):add(m,'invalid_credit','Gol nieprzypisany do gracza.')
                    else:
                        side='home' if credit==home else 'away';counts[0 if side=='home' else 1]+=1
                        if typ!='own_goal':
                            if not str(e.get('footballer_name') or '').strip():add(m,'missing_scorer','Gol bez nazwiska strzelca.')
                            actual[(side,self._norm_scorer_name(e.get('footballer_name')))]+=1
            stored_counts=defaultdict(int)
            for x in stored:
                name=str(x.get('scorer_name') or '').strip();team=str(x.get('team_name') or '').strip();side=str(x.get('side') or '')
                stored_counts[(side,self._norm_scorer_name(name))]+=int(x.get('goals') or 0)
                lookup=(normalize_game_version(m.get('game_version')),team,name)
                if lookup not in aliases:aliases[lookup]=self.resolve_footballer_name(*lookup)
                res=aliases[lookup]
                if res.get('status') in ('remembered','exact','auto'):
                    name_variants[(lookup[0],team,str(res.get('name') or name))].add(name)
            if rows and tuple(counts)!=expected:add(m,'incomplete_or_excess_goals',f"Events: {counts[0]}:{counts[1]}, wynik z gry: {expected[0]}:{expected[1]}. Może to być niepełny zapis historyczny.")
            elif rows and dict(actual)!=dict(stored_counts):add(m,'scorer_mismatch','Lista strzelców różni się od kompletnego przebiegu Events.')
            if any(sum(v for (side,_),v in stored_counts.items() if side==x)>expected[n] for n,x in enumerate(('home','away'))):add(m,'excess_scorers','Liczba goli strzelców przekracza wynik z gry.')
        variants=[{'game_version':v,'team':t,'canonical':n,'variants':sorted(names)} for (v,t,n),names in name_variants.items() if len(names)>1]
        return {'matches_checked':len(matches),'without_events':legacy,'issues':issues,'known_name_variants':variants}

    def _upsert_match_summary_stats_conn(self, conn, tid: str, match_no: int, game_version: str, parser_version: str, stats: dict, confidence: dict | None = None) -> None:
        stamp=now_iso()
        conn.execute(self._sql("""
            INSERT INTO match_summary_stats (
                tournament_id,match_no,game_version,parser_version,stats_json,confidence_json,created_at,updated_at
            ) VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(tournament_id,match_no) DO UPDATE SET
                game_version=excluded.game_version, parser_version=excluded.parser_version,
                stats_json=excluded.stats_json, confidence_json=excluded.confidence_json,
                updated_at=excluded.updated_at
        """),(str(tid),int(match_no),normalize_game_version(game_version),str(parser_version or "summary-v3"),
            json.dumps(stats or {},ensure_ascii=False,allow_nan=False),json.dumps(confidence or {},ensure_ascii=False,allow_nan=False),stamp,stamp))

    def upsert_match_summary_stats(self, tid: str, match_no: int, game_version: str, parser_version: str, stats: dict, confidence: dict | None = None) -> None:
        """Explicit maintenance/import path; normal gameplay saves Summary atomically with result."""
        stats,_=clean_summary(stats)
        with self.connect() as conn:
            self._upsert_match_summary_stats_conn(conn,tid,match_no,game_version,parser_version,stats,confidence)

    def match_summary_stats(self, tid: str, match_no: int) -> dict | None:
        with self.connect() as conn:
            row=self._fetchone(conn,"""
                SELECT tournament_id,match_no,game_version,parser_version,stats_json,confidence_json,created_at,updated_at
                FROM match_summary_stats WHERE tournament_id=? AND match_no=?
            """,(str(tid),int(match_no)))
        if not row:return None
        try:row["stats"]=json.loads(row.pop("stats_json") or "{}")
        except Exception:row["stats"]={}
        try:row["confidence"]=json.loads(row.pop("confidence_json") or "{}")
        except Exception:row["confidence"]={}
        return row

    def _save_match_events_conn(self, conn, tid: str, match_no: int, events: list[dict] | None) -> None:
        """Replace the detailed timeline for one match.

        Events are already mapped by the backend from the club shown on the EA FC
        screen to the FIFA Night participant who owns that assigned club.
        """
        conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=? AND match_no=?"),(tid,int(match_no)))
        if not events:return
        allowed={"normal_goal","penalty_goal","own_goal","penalty_miss","yellow_card","red_card","injury","substitution"}
        for idx,raw in enumerate(events,1):
            et=str(raw.get("event_type") or "").strip()
            if et not in allowed:continue
            minute=raw.get("minute");stoppage=raw.get("stoppage")
            try: minute=int(minute) if minute is not None else None
            except Exception: minute=None
            try: stoppage=int(stoppage) if stoppage is not None else None
            except Exception: stoppage=None
            footballer=" ".join(str(raw.get("footballer_name") or "").strip().split())
            related=" ".join(str(raw.get("related_footballer_name") or "").strip().split())
            actor_team=" ".join(str(raw.get("actor_team_name") or "").strip().split())
            credited_team=" ".join(str(raw.get("credited_team_name") or "").strip().split())
            order=raw.get("event_order")
            try:order=int(order)
            except Exception:order=idx
            sources=raw.get("source_images") or []
            sources=[int(x) for x in sources if str(x).isdigit()]
            conn.execute(self._sql("""
                INSERT INTO match_events (
                    id,tournament_id,match_no,event_order,event_type,minute,stoppage,minute_label,
                    actor_player_id,credited_player_id,actor_team_name,credited_team_name,
                    footballer_name,normalized_footballer,related_footballer_name,
                    synthetic_de,confidence,source_images_json,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """),(
                str(uuid.uuid4()),tid,int(match_no),order,et,minute,stoppage,str(raw.get("minute_label") or ""),
                str(raw.get("actor_player_id") or "") or None,str(raw.get("credited_player_id") or "") or None,
                actor_team,credited_team,footballer,self._norm_scorer_name(footballer),related,
                1 if raw.get("synthetic_de") else 0,str(raw.get("confidence") or ""),json.dumps(sources),now_iso()
            ))

    def _serve_active_absences_conn(self, conn, tid: str, match_no: int, player_ids: list[str]) -> None:
        """Serve existing one-match absences when a player actually plays their next match.

        The scheduler may defer matches, so match number is irrelevant. Whichever match is
        actually saved next for the FIFA Night player consumes every active absence that
        originated in an earlier match. New absences from the match being saved are added
        only afterwards and therefore remain active for the following match.
        """
        for pid in {str(x or "") for x in player_ids if str(x or "")}:
            conn.execute(self._sql("""
                UPDATE tournament_absences
                SET served_match_no=?, served_at=?
                WHERE tournament_id=? AND player_id=? AND served_match_no IS NULL AND source_match_no<>?
            """),(int(match_no),now_iso(),tid,pid,int(match_no)))

    def _sync_absences_from_events_conn(self, conn, tid: str, match_no: int, events: list[dict] | None) -> None:
        """Create next-match absences from reds, injuries, second-yellow reds and yellow accumulation."""
        # Re-saving/replacing a scan for the same match must not duplicate sanctions.
        conn.execute(self._sql("DELETE FROM tournament_absences WHERE tournament_id=? AND source_match_no=?"),(tid,int(match_no)))
        seen=set()
        yellow_rows: dict[tuple[str,str], list[str]] = defaultdict(list)
        for e in events or []:
            et=str(e.get("event_type") or "")
            pid=str(e.get("actor_player_id") or "").strip()
            footballer=" ".join(str(e.get("footballer_name") or "").strip().split())
            if not pid or not footballer:
                continue
            norm=self._norm_scorer_name(footballer)
            if et=="yellow_card":
                yellow_rows[(pid,norm)].append(footballer)
                continue
            if et not in {"red_card","injury"}:
                continue
            reason="red_card" if et=="red_card" else "injury"
            key=(pid,norm,reason)
            if key in seen:
                continue
            seen.add(key)
            conn.execute(self._sql("""
                INSERT INTO tournament_absences (
                    id,tournament_id,player_id,footballer_name,normalized_footballer,reason,
                    source_match_no,served_match_no,created_at,served_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """),(str(uuid.uuid4()),tid,pid,footballer,norm,reason,int(match_no),None,now_iso(),None))

        # EA FC 27 may show a dismissal for two yellows as two yellow rows only.
        # Treat that as ONE next-match suspension and do not also issue yellow-accumulation
        # for the same pair. The visible yellow events remain stored for statistics/history.
        second_yellow_keys=set()
        for (pid,norm),names in yellow_rows.items():
            if len(names)<2:
                continue
            footballer=names[-1]
            second_yellow_keys.add((pid,norm))
            conn.execute(self._sql("""
                INSERT INTO tournament_absences (
                    id,tournament_id,player_id,footballer_name,normalized_footballer,reason,
                    source_match_no,served_match_no,created_at,served_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """),(str(uuid.uuid4()),tid,pid,footballer,norm,"second_yellow_red",int(match_no),None,now_iso(),None))

        # Tournament rule: every second yellow collected across DIFFERENT matches by
        # the same footballer produces a one-match suspension. Same-match double yellow
        # is handled above as a sending-off and must not create a second punishment.
        for (pid,norm),names in yellow_rows.items():
            if (pid,norm) in second_yellow_keys:
                continue
            footballer=names[-1]
            row=self._fetchone(conn,"""
                SELECT COUNT(*) AS c FROM match_events
                WHERE tournament_id=? AND actor_player_id=? AND normalized_footballer=? AND event_type='yellow_card'
            """,(tid,pid,norm)) or {}
            yellow_total=int(row.get("c") or 0)
            second_yellow_matches=self._fetchone(conn,"""
                SELECT COUNT(DISTINCT match_no) AS c FROM (
                    SELECT match_no FROM match_events
                    WHERE tournament_id=? AND actor_player_id=? AND normalized_footballer=? AND event_type='yellow_card'
                    GROUP BY match_no HAVING COUNT(*)>=2
                ) q
            """,(tid,pid,norm)) or {}
            # Remove yellow cards already consumed by same-match second-yellow dismissals.
            eligible_yellows=max(0,yellow_total-2*int(second_yellow_matches.get("c") or 0))
            sanctions=self._fetchone(conn,"""
                SELECT COUNT(*) AS c FROM tournament_absences
                WHERE tournament_id=? AND player_id=? AND normalized_footballer=? AND reason='yellow_accumulation'
            """,(tid,pid,norm)) or {}
            consumed_pairs=int(sanctions.get("c") or 0)
            if eligible_yellows < 2*(consumed_pairs+1):
                continue
            conn.execute(self._sql("""
                INSERT INTO tournament_absences (
                    id,tournament_id,player_id,footballer_name,normalized_footballer,reason,
                    source_match_no,served_match_no,created_at,served_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """),(str(uuid.uuid4()),tid,pid,footballer,norm,"yellow_accumulation",int(match_no),None,now_iso(),None))

    def active_absences(self, tid: str) -> list[dict]:
        """Unserved tournament-only absences, enriched with FIFA Night player/team."""
        with self.connect() as conn:
            return self._fetchall(conn,"""
                SELECT a.*, p.name AS player_name, tp.team AS team_name
                FROM tournament_absences a
                JOIN players p ON p.id=a.player_id
                LEFT JOIN tournament_players tp ON tp.tournament_id=a.tournament_id AND tp.player_id=a.player_id
                WHERE a.tournament_id=? AND a.served_match_no IS NULL
                ORDER BY a.created_at,a.footballer_name
            """,(tid,))

    def tournament_absences(self, tid: str, include_served: bool = False) -> list[dict]:
        with self.connect() as conn:
            where="" if include_served else " AND a.served_match_no IS NULL"
            return self._fetchall(conn,f"""
                SELECT a.*, p.name AS player_name, tp.team AS team_name
                FROM tournament_absences a
                JOIN players p ON p.id=a.player_id
                LEFT JOIN tournament_players tp ON tp.tournament_id=a.tournament_id AND tp.player_id=a.player_id
                WHERE a.tournament_id=?{where}
                ORDER BY a.created_at,a.footballer_name
            """,(tid,))

    def _aggregate_scorers_from_events(self, events: list[dict] | None, home_pid: str, away_pid: str,
                                       home_team: str, away_team: str) -> dict:
        """Convert detailed goal events back to the legacy match_scorers payload.

        Penalty goals count for the footballer. Own goals (including the technical DE
        bonus) never do. This keeps all existing scorer/Awards code working unchanged.
        """
        totals={"home":defaultdict(int),"away":defaultdict(int)}
        for e in events or []:
            if str(e.get("event_type") or "") not in {"normal_goal","penalty_goal"}:continue
            if e.get("synthetic_de"):continue
            name=" ".join(str(e.get("footballer_name") or "").strip().split())
            if not name:continue
            credited=str(e.get("credited_player_id") or "")
            if credited==str(home_pid):totals["home"][name]+=1
            elif credited==str(away_pid):totals["away"][name]+=1
        return {
            "home":{"team":home_team,"items":[{"name":n,"goals":g} for n,g in totals["home"].items()]},
            "away":{"team":away_team,"items":[{"name":n,"goals":g} for n,g in totals["away"].items()]},
        }

    def player_event_stats(self) -> list[dict]:
        """Raw new-era discipline/penalty counters for FIFA Night players.

        Used later by Statistics/Awards. Penalties awarded include both scored and
        missed penalties. Shoot-out kicks are never written to match_events.
        """
        with self.connect() as conn:
            rows=self._fetchall(conn,"""
                SELECT p.id AS player_id,p.name AS player_name,
                       SUM(CASE WHEN me.event_type='yellow_card' THEN 1 ELSE 0 END) AS yellows,
                       SUM(CASE WHEN me.event_type='red_card' THEN 1 ELSE 0 END) AS reds,
                       SUM(CASE WHEN me.event_type IN ('penalty_goal','penalty_miss') THEN 1 ELSE 0 END) AS penalties_awarded,
                       SUM(CASE WHEN me.event_type='penalty_goal' THEN 1 ELSE 0 END) AS penalties_scored,
                       SUM(CASE WHEN me.event_type='penalty_miss' THEN 1 ELSE 0 END) AS penalties_missed,
                       SUM(CASE WHEN me.event_type='own_goal' AND COALESCE(me.synthetic_de,0)=0 THEN 1 ELSE 0 END) AS own_goals
                FROM players p
                JOIN match_events me ON me.actor_player_id=p.id
                JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0
                GROUP BY p.id,p.name ORDER BY p.name
            """)
        return [{**r,**{k:int(r.get(k) or 0) for k in ("yellows","reds","penalties_awarded","penalties_scored","penalties_missed","own_goals")}} for r in rows]

    def player_detailed_event_stats(self, pid: str) -> dict:
        """Detailed new-era event counters for one FIFA Night player.

        These statistics intentionally use only official, non-test matches for which
        match_events exist. Older matches remain valid in the legacy statistics but
        cannot contribute to cards, penalties or minute-based records.
        """
        pid=str(pid or "")
        empty={
            "coverage_matches":0,"yellow_cards":0,"red_cards":0,"cards_total":0,
            "penalties_awarded":0,"penalties_scored":0,"penalties_missed":0,
            "own_goals":0,"detailed_goals":0,"goals_90_plus":0,"extra_time_goals":0,
            "fastest_goal":None,"latest_goal":None,
        }
        if not pid:return empty
        with self.connect() as conn:
            coverage=self._fetchone(conn,"""
                SELECT COUNT(*) AS c FROM (
                    SELECT DISTINCT m.tournament_id,m.match_no
                    FROM matches m
                    JOIN tournaments t ON t.id=m.tournament_id
                    JOIN match_events me ON me.tournament_id=m.tournament_id AND me.match_no=m.match_no
                    WHERE t.is_test=0 AND t.status IN ('active','completed','abandoned')
                      AND (m.home_player_id=? OR m.away_player_id=?)
                ) x
            """,(pid,pid))
            actor=self._fetchone(conn,"""
                SELECT
                    SUM(CASE WHEN me.event_type='yellow_card' THEN 1 ELSE 0 END) AS yellow_cards,
                    SUM(CASE WHEN me.event_type='red_card' THEN 1 ELSE 0 END) AS red_cards,
                    SUM(CASE WHEN me.event_type IN ('penalty_goal','penalty_miss') THEN 1 ELSE 0 END) AS penalties_awarded,
                    SUM(CASE WHEN me.event_type='penalty_goal' THEN 1 ELSE 0 END) AS penalties_scored,
                    SUM(CASE WHEN me.event_type='penalty_miss' THEN 1 ELSE 0 END) AS penalties_missed,
                    SUM(CASE WHEN me.event_type='own_goal' AND COALESCE(me.synthetic_de,0)=0 THEN 1 ELSE 0 END) AS own_goals
                FROM match_events me
                JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.is_test=0 AND t.status IN ('active','completed','abandoned') AND me.actor_player_id=?
            """,(pid,)) or {}
            card_rows=self._fetchall(conn,"""
                SELECT me.tournament_id,me.match_no,me.event_type,me.actor_player_id,
                       me.footballer_name,me.normalized_footballer,me.event_order,me.id
                FROM match_events me
                JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.is_test=0 AND t.status IN ('active','completed','abandoned')
                  AND me.actor_player_id=? AND me.event_type IN ('yellow_card','red_card')
                ORDER BY me.tournament_id,me.match_no,me.event_order,me.id
            """,(pid,))
            goals=self._fetchall(conn,"""
                SELECT me.minute,me.stoppage,me.minute_label,me.footballer_name,me.credited_team_name,
                       me.event_type,me.created_at
                FROM match_events me
                JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.is_test=0 AND t.status IN ('active','completed','abandoned')
                  AND me.credited_player_id=?
                  AND me.event_type IN ('normal_goal','penalty_goal')
                  AND COALESCE(me.synthetic_de,0)=0
            """,(pid,))
        def minute_value(g):
            try:m=int(g.get("minute"))
            except Exception:return None
            try:s=int(g.get("stoppage") or 0)
            except Exception:s=0
            return m*100+s
        timed=[g for g in goals if minute_value(g) is not None]
        fastest=min(timed,key=minute_value) if timed else None
        latest=max(timed,key=minute_value) if timed else None
        def goal_desc(g):
            if not g:return None
            # Keep API data punctuation-free; individual UIs add their own minute mark.
            # Some scan/manual clients historically stored labels such as ``10'``.
            label=str(g.get("minute_label") or "").strip().replace("′","").replace("'","")
            if not label:
                try:
                    m=int(g.get("minute"));stp=int(g.get("stoppage") or 0);label=f"{m}+{stp}" if stp else str(m)
                except Exception:label="?"
            return {
                "minute_label":label,
                "footballer_name":str(g.get("footballer_name") or "?"),
                "team_name":str(g.get("credited_team_name") or ""),
                "event_type":str(g.get("event_type") or "normal_goal"),
            }
        card_rows_for_stats=self._events_with_derived_second_yellow_reds(card_rows)
        derived_red_cards=sum(1 for e in card_rows_for_stats if str(e.get("event_type") or "")=="red_card")
        out={**empty}
        out.update({
            "coverage_matches":int((coverage or {}).get("c") or 0),
            "yellow_cards":int(actor.get("yellow_cards") or 0),
            "red_cards":derived_red_cards,
            "penalties_awarded":int(actor.get("penalties_awarded") or 0),
            "penalties_scored":int(actor.get("penalties_scored") or 0),
            "penalties_missed":int(actor.get("penalties_missed") or 0),
            "own_goals":int(actor.get("own_goals") or 0),
            "detailed_goals":len(goals),
            # EA FC can display every stoppage-time goal simply as 90'. Treat this
            # as a coarse "marked 90" counter, never as exact 90+X chronology.
            "goals_90_plus":sum(1 for g in goals if int(g.get("minute") or 0)==90),
            "extra_time_goals":sum(1 for g in goals if int(g.get("minute") or 0)>90),
            "fastest_goal":goal_desc(fastest),
            # Exact latest-goal ranking is intentionally disabled: FC27 source data
            # does not reliably expose the +X part of stoppage time.
            "latest_goal":None,
        })
        out["cards_total"]=out["yellow_cards"]+out["red_cards"]
        return out

    def team_scorer_options(self, team_name: str) -> list[dict]:
        nt=self._norm_team_name(team_name)
        with self.connect() as conn:
            rows=self._fetchall(conn,"""SELECT ts.scorer_name,ts.seed_rank,
                    COALESCE(SUM(CASE WHEN t.is_test=0 THEN ms.goals ELSE 0 END),0) AS goals,
                    COUNT(DISTINCT CASE WHEN t.is_test=0 AND ms.goals>0 THEN ms.tournament_id||':'||ms.match_no END) AS scoring_matches
                FROM team_scorers ts
                LEFT JOIN match_scorers ms ON ms.normalized_team=ts.normalized_team AND ms.normalized_scorer=ts.normalized_scorer
                LEFT JOIN tournaments t ON t.id=ms.tournament_id
                WHERE ts.normalized_team=?
                GROUP BY ts.scorer_name,ts.seed_rank
                ORDER BY goals DESC,scoring_matches DESC,ts.seed_rank ASC,ts.scorer_name ASC""",(nt,))
            return [{"name":r["scorer_name"],"goals":int(r.get("goals") or 0),"scoring_matches":int(r.get("scoring_matches") or 0)} for r in rows]

    def scorer_roster_teams(self) -> list[str]:
        """Drużyny dostępne w panelu zarządzania listami strzelców."""
        with self.connect() as conn:
            rows=self._fetchall(conn,"SELECT team_name,COUNT(*) AS c FROM team_scorers GROUP BY team_name ORDER BY c DESC,team_name")
        out=[]; seen=set()
        for team in list(SCORER_SEEDS.keys())+[r["team_name"] for r in rows]:
            clean=" ".join(str(team or "").strip().split()); norm=self._norm_team_name(clean)
            if clean and norm not in seen:
                seen.add(norm); out.append(clean)
        return out

    def add_team_scorers(self, team_name: str, names: list[str]) -> int:
        """Dodaje zawodników do stałej listy podpowiedzi danej drużyny."""
        team=" ".join(str(team_name or "").strip().split())
        if not team: raise ValueError("Wybierz drużynę.")
        nt=self._norm_team_name(team); added=0
        with self.connect() as conn:
            for raw in names:
                clean=" ".join(str(raw or "").strip().split())
                if not clean: continue
                ns=self._norm_scorer_name(clean)
                if not ns: continue
                exists=self._fetchone(conn,"SELECT id FROM team_scorers WHERE normalized_team=? AND normalized_scorer=?",(nt,ns))
                if exists: continue
                conn.execute(self._sql("INSERT INTO team_scorers (id,team_name,normalized_team,scorer_name,normalized_scorer,seed_rank,created_at) VALUES (?,?,?,?,?,999,?)"),
                             (str(uuid.uuid4()),team,nt,clean,ns,now_iso()))
                added+=1
        return added

    def _save_scorers_conn(self, conn, tid: str, match_no: int, hs: int, ass: int, scorers: dict | None) -> None:
        conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=? AND match_no=?"),(tid,match_no))
        if not scorers: return
        cleaned={"home":[],"away":[]}
        for side in ("home","away"):
            team=" ".join(str(scorers.get(side,{}).get("team") or "").strip().split())
            for item in scorers.get(side,{}).get("items",[]):
                name=" ".join(str(item.get("name") or "").strip().split()); goals=int(item.get("goals") or 0)
                if not name or goals<=0: continue
                cleaned[side].append((team,name,goals))
        for side,items in cleaned.items():
            for team,name,goals in items:
                nt=self._norm_team_name(team); ns=self._norm_scorer_name(name)
                exists=self._fetchone(conn,"SELECT id FROM team_scorers WHERE normalized_team=? AND normalized_scorer=?",(nt,ns))
                if not exists:
                    conn.execute(self._sql("INSERT INTO team_scorers (id,team_name,normalized_team,scorer_name,normalized_scorer,seed_rank,created_at) VALUES (?,?,?,?,?,999,?)"),
                                 (str(uuid.uuid4()),team,nt,name,ns,now_iso()))
                conn.execute(self._sql("INSERT INTO match_scorers (id,tournament_id,match_no,side,team_name,normalized_team,scorer_name,normalized_scorer,goals) VALUES (?,?,?,?,?,?,?,?,?)"),
                             (str(uuid.uuid4()),tid,match_no,side,team,nt,name,ns,goals))

    def scorer_stats(self) -> list[dict]:
        """Official scorer ranking with team-roster alias merging.

        Played matches from the current active official tournament count immediately;
        no polling or background recalculation is required.
        

        Historical manual entries such as ``B. Saka`` / ``Bukayo Saka`` or
        ``H. Kane`` / ``Harry Kane`` are resolved against the roster of the team and
        EA FC version before aggregation, so old manual data does not split one player
        into multiple rows. Ambiguous abbreviations stay separate instead of guessing.
        """
        with self.connect() as conn:
            rows=self._fetchall(conn,"""SELECT ms.scorer_name,ms.team_name,ms.goals,ms.tournament_id,ms.match_no,t.game_version
                FROM match_scorers ms JOIN tournaments t ON t.id=ms.tournament_id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0""")
        agg={}
        for r in rows:
            raw=" ".join(str(r.get("scorer_name") or "").strip().split())
            team=" ".join(str(r.get("team_name") or "").strip().split())
            version=normalize_game_version(r.get("game_version"))
            seed_canonical=self._seed_canonical_scorer_name(team,raw) if raw and team else None
            if seed_canonical:
                canonical=seed_canonical
            else:
                resolved=self.resolve_footballer_name(version,team,raw) if raw and team else {"name":raw,"status":"unresolved"}
                canonical=str(resolved.get("name") or raw) if resolved.get("status") in {"remembered","exact","auto"} else raw
            key=self._norm_scorer_name(canonical)
            if not key: continue
            item=agg.setdefault(key,{"name":canonical,"goals":0,"matches":set(),"teams":defaultdict(int)})
            goals=int(r.get("goals") or 0)
            item["goals"]+=goals
            item["matches"].add(f"{r.get('tournament_id')}:{r.get('match_no')}")
            if team:item["teams"][team]+=goals
            # Prefer the roster's canonical full name over an abbreviation already seen.
            if canonical and ('.' not in canonical or '.' in str(item.get("name") or "")):
                item["name"]=canonical
        out=[]
        for item in agg.values():
            teams_sorted=sorted(item["teams"].items(),key=lambda kv:(-kv[1],kv[0]))
            out.append({"name":item["name"],"goals":int(item["goals"]),"matches_scored":len(item["matches"]),
                        "teams":", ".join(x[0] for x in teams_sorted)})
        out.sort(key=lambda x:(-int(x["goals"]),-int(x["matches_scored"]),self._plain_name(x["name"])))
        return out

    def _official_matches_conn(self, conn, exclude_tid: str | None = None) -> list[dict]:
        sql="""SELECT m.*,t.completed_at,t.created_at,t.game_version,fm.format_key,hp.name home_name,ap.name away_name,CASE WHEN m.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN m.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team
            FROM matches m JOIN tournaments t ON t.id=m.tournament_id
            LEFT JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
            LEFT JOIN players hp ON hp.id=m.home_player_id LEFT JOIN players ap ON ap.id=m.away_player_id
            LEFT JOIN tournament_players htp ON htp.tournament_id=m.tournament_id AND htp.player_id=m.home_player_id
            LEFT JOIN tournament_players atp ON atp.tournament_id=m.tournament_id AND atp.player_id=m.away_player_id
            WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0 AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'"""
        params=()
        if exclude_tid:
            sql += " AND m.tournament_id<>?"; params=(exclude_tid,)
        sql += " ORDER BY COALESCE(m.played_at,t.completed_at,t.created_at),m.tournament_id,m.match_no"
        return self._fetchall(conn,sql,params)

    @staticmethod
    def _stats_score_pair(m: dict, format_key: str | None = None) -> tuple[int,int]:
        """Goals actually scored on the pitch for statistics.

        Double Elimination Grand Finals store the Winners Bracket advantage as a
        technical +1 for the home player.  It decides the PLAYER match result and
        the bracket, but it is not a football goal.  Goal-based statistics and all
        TEAM W/D/L therefore use the on-pitch score with that +1 removed.
        """
        hs=int(m.get("home_score") or 0); ass=int(m.get("away_score") or 0)
        fmt=str(format_key if format_key is not None else (m.get("format_key") or ""))
        if fmt.startswith("double") and str(m.get("stage") or "")=="FINAL":
            hs=max(0,hs-1)
        return hs,ass

    @staticmethod
    def _is_forfeit(m: dict) -> bool:
        return str((m or {}).get("match_status") or "pending") == "forfeit"

    @staticmethod
    def _team_result_from_score(hs: int, ass: int, home: bool) -> str:
        if hs==ass:return "D"
        home_wins=hs>ass
        return "W" if (home_wins==bool(home)) else "L"

    @staticmethod
    def _result_for_player(m: dict, pid: str) -> str:
        if m.get("winner_player_id"): return "W" if m["winner_player_id"]==pid else "L"
        hs,ass=int(m["home_score"]),int(m["away_score"])
        if hs==ass:return "D"
        winner=m["home_player_id"] if hs>ass else m["away_player_id"]
        return "W" if winner==pid else "L"

    def match_context(self, home_pid: str, away_pid: str) -> dict:
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
        pair=[m for m in matches if {m.get("home_player_id"),m.get("away_player_id")}=={home_pid,away_pid}]
        hw=sum(self._result_for_player(m,home_pid)=="W" for m in pair); aw=sum(self._result_for_player(m,away_pid)=="W" for m in pair)
        draws=sum(self._result_for_player(m,home_pid)=="D" for m in pair)
        def form(pid):
            own=[m for m in matches if pid in (m.get("home_player_id"),m.get("away_player_id"))]
            return [self._result_for_player(m,pid) for m in own[-5:]]
        last=pair[-1] if pair else None
        total=len(pair)
        from night_live import facts
        return {"facts":facts(home_pid,away_pid,matches,self._result_for_player,self._stats_score_pair),
                "meetings":total,"home_wins":hw,"away_wins":aw,"draws":draws,"home_form":form(home_pid),"away_form":form(away_pid),
                "rivalry": total>=5 and abs(hw-aw)<=2,"derby":total>=10,"last":last}

    def recent_forms(self) -> list[dict]:
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            names={r["id"]:r["name"] for r in self._fetchall(conn,"SELECT id,name FROM players")}
        seq=defaultdict(list)
        for m in matches:
            for pid in (m.get("home_player_id"),m.get("away_player_id")):
                if pid: seq[pid].append(self._result_for_player(m,pid))
        out=[]
        for pid,vals in seq.items():
            last=vals[-5:]; w=last.count("W");d=last.count("D");l=last.count("L")
            out.append({"player_id":pid,"name":names.get(pid,"?"),"form":last,"w":w,"d":d,"l":l,"points":w*3+d})
        out.sort(key=lambda x:(x["points"],x["w"],-x["l"]),reverse=True)
        return out

    def h2h(self, pid1: str, pid2: str) -> dict:
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            names={r["id"]:r["name"] for r in self._fetchall(conn,"SELECT id,name FROM players WHERE id IN (?,?)",(pid1,pid2))}
        pair=[m for m in matches if {m.get("home_player_id"),m.get("away_player_id")}=={pid1,pid2}]
        w1=sum(self._result_for_player(m,pid1)=="W" for m in pair); w2=sum(self._result_for_player(m,pid2)=="W" for m in pair); d=len(pair)-w1-w2
        gf1=gf2=0
        recent=[]
        for m in pair:
            hs,ass=self._stats_score_pair(m)
            if m["home_player_id"]==pid1: gf1+=hs;gf2+=ass
            else: gf1+=ass;gf2+=hs
            recent.append({"home":m.get("home_name"),"away":m.get("away_name"),"score":f"{m['home_score']}:{m['away_score']}","played_at":m.get("played_at")})
        return {"name1":names.get(pid1,"?"),"name2":names.get(pid2,"?"),"meetings":len(pair),"wins1":w1,"wins2":w2,"draws":d,"gf1":gf1,"gf2":gf2,"recent":recent[-5:][::-1]}

    def _records_from_conn(self, conn, exclude_tid: str | None = None) -> dict:
        matches=self._official_matches_conn(conn,exclude_tid)
        if not matches:return {}
        tids=sorted({m["tournament_id"] for m in matches})
        qmarks=','.join('?' for _ in tids)
        trs=self._fetchall(conn,f"""SELECT t.id,t.status,t.champion_player_id,t.completed_at,t.created_at,fm.format_key
            FROM tournaments t LEFT JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
            WHERE t.id IN ({qmarks}) ORDER BY COALESCE(t.completed_at,t.created_at)""",tuple(tids))
        tournament_ids={str(r["id"]) for r in trs if str(r.get("format_key") or "")!='duel1v1'}
        completed_tournament_ids={str(r["id"]) for r in trs if str(r.get("format_key") or "")!='duel1v1' and str(r.get("status") or "")=="completed"}
        tps=self._fetchall(conn,f"SELECT tournament_id,player_id FROM tournament_players WHERE tournament_id IN ({qmarks})",tuple(tids))
        players={r["id"]:r["name"] for r in self._fetchall(conn,"SELECT id,name FROM players")}
        finals=[m for m in matches if m["stage"]=="FINAL" and str(m["tournament_id"]) in completed_tournament_ids]
        ps=defaultdict(lambda:{"tournaments":0,"titles":0,"finals":0,"w":0,"d":0,"l":0,"gf":0,"ga":0})
        for tp in tps:
            if str(tp["tournament_id"]) in tournament_ids: ps[tp["player_id"]]["tournaments"]+=1
        for t in trs:
            if str(t["id"]) in completed_tournament_ids and t.get("champion_player_id"): ps[t["champion_player_id"]]["titles"]+=1
        for m in finals:
            for pid in (m.get("home_player_id"),m.get("away_player_id")):
                if pid: ps[pid]["finals"]+=1
        per_t=defaultdict(lambda:defaultdict(int)); pair=defaultdict(lambda:{"a":None,"b":None,"aw":0,"bw":0,"d":0,"n":0})
        sequence=defaultdict(list)
        for m in matches:
            h,a=m.get("home_player_id"),m.get("away_player_id");
            if not h or not a:continue
            hs,ass=self._stats_score_pair(m); ps[h]["gf"]+=hs;ps[h]["ga"]+=ass;ps[a]["gf"]+=ass;ps[a]["ga"]+=hs
            per_t[m["tournament_id"]][h]+=hs;per_t[m["tournament_id"]][a]+=ass
            rh=self._result_for_player(m,h); ra=self._result_for_player(m,a); sequence[h].append(rh);sequence[a].append(ra)
            if rh=="W":ps[h]["w"]+=1;ps[a]["l"]+=1
            elif ra=="W":ps[a]["w"]+=1;ps[h]["l"]+=1
            else:ps[h]["d"]+=1;ps[a]["d"]+=1
            k=tuple(sorted((h,a))); rec=pair[k]; rec["a"],rec["b"]=k;rec["n"]+=1
            rr=self._result_for_player(m,k[0]);
            if rr=="W":rec["aw"]+=1
            elif rr=="L":rec["bw"]+=1
            else:rec["d"]+=1
        def best_player(key, eligible=lambda pid,v:True, reverse=True):
            vals=[(pid,v) for pid,v in ps.items() if eligible(pid,v)]
            if not vals:return None
            pid,v=(max(vals,key=lambda x:key(x[0],x[1])) if reverse else min(vals,key=lambda x:key(x[0],x[1])))
            return {"player_id":pid,"name":players.get(pid,"?"),**v}
        def longest(seq, allowed):
            best=cur=0
            for r in seq:
                if r in allowed:cur+=1;best=max(best,cur)
                else:cur=0
            return best
        win_streak=max(((longest(seq,{"W"}),pid) for pid,seq in sequence.items()),default=(0,None))
        unbeaten=max(((longest(seq,{"W","D"}),pid) for pid,seq in sequence.items()),default=(0,None))
        winless=max(((longest(seq,{"D","L"}),pid) for pid,seq in sequence.items()),default=(0,None))
        biggest=max(matches,key=lambda m:abs(self._stats_score_pair(m)[0]-self._stats_score_pair(m)[1]))
        goals_match=max(matches,key=lambda m:sum(self._stats_score_pair(m)))
        one_t=max(((g,pid,tid) for tid,d in per_t.items() for pid,g in d.items()),default=(0,None,None))
        # consecutive championship streak across chronological official tournaments
        title_best=(0,None); cur_pid=None;cur=0
        for t in [x for x in trs if str(x["id"]) in tournament_ids]:
            pid=t.get("champion_player_id")
            if pid and pid==cur_pid:cur+=1
            elif pid:cur_pid=pid;cur=1
            else:cur_pid=None;cur=0
            if cur>title_best[0]:title_best=(cur,pid)
        pair_vals=list(pair.values())
        frequent=max(pair_vals,key=lambda r:r["n"],default=None)
        balanced=min((r for r in pair_vals if r["n"]>=5),key=lambda r:(abs(r["aw"]-r["bw"]),-r["n"]),default=None)
        dominance=max((r for r in pair_vals if r["n"]>=3),key=lambda r:(abs(r["aw"]-r["bw"]),r["n"]),default=None)
        def pair_desc(r):
            if not r:return None
            return {**r,"name_a":players.get(r["a"],"?"),"name_b":players.get(r["b"],"?")}
        most_titles=best_player(lambda pid,v:(v["titles"],v["finals"],v["w"]))
        most_finals=best_player(lambda pid,v:(v["finals"],v["titles"],v["w"]))
        most_wins=best_player(lambda pid,v:(v["w"],v["titles"]))
        most_goals=best_player(lambda pid,v:(v["gf"],v["w"]))
        best_pct=best_player(lambda pid,v:(v["w"]/(v["w"]+v["d"]+v["l"]),v["w"]),lambda pid,v:(v["w"]+v["d"]+v["l"])>=10)
        best_avg=best_player(lambda pid,v:(v["gf"]/(v["w"]+v["d"]+v["l"]),v["gf"]),lambda pid,v:(v["w"]+v["d"]+v["l"])>=5)
        best_def=best_player(lambda pid,v:-(v["ga"]/(v["w"]+v["d"]+v["l"])),lambda pid,v:(v["w"]+v["d"]+v["l"])>=5)
        lost_final=best_player(lambda pid,v:(v["finals"]-v["titles"],v["finals"]))

        # New-era records based on the exact EA FC event timeline. Older matches
        # stay valid in all legacy records above, but cannot take part in records
        # which require minutes or the exact order of goals.
        detailed_records={
            "fastest_goal":None,"latest_goal":None,"fastest_hat_trick":None,
            # ``biggest_turnaround`` is the public record.  The two legacy keys
            # remain populated below for older clients, but the UI shows this as
            # one event: one player came back from -N while the opponent blew +N.
            "biggest_turnaround":None,"biggest_comeback":None,"biggest_blown_lead":None,
            # Summary-era records. Older matches without a usable Summary stay
            # neutral and are never treated as zero.
            "max_xg":None,"max_possession":None,
        }
        match_lookup={(str(m.get("tournament_id")),int(m.get("match_no") or 0)):m for m in matches}
        if tids:
            event_rows=self._fetchall(conn,f"""SELECT me.tournament_id,me.match_no,me.event_order,me.event_type,
                    me.minute,me.stoppage,me.minute_label,me.footballer_name,me.synthetic_de,
                    me.actor_player_id,me.credited_player_id
                FROM match_events me
                WHERE me.tournament_id IN ({qmarks})
                ORDER BY me.tournament_id,me.match_no,me.event_order,me.id""",tuple(tids))
        else:
            event_rows=[]
        by_match=defaultdict(list)
        for e in event_rows:
            by_match[(str(e.get("tournament_id")),int(e.get("match_no") or 0))].append(e)

        def event_minute_value(e):
            try: minute=int(e.get("minute"))
            except Exception: return None
            try: stoppage=int(e.get("stoppage") or 0)
            except Exception: stoppage=0
            # 90+4 is treated as minute 94 and 120+1 as 121 for ordering and
            # hat-trick duration. event_order remains the source of chronology.
            return minute+max(stoppage,0)

        def event_label(e):
            label=str(e.get("minute_label") or "").strip().replace("′","").replace("'","")
            if label:return label
            try: minute=int(e.get("minute"))
            except Exception:return "?"
            try: stoppage=int(e.get("stoppage") or 0)
            except Exception:stoppage=0
            return f"{minute}+{stoppage}" if stoppage else str(minute)

        def match_desc(m):
            return f"{m.get('home_name') or '?'} {int(m.get('home_score') or 0)}:{int(m.get('away_score') or 0)} {m.get('away_name') or '?'}"

        # Summary records: maximum single-player possession and xG in one match.
        # They are reconstructed from all usable stored summaries, so adding the
        # record later can still recognise an older match if its Summary exists.
        if tids:
            summary_rows=self._fetchall(conn,f"""SELECT ms.tournament_id,ms.match_no,ms.stats_json
                FROM match_summary_stats ms
                WHERE ms.tournament_id IN ({qmarks})
                ORDER BY ms.tournament_id,ms.match_no""",tuple(tids))
        else:
            summary_rows=[]
        best_xg=None;best_possession=None
        for row in summary_rows:
            mk=(str(row.get("tournament_id") or ""),int(row.get("match_no") or 0))
            m=match_lookup.get(mk)
            if not m:continue
            try: stats=json.loads(row.get("stats_json") or "{}")
            except Exception: stats={}
            if not isinstance(stats,dict) or not bool(stats.get("usable_for_awards")):continue
            for side,pid_key in (("home","home_player_id"),("away","away_player_id")):
                side_stats=stats.get(side) or {}
                if not isinstance(side_stats,dict):continue
                pid=str(m.get(pid_key) or "")
                if not pid:continue
                try:xg=float(side_stats.get("expected_goals")) if side_stats.get("expected_goals") is not None else None
                except Exception:xg=None
                try:pos=float(side_stats.get("possession")) if side_stats.get("possession") is not None else None
                except Exception:pos=None
                base={"player_id":pid,"player_name":players.get(pid,"?"),"match":match_desc(m)}
                if xg is not None and (best_xg is None or xg>float(best_xg.get("value") or 0.0)):
                    best_xg={**base,"value":round(xg,2)}
                if pos is not None and (best_possession is None or pos>float(best_possession.get("value") or 0.0)):
                    best_possession={**base,"value":round(pos,1)}
        detailed_records["max_xg"]=best_xg
        detailed_records["max_possession"]=best_possession

        # Fastest/latest goal and fastest hat-trick: only real goals credited to a
        # footballer. Own goals and the technical DE advantage are not individual
        # scoring records.
        individual_goal_types={"normal_goal","penalty_goal"}
        goal_candidates=[]
        hat_groups=defaultdict(list)
        for mk,evs in by_match.items():
            m=match_lookup.get(mk)
            if not m:continue
            for e in evs:
                if str(e.get("event_type") or "") not in individual_goal_types:continue
                if int(e.get("synthetic_de") or 0):continue
                if not str(e.get("credited_player_id") or ""):continue
                mv=event_minute_value(e)
                if mv is None:continue
                item={
                    "minute_value":mv,"minute_label":event_label(e),
                    "footballer":str(e.get("footballer_name") or "?").strip() or "?",
                    "player_id":str(e.get("credited_player_id") or ""),
                    "player_name":players.get(e.get("credited_player_id"),"?"),
                    "match":match_desc(m),"event_order":int(e.get("event_order") or 10**9),
                    "tournament_id":mk[0],"match_no":mk[1],
                }
                goal_candidates.append(item)
                norm=" ".join(item["footballer"].lower().split())
                hat_groups[(mk[0],mk[1],item["player_id"],norm)].append(item)
        if goal_candidates:
            fastest=min(goal_candidates,key=lambda x:(x["minute_value"],x["event_order"]))
            detailed_records["fastest_goal"]={k:v for k,v in fastest.items() if k not in ("event_order","tournament_id","match_no")}
            # No "latest goal" record: FC27 may collapse 90+1 and 90+6 to the
            # same visible 90' marker, so such a record would pretend to know more
            # than the source screen actually provides.
        best_hat=None
        for _key,goals in hat_groups.items():
            goals=sorted(goals,key=lambda x:(x["event_order"],x["minute_value"]))
            if len(goals)<3:continue
            for i in range(len(goals)-2):
                first,third=goals[i],goals[i+2]
                duration=max(0,int(third["minute_value"])-int(first["minute_value"]))
                candidate={
                    "duration":duration,"footballer":first["footballer"],"player_name":first["player_name"],
                    "from_label":first["minute_label"],"to_label":third["minute_label"],"match":first["match"],
                }
                if best_hat is None or (duration,int(third["minute_value"])) < (int(best_hat["duration"]),int(best_hat.get("to_value") or 10**9)):
                    candidate["to_value"]=int(third["minute_value"]);best_hat=candidate
        if best_hat:
            best_hat.pop("to_value",None);detailed_records["fastest_hat_trick"]=best_hat

        # Comeback / blown-lead records use only goals actually scored on the pitch.
        # The technical +1 in a DE Grand Final is excluded completely here: it may
        # decide the PLAYER W/L, but it cannot create a comeback, margin or goal record.
        score_goal_types={"normal_goal","penalty_goal","own_goal"}
        best_comeback=None;best_blown=None
        for mk,evs in by_match.items():
            m=match_lookup.get(mk)
            if not m:continue
            h=str(m.get("home_player_id") or "");a=str(m.get("away_player_id") or "")
            if not h or not a:continue
            hs,ass=self._stats_score_pair(m)
            winner=h if hs>ass else (a if ass>hs else "")
            if winner not in (h,a):continue
            loser=a if winner==h else h
            goals=[e for e in evs if str(e.get("event_type") or "") in score_goal_types
                   and not int(e.get("synthetic_de") or 0)
                   and str(e.get("credited_player_id") or "") in (h,a)]
            if len(goals)!=(hs+ass):continue
            goals=sorted(goals,key=lambda e:(int(e.get("event_order") or 10**9),int(e.get("minute") or 0),int(e.get("stoppage") or 0)))
            score={h:0,a:0};max_winner_deficit=0;max_loser_lead=0
            for e in goals:
                pid=str(e.get("credited_player_id") or "")
                score[pid]+=1
                deficit=score[loser]-score[winner]
                if deficit>max_winner_deficit:max_winner_deficit=deficit
                lead=score[loser]-score[winner]
                if lead>max_loser_lead:max_loser_lead=lead
            if max_winner_deficit>0:
                rec={
                    "deficit":max_winner_deficit,"player_id":winner,"player_name":players.get(winner,"?"),
                    "opponent_name":players.get(loser,"?"),"match":match_desc(m),
                }
                if best_comeback is None or max_winner_deficit>int(best_comeback.get("deficit") or 0):best_comeback=rec
            if max_loser_lead>0:
                rec={
                    "lead":max_loser_lead,"player_id":loser,"player_name":players.get(loser,"?"),
                    "opponent_name":players.get(winner,"?"),"match":match_desc(m),
                }
                if best_blown is None or max_loser_lead>int(best_blown.get("lead") or 0):best_blown=rec
        detailed_records["biggest_comeback"]=best_comeback
        detailed_records["biggest_blown_lead"]=best_blown
        if best_comeback:
            detailed_records["biggest_turnaround"]={
                "deficit":int(best_comeback.get("deficit") or 0),
                "winner_player_id":best_comeback.get("player_id"),
                "winner_name":best_comeback.get("player_name"),
                "loser_name":best_comeback.get("opponent_name"),
                "match":best_comeback.get("match"),
            }
        elif best_blown:
            detailed_records["biggest_turnaround"]={
                "deficit":int(best_blown.get("lead") or 0),
                "winner_name":best_blown.get("opponent_name"),
                "loser_player_id":best_blown.get("player_id"),
                "loser_name":best_blown.get("player_name"),
                "match":best_blown.get("match"),
            }

        return {
            "most_titles":most_titles,"most_finals":most_finals,"most_wins":most_wins,"most_goals":most_goals,
            "best_win_pct":best_pct,"best_goal_avg":best_avg,"best_defense":best_def,"most_lost_finals":lost_final,
            "win_streak":{"name":players.get(win_streak[1],"?"),"value":win_streak[0]},
            "unbeaten_streak":{"name":players.get(unbeaten[1],"?"),"value":unbeaten[0]},
            "winless_streak":{"name":players.get(winless[1],"?"),"value":winless[0]},
            "biggest_win":{"home":biggest.get("home_name"),"away":biggest.get("away_name"),"score":f"{self._stats_score_pair(biggest)[0]}:{self._stats_score_pair(biggest)[1]}","margin":abs(self._stats_score_pair(biggest)[0]-self._stats_score_pair(biggest)[1])},
            "highest_scoring":{"home":goals_match.get("home_name"),"away":goals_match.get("away_name"),"score":f"{self._stats_score_pair(goals_match)[0]}:{self._stats_score_pair(goals_match)[1]}","goals":sum(self._stats_score_pair(goals_match))},
            "goals_one_tournament":{"name":players.get(one_t[1],"?"),"value":one_t[0]},
            "consecutive_titles":{"name":players.get(title_best[1],"?"),"value":title_best[0]},
            "most_frequent_h2h":pair_desc(frequent),"balanced_rivalry":pair_desc(balanced),"h2h_dominance":pair_desc(dominance),
            "detailed_records":detailed_records,
        }

    def all_time_records(self) -> dict:
        with self.connect() as conn:return self._records_from_conn(conn)

    def tournament_summary(self, tid: str) -> dict:
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT * FROM tournaments WHERE id=?",(tid,)); matches=self._matches_conn(conn,tid)
            meta=self._fetchone(conn,"SELECT * FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            players={p["player_id"]:p for p in self._fetchall(conn,"SELECT tp.*,p.name FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))}
            scorer_rows=self._fetchall(conn,"SELECT scorer_name,SUM(goals) AS goals FROM match_scorers WHERE tournament_id=? GROUP BY scorer_name ORDER BY goals DESC,scorer_name",(tid,))
            previous=self._records_from_conn(conn,exclude_tid=tid) if t and not int(t.get("is_test") or 0) else {}
            prior_matches=self._official_matches_conn(conn,exclude_tid=tid) if t and not int(t.get("is_test") or 0) else []
        fmt=(meta or {}).get("format_key")
        decided=[m for m in matches if m.get("home_score") is not None]
        played=[m for m in decided if not self._is_forfeit(m)]
        forfeits=[m for m in decided if self._is_forfeit(m)]
        ps=defaultdict(lambda:{"w":0,"d":0,"l":0,"gf":0,"ga":0})
        for m in played:
            h,a=m["home_player_id"],m["away_player_id"];hs,ass=self._stats_score_pair(m,fmt)
            ps[h]["gf"]+=hs;ps[h]["ga"]+=ass;ps[a]["gf"]+=ass;ps[a]["ga"]+=hs
            rh=self._result_for_player(m,h)
            if rh=="W":ps[h]["w"]+=1;ps[a]["l"]+=1
            elif rh=="L":ps[a]["w"]+=1;ps[h]["l"]+=1
            else:ps[h]["d"]+=1;ps[a]["d"]+=1
        champ=t.get("champion_player_id") if t else None
        finals=[m for m in decided if m["stage"] in ("FINAL","RESET_FINAL")]
        last_final=finals[-1] if finals else None
        runner=None
        if last_final and champ: runner=last_final["away_player_id"] if last_final["home_player_id"]==champ else last_final["home_player_id"]
        top=max(ps.items(),key=lambda x:(x[1]["gf"],x[1]["w"]),default=(None,{})); defense=min(ps.items(),key=lambda x:(x[1]["ga"]/(sum(x[1][k] for k in ("w","d","l")) or 1),x[1]["ga"]),default=(None,{})); form=max(ps.items(),key=lambda x:(x[1]["w"],x[1]["gf"]-x[1]["ga"]),default=(None,{}))
        biggest=max(played,key=lambda m:abs(self._stats_score_pair(m,fmt)[0]-self._stats_score_pair(m,fmt)[1]),default=None); high=max(played,key=lambda m:sum(self._stats_score_pair(m,fmt)),default=None)
        stage_weight={"FINAL":8,"RESET_FINAL":8,"SF":6,"WB_FINAL":6,"LB_FINAL":6,"QF":4,"BARRAGE":4,"WB":2,"LB":2,"LEAGUE":0,"GROUP":0}
        def match_fun_score(m):
            hs,ass=self._stats_score_pair(m,fmt); total=hs+ass; margin=abs(hs-ass)
            pens=8 if m.get("home_penalties") is not None and m.get("away_penalties") is not None else 0
            close=5 if margin<=1 else (2 if margin==2 else 0)
            return total*2+pens+close+stage_weight.get(m.get("stage"),1)
        match_of_tournament=max(played,key=match_fun_score,default=None)
        pair_hist=defaultdict(lambda:{"n":0,"wins":defaultdict(int)})
        for pm in prior_matches:
            a,b=pm.get("home_player_id"),pm.get("away_player_id")
            if not a or not b:continue
            k=tuple(sorted((a,b)));pair_hist[k]["n"]+=1
            if pm.get("winner_player_id"):pair_hist[k]["wins"][pm["winner_player_id"]]+=1
        rivalry=None
        candidates=[]
        for m in played:
            a,b=m.get("home_player_id"),m.get("away_player_id");k=tuple(sorted((a,b))) if a and b else None
            if not k:continue
            h=pair_hist.get(k);
            if not h:continue
            wa=h["wins"].get(a,0);wb=h["wins"].get(b,0)
            if h["n"]>=5 and abs(wa-wb)<=2:candidates.append((h["n"],m))
        if candidates:
            _n,rm=max(candidates,key=lambda x:x[0]);rivalry={"home":rm.get("home_name"),"away":rm.get("away_name"),"score":f"{rm['home_score']}:{rm['away_score']}"}
        new_records=[]
        if not int(t.get("is_test") or 0) and previous:
            prev_margin=(previous.get("biggest_win") or {}).get("margin",-1)
            if biggest and abs(self._stats_score_pair(biggest,fmt)[0]-self._stats_score_pair(biggest,fmt)[1])>prev_margin:
                bhs,bas=self._stats_score_pair(biggest,fmt);new_records.append(f"Największe zwycięstwo: {biggest['home_name']} {bhs}:{bas} {biggest['away_name']}")
            prev_goals=(previous.get("goals_one_tournament") or {}).get("value",-1)
            if top[0] and top[1].get("gf",0)>prev_goals:new_records.append(f"Gole jednego gracza w turnieju: {players[top[0]]['name']} — {top[1]['gf']}")

        by_no={int(m["match_no"]):m for m in decided}
        def place_payload(pid):
            if not pid: return None
            row=ps.get(pid,{})
            return {
                "name": players.get(pid,{}).get("name"),
                "team": players.get(pid,{}).get("team"),
                "w": int(row.get("w",0)), "d": int(row.get("d",0)), "l": int(row.get("l",0)),
                "gf": int(row.get("gf",0)), "ga": int(row.get("ga",0)), "gd": int(row.get("gf",0))-int(row.get("ga",0)),
            }
        def rank_same_stage(pids):
            clean=[pid for pid in pids if pid]
            clean=sorted(set(clean), key=lambda pid:(ps[pid]["w"], ps[pid]["gf"]-ps[pid]["ga"], ps[pid]["gf"], -ps[pid]["ga"]), reverse=True)
            return clean

        third_pid=fourth_pid=None
        if fmt in ("league3_final","league4_final","league5_final"):
            ids=list(players.keys());ties={pid:int(players[pid].get("tie_order") or 9999) for pid in ids}
            league_matches=[m for m in played if m.get("stage")=="LEAGUE"]
            table=group_table(ids,league_matches,ties)
            if len(table)>=3:third_pid=table[2]["player_id"]
            if len(table)>=4:fourth_pid=table[3]["player_id"]
        elif fmt=="knockout8":
            ko8_thirds=[str(self._loser_of(m) or "") for m in decided if m.get("stage")=="SF"]
            ko8_thirds=[pid for pid in ko8_thirds if pid]
            ko8_thirds=sorted(ko8_thirds,key=lambda pid:(ps[pid]["gf"]-ps[pid]["ga"],ps[pid]["gf"]),reverse=True)
            ko8_tied=bool(len(ko8_thirds)>1 and (ps[ko8_thirds[0]]["gf"]-ps[ko8_thirds[0]]["ga"],ps[ko8_thirds[0]]["gf"])==(ps[ko8_thirds[1]]["gf"]-ps[ko8_thirds[1]]["ga"],ps[ko8_thirds[1]]["gf"]))
            if ko8_thirds:third_pid=ko8_thirds[0]
            if len(ko8_thirds)>1 and not ko8_tied:fourth_pid=ko8_thirds[1]
        elif fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","swiss8","swiss10"):
            sf_losers=rank_same_stage([self._loser_of(m) for m in decided if m.get("stage")=="SF"])
            if sf_losers: third_pid=sf_losers[0]
            if len(sf_losers)>1: fourth_pid=sf_losers[1]
        elif fmt=="double4":
            third_pid=self._loser_of(by_no.get(5)); fourth_pid=self._loser_of(by_no.get(3))
        elif fmt=="double5":
            third_pid=self._loser_of(by_no.get(7)); fourth_pid=self._loser_of(by_no.get(6))
        elif fmt=="double6":
            third_pid=self._loser_of(by_no.get(9)); fourth_pid=self._loser_of(by_no.get(8))
        elif fmt=="double7":
            third_pid=self._loser_of(by_no.get(11)); fourth_pid=self._loser_of(by_no.get(10))
        elif fmt=="double8":
            third_pid=self._loser_of(by_no.get(13)); fourth_pid=self._loser_of(by_no.get(12))
        elif fmt=="double9":
            third_pid=self._loser_of(by_no.get(15)); fourth_pid=self._loser_of(by_no.get(14))
        elif fmt=="double10":
            third_pid=self._loser_of(by_no.get(17)); fourth_pid=self._loser_of(by_no.get(16))

        third_places=[]
        if fmt=="knockout8":
            third_places=[place_payload(pid) for pid in ko8_thirds[:2]] if ko8_tied else ([place_payload(ko8_thirds[0])] if ko8_thirds else [])
        elif third_pid:
            third_places=[place_payload(third_pid)]

        return {"champion":players.get(champ,{}).get("name"),"runner_up":players.get(runner,{}).get("name"),
                "champion_record": ({"w":int(ps[champ]["w"]),"d":int(ps[champ]["d"]),"l":int(ps[champ]["l"]),"gf":int(ps[champ]["gf"]),"ga":int(ps[champ]["ga"])} if champ else {"w":0,"d":0,"l":0,"gf":0,"ga":0}),
                "top_goals":{"name":players.get(top[0],{}).get("name"),"value":top[1].get("gf",0)},
                "best_defense":{"name":players.get(defense[0],{}).get("name"),"value":defense[1].get("ga",0)},
                "best_form":{"name":players.get(form[0],{}).get("name"),"wins":form[1].get("w",0)},
                "biggest":({"home":biggest.get("home_name"),"away":biggest.get("away_name"),"score":f"{self._stats_score_pair(biggest,fmt)[0]}:{self._stats_score_pair(biggest,fmt)[1]}"} if biggest else None),
                "highest":({"home":high.get("home_name"),"away":high.get("away_name"),"score":f"{self._stats_score_pair(high,fmt)[0]}:{self._stats_score_pair(high,fmt)[1]}"} if high else None),
                "real_top_scorer":({"name":scorer_rows[0]["scorer_name"],"goals":int(scorer_rows[0]["goals"])} if scorer_rows else None),
                "match_of_tournament":({"home":match_of_tournament.get("home_name"),"away":match_of_tournament.get("away_name"),
                    "score":f"{match_of_tournament['home_score']}:{match_of_tournament['away_score']}","stage":match_of_tournament.get("stage"),"group_name":match_of_tournament.get("group_name"),
                    "home_penalties":match_of_tournament.get("home_penalties"),"away_penalties":match_of_tournament.get("away_penalties")} if match_of_tournament else None),
                "third_place": place_payload(third_pid),
                "third_places": third_places,
                "third_place_tied": bool(fmt=="knockout8" and len(third_places)>1),
                "fourth_place": place_payload(fourth_pid),
                "forfeit_count":len(forfeits),"played_match_count":len(played),
                "rivalry_match":rivalry,"new_records":new_records}

    def tournament_export_meta(self, tid: str) -> dict:
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT * FROM tournaments WHERE id=?",(tid,))
            meta=self._fetchone(conn,"SELECT player_count,format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not t: return {}
            official_no=None
            if not int(t.get("is_test") or 0):
                rows=self._fetchall(conn,"""
                    SELECT t.id FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                    WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                    ORDER BY COALESCE(t.completed_at,t.created_at), t.created_at, t.id
                """)
                for i,row in enumerate(rows,1):
                    if row.get("id")==tid:
                        official_no=i
                        break
            return {
                "official_no": official_no,
                "is_test": int(t.get("is_test") or 0),
                "created_at": t.get("created_at"),
                "completed_at": t.get("completed_at"),
                "player_count": int(meta.get("player_count") or 0) if meta else 0,
                "format_key": meta.get("format_key") if meta else None,
            }

    def _ready_match_order(self, matches: list[dict], extra: dict | None = None) -> list[dict]:
        """Order only matches that are already playable; never rewrite pairings.

        Smart mode: (1) avoid back-to-back when another ready match exists,
        (2) pull in players who have waited longest, (3) keep the precomputed fair
        play order, then (4) use a stable random tie-break generated at tournament start.
        """
        extra=extra or {}
        order=[int(x) for x in (extra.get("match_play_order") or [])]
        rank={no:i for i,no in enumerate(order)}
        def pref(m):
            no=int(m.get("match_no") or 0)
            return (rank.get(no,10_000+no),no)
        ready=[m for m in matches if m.get("home_player_id") and m.get("away_player_id") and m.get("home_score") is None and str(m.get("match_status") or "pending")!="skipped"]
        if extra.get("two_leg"): return sorted(ready,key=lambda m:int(m["match_no"]))[:1]
        forced_no=int(extra.get("manual_next_match_no") or 0)
        forced=next((m for m in ready if int(m.get("match_no") or 0)==forced_no),None)
        if not extra.get("smart_scheduler") or len(ready)<=1:
            ordered=sorted(ready,key=pref)
            return ([forced]+[m for m in ordered if m is not forced]) if forced else ordered

        played=[m for m in matches if m.get("home_score") is not None]
        # played_at records actual play order even when logical match numbers were deferred.
        played.sort(key=lambda m:(str(m.get("played_at") or "9999"),int(m.get("match_no") or 0)))
        last_pos={}
        for pos,m in enumerate(played,1):
            for pid in (m.get("home_player_id"),m.get("away_player_id")):
                if pid:last_pos[str(pid)]=pos
        last_players=set()
        if played:
            last_players={str(played[-1].get("home_player_id") or ""),str(played[-1].get("away_player_id") or "")}

        # Fatigue fairness: distinguish an ordinary back-to-back from a player who
        # has already appeared in 2-3 consecutive matches. Also look at the rolling
        # last-four load, so one intervening game does not immediately erase a late-DE
        # marathon. These are ordering preferences only; if no alternative ready match
        # exists, the bracket remains playable and the required match is selected.
        recent_streak={}
        all_pids={str(pid) for m in played for pid in (m.get("home_player_id"),m.get("away_player_id")) if pid}
        for pid in all_pids:
            streak=0
            for pm in reversed(played):
                participants={str(pm.get("home_player_id") or ""),str(pm.get("away_player_id") or "")}
                if pid in participants: streak+=1
                else: break
            recent_streak[pid]=streak
        recent4=played[-4:]
        recent_load={pid:sum(pid in {str(pm.get("home_player_id") or ""),str(pm.get("away_player_id") or "")} for pm in recent4) for pid in all_pids}
        nplayed=len(played)
        carry=(extra.get("cross_tournament_priority") or {})
        newcomers=set(str(x) for x in (carry.get("new_player_ids") or []))
        previous_finalists=set(str(x) for x in (carry.get("previous_finalist_player_ids") or []))
        tie={str(k):float(v) for k,v in (extra.get("scheduler_tiebreak") or {}).items()}

        # At the start of a new tournament, neither finalist from the immediately
        # previous tournament should open if any other ready match exists.  This is a
        # hard preference among legal/ready matches only; it never changes pairings.
        opener_has_non_finalist=bool(not played and previous_finalists and any(
            not previous_finalists.intersection({str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")})
            for m in ready
        ))

        def score(m):
            no=int(m.get("match_no") or 0); pids=(str(m.get("home_player_id")),str(m.get("away_player_id")))
            finalist_opener=int(opener_has_non_finalist and bool(previous_finalists.intersection(pids)))
            b2b=int(bool(last_players.intersection(pids))) if played else 0
            marathon=max((recent_streak.get(pid,0) for pid in pids),default=0) if b2b else 0
            load4=max((recent_load.get(pid,0) for pid in pids),default=0)
            load4_total=sum(recent_load.get(pid,0) for pid in pids)
            waits=[]
            for pid in pids:
                # Never-played players have effectively waited through the whole night so far.
                waits.append((nplayed-last_pos[pid]) if pid in last_pos else (nplayed+1))
            longest=max(waits); total=sum(waits)
            newcomer_pending=sum(1 for pid in pids if pid in newcomers and pid not in last_pos)
            return (finalist_opener,b2b,marathon,load4,load4_total,-longest,-total,-newcomer_pending,pref(m)[0],tie.get(str(no),0.5),no)
        ordered=sorted(ready,key=score)
        return ([forced]+[m for m in ordered if m is not forced]) if forced else ordered

    def current_match_from(self, matches: list[dict], extra: dict | None = None) -> dict | None:
        ordered=self._ready_match_order(matches,extra)
        return ordered[0] if ordered else None

    def next_ready_match_from(self, matches: list[dict], current_no: int, extra: dict | None = None) -> dict | None:
        ordered=self._ready_match_order(matches,extra)
        for m in ordered:
            if int(m.get("match_no") or 0)!=int(current_no):
                return m
        return None

    def _projected_ready_sequence_from(self, matches: list[dict], extra: dict | None = None) -> list[dict]:
        """Project the complete order of matches that are already playable now.

        The scheduler is stateful: after each match the just-used players become the
        most recent players, so the preferred order of the *remaining* ready matches
        can change again.  A single sort is therefore not enough for a public schedule.
        We simulate one completed match at a time without resolving any new bracket
        sources.  Logical match ids and real tournament data stay untouched.
        """
        sim=[dict(m) for m in matches]
        projected=[]
        seen=set()
        for step in range(len(sim)):
            ordered=self._ready_match_order(sim,extra)
            nxt=next((m for m in ordered if int(m.get("match_no") or 0) not in seen),None)
            if nxt is None: break
            no=int(nxt.get("match_no") or 0)
            projected.append(dict(nxt))
            seen.add(no)
            target=next((m for m in sim if int(m.get("match_no") or 0)==no),None)
            if target is None: break
            target["home_score"]=0
            target["away_score"]=0
            target["match_status"]="played"
            # Increasing synthetic timestamps preserve the simulated play order and
            # always sort after real completed matches.
            target["played_at"]=f"9999-12-31T23:59:59.{step:06d}+00:00"
        return projected

    def _result_can_unlock_ready_match_from(self, matches: list[dict], current_no: int) -> bool:
        """True when the current KO result can immediately create a new playable pair.

        In that situation advertising an already-ready match as NEXT can be false: the
        newly unlocked match may outrank it once the scheduler recalculates.  Until the
        score exists, the honest public answer is that NEXT will be known after this match.
        """
        deps={f"W:{int(current_no)}",f"L:{int(current_no)}"}
        for m in matches:
            if m.get("home_score") is not None or str(m.get("match_status") or "pending")=="skipped":
                continue
            hs=str(m.get("home_source") or "")
            aws=str(m.get("away_source") or "")
            if hs in deps and not m.get("home_player_id") and m.get("away_player_id"):
                return True
            if aws in deps and not m.get("away_player_id") and m.get("home_player_id"):
                return True

        # DE9/DE10 also create whole routing blocks after a dependency set closes.
        # Those future pairs are not expressed as direct W:/L: dependencies yet, so
        # the simple check above used to advertise an already-ready match as NEXT,
        # then replace it after the current result triggered a new Losers draw.
        # Detect the exact transition point and hide NEXT until that result is saved.
        by_no={int(m.get("match_no") or 0):m for m in matches}
        def played(no:int)->bool:
            m=by_no.get(int(no)) or {}
            return m.get("home_score") is not None
        def unresolved_source(match_no:int,prefix:str)->bool:
            m=by_no.get(int(match_no)) or {}
            src=str(m.get("home_source") or "")
            label=str(m.get("home_source_display") or "")
            return src.startswith(prefix) and (not label or label=="Czeka na rozstrzygnięcie")
        def closes(depset:tuple[int,...])->bool:
            return int(current_no) in depset and all(played(no) for no in depset if int(no)!=int(current_no))

        if unresolved_source(9,"D9:") and closes((1,2,3,4,5)):
            return True
        if unresolved_source(11,"D9:") and closes((6,7,9,10)):
            return True
        if unresolved_source(13,"D9:") and closes((11,12)):
            return True
        if unresolved_source(14,"D9:") and closes((8,13)):
            return True

        if unresolved_source(10,"D10:") and int(current_no) in (1,2,3,4,5,6):
            # First LB routing draw appears as soon as the second result among M1-M6 exists.
            already=sum(1 for no in (1,2,3,4,5,6) if played(no))
            if already==1:
                return True
        if unresolved_source(13,"D10:") and closes((10,11,12)):
            return True
        return False

    def visible_next_match_from(self, matches: list[dict], current_no: int, extra: dict | None = None) -> dict | None:
        """One public NEXT source shared by Streamlit and the mobile API.

        For matches whose result may immediately unlock another playable KO pairing,
        do not guess.  Otherwise NEXT is simply the item after the current match in the
        same iterative scheduler projection used by the public schedule.
        """
        cur=next((m for m in matches if int(m.get("match_no") or 0)==int(current_no)),None)
        stage=str((cur or {}).get("stage") or "").upper()
        fixed_stage=(stage in {"GROUP","LEAGUE"} or stage.startswith("SWISS_R"))
        if not fixed_stage and self._result_can_unlock_ready_match_from(matches,current_no):
            return None
        seq=self._projected_ready_sequence_from(matches,extra)
        for i,m in enumerate(seq):
            if int(m.get("match_no") or 0)==int(current_no):
                return seq[i+1] if i+1<len(seq) else None
        # Legacy/special state fallback: current may not be the scheduler's first row.
        return self.next_ready_match_from(matches,current_no,extra)

    def projected_next_match_from(self, matches: list[dict], current_no: int, extra: dict | None = None) -> dict | None:
        """Backward-compatible alias for callers/tests using the old helper name."""
        seq=self._projected_ready_sequence_from(matches,extra)
        for i,m in enumerate(seq):
            if int(m.get("match_no") or 0)==int(current_no):
                return seq[i+1] if i+1<len(seq) else None
        return self.next_ready_match_from(matches,current_no,extra)

    def live_schedule_from(self, matches: list[dict], extra: dict | None = None) -> list[dict]:
        """Public schedule: actual completed order, then projected live play order.

        M1/M2/... are presentation numbers only.  Completed matches are permanently
        ordered by their real ``played_at`` timestamps.  Pending matches are projected
        iteratively with the same scheduler used for TERAZ/NEXT, so if rest/fairness
        changes the future play order the visible timetable changes with it.
        """
        order=[int(x) for x in ((extra or {}).get("match_play_order") or [])]
        rank={no:i for i,no in enumerate(order)}
        def pref(m):
            no=int(m.get("match_no") or 0)
            return (rank.get(no,10_000+no),no)
        def skipped(m):
            return str(m.get("match_status") or "pending")=="skipped"
        def done(m):
            return m.get("home_score") is not None or skipped(m)

        completed=[m for m in matches if done(m)]
        completed.sort(key=lambda m:(str(m.get("played_at") or "9999"),pref(m)))
        projected=self._projected_ready_sequence_from(matches,extra)
        projected_ids={int(m.get("match_no") or 0) for m in projected}
        pending=[m for m in matches if not done(m)]
        locked=sorted([m for m in pending if int(m.get("match_no") or 0) not in projected_ids],key=pref)
        ordered=completed+projected+locked
        return [dict(m,display_match_no=i) for i,m in enumerate(ordered,1)]

    def can_defer_match(self, tid: str, match_no: int) -> dict:
        """Return whether an active match can be moved behind the next match that is ready now.

        This never skips or completes the match. It only changes the preferred live play order
        stored in ``extra_json``. The option is available only when at least one different
        pending match already has both players resolved, so the app always has something real
        to put on screen next.
        """
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT extra_json FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not meta:
                return {"allowed":False,"reason":"Nie znaleziono turnieju."}
            extra=json.loads(meta.get("extra_json") or "{}")
            matches=self._matches_conn(conn,tid)
            ready=self._ready_match_order(matches,extra)
            current=next((m for m in ready if int(m.get("match_no") or 0)==int(match_no)),None)
            if current is None:
                return {"allowed":False,"reason":"Ten mecz nie jest teraz gotowy do rozegrania."}
            alternatives=[m for m in ready if int(m.get("match_no") or 0)!=int(match_no)]
            if not alternatives:
                return {"allowed":False,"reason":"Nie ma innego gotowego meczu, który można zagrać teraz."}
            nxt=alternatives[0]
            return {"allowed":True,"reason":"Można przesunąć ten mecz na później.",
                    "next_match_no":int(nxt.get("match_no") or 0),
                    "next_home":nxt.get("home_name") or "?","next_away":nxt.get("away_name") or "?"}

    def defer_match(self, tid: str, match_no: int) -> dict:
        """Move a ready match behind exactly the next playable match."""
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT extra_json FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not meta:
                raise ValueError("Nie znaleziono turnieju.")
            extra=json.loads(meta.get("extra_json") or "{}")
            matches=self._matches_conn(conn,tid)
            valid_nos=[int(m.get("match_no") or 0) for m in matches]
            base=[int(x) for x in (extra.get("match_play_order") or []) if int(x) in valid_nos]
            for no in sorted(valid_nos):
                if no not in base: base.append(no)
            ready=self._ready_match_order(matches,extra)
            current=next((m for m in ready if int(m.get("match_no") or 0)==int(match_no)),None)
            alternatives=[m for m in ready if int(m.get("match_no") or 0)!=int(match_no)]
            if current is None:
                raise ValueError("Ten mecz nie jest teraz gotowy do rozegrania.")
            if not alternatives:
                raise ValueError("Nie ma innego gotowego meczu, który można zagrać teraz.")
            # Minimal manual intervention: move the current match by exactly one playable
            # slot. The algorithm still controls the rest of the order. If the player is
            # still unavailable when the match comes back, it can be deferred once more.
            reordered=[no for no in base if no!=int(match_no)]
            next_no=int(alternatives[0].get("match_no") or 0)
            next_idx=reordered.index(next_no)
            reordered.insert(next_idx+1,int(match_no))
            extra["match_play_order"]=reordered
            extra["manual_next_match_no"]=next_no
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra,ensure_ascii=False),tid))
            nxt=alternatives[0]
            return {"next_match_no":int(nxt.get("match_no") or 0),
                    "next_home":nxt.get("home_name") or "?","next_away":nxt.get("away_name") or "?"}

    def can_skip_match(self, tid: str, match_no: int) -> dict:
        """Return whether the current league match can be skipped without changing the finalist pair.

        For safety this is intentionally limited to league+final formats and to the last
        still-pending league match. Scores in the app are bounded to 0..99, so checking
        all 10,000 possible scorelines is exact for the UI's result domain.
        """
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not meta or meta.get("format_key") not in ("league3_final","league4_final","league5_final"):
                return {"allowed":False,"reason":"Pomijanie jest dostępne tylko w lidze + finał."}
            m=self._fetchone(conn,"SELECT * FROM matches WHERE tournament_id=? AND match_no=?",(tid,int(match_no)))
            if not m or m.get("stage")!="LEAGUE" or m.get("home_score") is not None or str(m.get("match_status") or "pending")=="skipped":
                return {"allowed":False,"reason":"Ten mecz nie jest oczekującym meczem ligowym."}
            if not m.get("home_player_id") or not m.get("away_player_id"):
                return {"allowed":False,"reason":"Nie ustalono jeszcze obu graczy."}
            league=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? AND stage='LEAGUE' ORDER BY match_no",(tid,))
            other_pending=[x for x in league if int(x["match_no"])!=int(match_no) and x.get("home_score") is None and str(x.get("match_status") or "pending")!="skipped"]
            if other_pending:
                return {"allowed":False,"reason":"To nie jest ostatni nierozstrzygnięty mecz ligowy."}
            prows=self._fetchall(conn,"SELECT player_id,tie_order FROM tournament_players WHERE tournament_id=? AND group_name='L'",(tid,))
            ids=[str(x["player_id"]) for x in prows];ties={str(x["player_id"]):int(x.get("tie_order") or 9999) for x in prows}
            played=[x for x in league if x.get("home_score") is not None]
            finalists=None
            for hs in range(100):
                for ass in range(100):
                    fake=dict(m);fake["home_score"]=hs;fake["away_score"]=ass
                    fake["home_penalties"]=None;fake["away_penalties"]=None
                    fake["winner_player_id"]=winner_from_result(hs,ass,m["home_player_id"],m["away_player_id"])
                    table=group_table(ids,played+[fake],ties)
                    pair=frozenset(str(x["player_id"]) for x in table[:2])
                    if finalists is None: finalists=pair
                    elif pair!=finalists:
                        return {"allowed":False,"reason":"Wynik może jeszcze zmienić parę finalistów."}
            names={r["id"]:r["name"] for r in self._fetchall(conn,"SELECT id,name FROM players")}
            return {"allowed":True,"reason":"Para finalistów jest już matematycznie pewna.",
                    "finalists":[names.get(pid,"?") for pid in (finalists or [])]}

    def skip_match(self, tid: str, match_no: int) -> None:
        check=self.can_skip_match(tid,match_no)
        if not check.get("allowed"):
            raise ValueError(check.get("reason") or "Tego meczu nie można bezpiecznie pominąć.")
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,));fmt=meta["format_key"]
            claim=conn.execute(self._sql("""UPDATE matches SET match_status='skipped',played_at=?,home_score=NULL,away_score=NULL,
                home_penalties=NULL,away_penalties=NULL,winner_player_id=NULL WHERE tournament_id=? AND match_no=? AND home_score IS NULL AND COALESCE(match_status,'pending')='pending'"""),(now_iso(),tid,int(match_no)))
            if int(claim.rowcount or 0)!=1: raise MatchAlreadyDecidedError("Ten mecz został już rozstrzygnięty na innym urządzeniu.")
            conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=? AND match_no=?"),(tid,int(match_no)))
            self._resolve_all_conn(conn,tid,fmt)

    def forfeit_match(self, tid: str, match_no: int, forfeiting_player_id: str) -> dict:
        """Resolve a pending match 3:0/0:3 for tournament logic only.

        A forfeit advances the bracket / changes the current table exactly like a 3:0,
        but it is not a played match for historical W/L, H2H, ratings, Awards or goals.
        """
        with self.connect() as conn:
            m=self._fetchone(conn,"SELECT * FROM matches WHERE tournament_id=? AND match_no=?",(tid,int(match_no)))
            if not m or not m.get("home_player_id") or not m.get("away_player_id"):
                raise ValueError("Ten mecz nie ma jeszcze ustalonych obu graczy.")
            if m.get("home_score") is not None or str(m.get("match_status") or "pending")!="pending":
                raise ValueError("Ten mecz jest już rozstrzygnięty.")
            if m.get("stage") in ("DUEL_LEG1","DUEL_LEG2"):raise ValueError("Dwumecz można anulować, ale nie rozstrzygać walkowerem.")
            loser=str(forfeiting_player_id or "")
            home=str(m.get("home_player_id") or ""); away=str(m.get("away_player_id") or "")
            if loser not in (home,away):
                raise ValueError("Wybierz zawodnika biorącego udział w tym meczu.")
            winner=away if loser==home else home
            hs,ass=(0,3) if loser==home else (3,0)
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)); fmt=str((meta or {}).get("format_key") or "")
            claim=conn.execute(self._sql("UPDATE matches SET match_status='saving' WHERE tournament_id=? AND match_no=? AND home_score IS NULL AND COALESCE(match_status,'pending')='pending'"),(tid,int(match_no)))
            if int(claim.rowcount or 0)!=1:
                raise MatchAlreadyDecidedError("Ten mecz został już rozstrzygnięty na innym urządzeniu.")
            # A forfeited match was not physically played: no scorers, timeline events or served absences.
            conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=? AND match_no=?"),(tid,int(match_no)))
            conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=? AND match_no=?"),(tid,int(match_no))); conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=? AND match_no=?"),(tid,int(match_no)))
            conn.execute(self._sql("""UPDATE matches SET home_score=?,away_score=?,home_penalties=NULL,away_penalties=NULL,
                winner_player_id=?,played_at=?,match_status='forfeit' WHERE tournament_id=? AND match_no=?"""),
                (hs,ass,winner,now_iso(),tid,int(match_no)))
            if m.get("stage")=="GROUP" and m.get("group_name") and self._group_is_complete_conn(conn,tid,str(m.get("group_name"))):
                self._ensure_group_lot_order_conn(conn,tid,str(m.get("group_name")))
                self._ensure_cross_group_lot_order_conn(conn,tid)
            if fmt=="double7": self._prepare_double7_pairing_conn(conn,tid)
            if fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf"):
                self._prepare_group_playoffs_conn(conn,tid)
            self._resolve_all_conn(conn,tid,fmt)
            self._maybe_finish_conn(conn,tid,fmt)
            return {"match_no":int(match_no),"winner_player_id":winner,"forfeiting_player_id":loser,"home_score":hs,"away_score":ass}

    def save_result(self, tid: str, match_no: int, hs: int, ass: int, hp: int | None = None, ap: int | None = None, scorers: dict | None = None, events: list[dict] | None = None, summary_preview: dict | None = None) -> None:
        with self.connect() as conn:
            m=self._fetchone(conn,"SELECT * FROM matches WHERE tournament_id=? AND match_no=?",(tid,match_no))
            if not m or not m.get("home_player_id") or not m.get("away_player_id"):
                raise ValueError("Ten mecz nie ma jeszcze ustalonych graczy.")
            if hs<0 or ass<0:
                raise ValueError("Wynik nie może być ujemny.")
            if hp is not None and hp<0 or ap is not None and ap<0:
                raise ValueError("Wynik karnych nie może być ujemny.")
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)); fmt=meta["format_key"]
            if fmt in ("double4","double5","double6","double7","double8","double9","double10") and m["stage"]=="FINAL" and hs<1:
                raise ValueError("Zwycięzca Winners Bracket zaczyna finał od 1:0.")

            swiss_round = str(m.get("stage") or "").startswith("SWISS_")
            leg=m["stage"] in ("DUEL_LEG1","DUEL_LEG2")
            aggregate_tie=False
            if m["stage"]=="DUEL_LEG2":
                first=self._fetchone(conn,"SELECT * FROM matches WHERE tournament_id=? AND match_no=1",(tid,))
                if not first or first.get("home_score") is None:raise ValueError("Najpierw zapisz pierwszy mecz.")
                aggregate_tie=first['home_score']+hs==first['away_score']+ass
            knockout = m["stage"] not in ("GROUP","LEAGUE") and not swiss_round and not leg
            group_decider = self._group_match_tiebreak_context_conn(conn,tid,int(match_no)) if m["stage"]=="GROUP" else {"required":False}
            group_shootout = bool(group_decider.get("required"))
            penalties_supplied = hp is not None or ap is not None
            if penalties_supplied and (hp is None or ap is None):
                raise ValueError("Podaj wynik karnych dla obu stron albo usuń karne.")
            if penalties_supplied and swiss_round:
                raise ValueError("W rundach Swiss nie ma dogrywki ani karnych — remis daje po 1 punkcie.")
            if penalties_supplied and not knockout and not group_shootout and not aggregate_tie:
                raise ValueError("Rzuty karne są dozwolone tylko w fazie pucharowej albo w ostatnim meczu grupy rozstrzygającym awans.")
            if penalties_supplied and hs!=ass and not aggregate_tie:
                raise ValueError("Rzuty karne można zapisać tylko przy remisie w meczu.")
            if penalties_supplied and hp==ap:
                raise ValueError("Wynik rzutów karnych nie może być remisowy.")
            if knockout and hs==ass and not penalties_supplied:
                raise ValueError("W fazie pucharowej remis wymaga karnych.")
            if group_shootout and hs==ass and not penalties_supplied:
                raise ValueError("Ten remis decyduje o awansie. Dograj dogrywkę, a jeśli nadal jest remis — podaj wynik karnych.")

            if aggregate_tie and not penalties_supplied:raise ValueError("Remis w dwumeczu wymaga karnych.")
            winner=winner_from_result(hs,ass,m["home_player_id"],m["away_player_id"],None if leg else hp,None if leg else ap)
            teams=self._fetchone(conn,"""SELECT CASE WHEN mm.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN mm.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team
                FROM matches mm
                LEFT JOIN tournament_players htp ON htp.tournament_id=mm.tournament_id AND htp.player_id=mm.home_player_id
                LEFT JOIN tournament_players atp ON atp.tournament_id=mm.tournament_id AND atp.player_id=mm.away_player_id
                WHERE mm.tournament_id=? AND mm.match_no=?""",(tid,match_no)) or {}

            # The server owns team assignment. Never persist a team label supplied by a
            # client for manual scorer input, because a stale/malformed client could
            # otherwise contaminate all-time scorer/team statistics.
            if scorers is not None:
                canonical_scorers={}
                for side in ("home","away"):
                    side_data=scorers.get(side,{}) if isinstance(scorers,dict) else {}
                    canonical_scorers[side]={
                        "team":str(teams.get(f"{side}_team") or ""),
                        "items":list(side_data.get("items") or []) if isinstance(side_data,dict) else [],
                    }
                scorers=canonical_scorers

            # Reserve this still-pending row inside the same transaction before any
            # scorer/event/absence side effects. In PostgreSQL a concurrent writer waits
            # and then re-checks the WHERE clause; in SQLite the write transaction is
            # serialized. Only one device can therefore turn pending -> saving.
            cur=conn.execute(self._sql("""UPDATE matches SET match_status='saving'
                WHERE tournament_id=? AND match_no=? AND home_score IS NULL
                  AND COALESCE(match_status,'pending')='pending'"""),(tid,match_no))
            if int(cur.rowcount or 0)!=1:
                raise MatchAlreadyDecidedError("Ten mecz został już rozstrzygnięty na innym urządzeniu. Odśwież stan FIFA Night.")

            # A red-card/injury absence lasts for exactly the player's next actually
            # played match, regardless of numeric match_no or deferred schedule order.
            self._serve_active_absences_conn(conn,tid,int(match_no),[str(m["home_player_id"]),str(m["away_player_id"])])
            if events is not None:
                self._save_match_events_conn(conn,tid,match_no,events)
                self._sync_absences_from_events_conn(conn,tid,match_no,events)
                scorers=self._aggregate_scorers_from_events(events,str(m["home_player_id"]),str(m["away_player_id"]),
                                                            str(teams.get("home_team") or ""),str(teams.get("away_team") or ""))
            self._save_scorers_conn(conn,tid,match_no,hs,ass,scorers)
            # Discard any legacy draft; never reuse a previous attempt's Summary.
            conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=? AND match_no=?"),(tid,match_no))
            if isinstance(summary_preview,dict):
                ps=summary_preview.get('participants') or []
                if not isinstance(ps,list): ps=[]
                slots={str(p.get('slot')):p for p in ps if isinstance(p,dict)}
                valid_context=(str(summary_preview.get('tournament_id'))==str(tid) and str(summary_preview.get('match_no'))==str(match_no)
                    and all(str(slots.get(side,{}).get('player_id'))==str(m.get(side+'_player_id')) and str(slots.get(side,{}).get('team') or '')==str(teams.get(side+'_team') or '') for side in ('home','away')))
                if valid_context:
                    stats,issues=clean_summary(summary_preview.get('stats'))
                    confidence=summary_preview.get('confidence') or {}
                    if isinstance(confidence,dict) and confidence.get('mapping')!='low' and stats.get('usable_for_awards'):
                        old_issues=confidence.get('validation_issues') or []
                        if not isinstance(old_issues,list): old_issues=[]
                        confidence={**confidence,'validation_issues':list(dict.fromkeys([*(str(x) for x in old_issues),*issues]))}
                        version=self._fetchone(conn,'SELECT game_version FROM tournaments WHERE id=?',(tid,)) or {}
                        self._upsert_match_summary_stats_conn(conn,tid,match_no,version.get('game_version'),str(summary_preview.get('parser_version') or 'summary-v3'),stats,confidence)
            conn.execute(self._sql("UPDATE matches SET home_score=?,away_score=?,home_penalties=?,away_penalties=?,winner_player_id=?,played_at=?,match_status='played' WHERE tournament_id=? AND match_no=? AND match_status='saving'"),(hs,ass,hp,ap,winner,now_iso(),tid,match_no))
            if m.get("stage")=="GROUP" and m.get("group_name") and self._group_is_complete_conn(conn,tid,str(m.get("group_name"))):
                self._ensure_group_lot_order_conn(conn,tid,str(m.get("group_name")))
                # Cross-group wildcards are resolved only after all groups finish, but a
                # stable tournament-wide lot is cheap to persist now and prevents any
                # hidden dependence on historical tie_order.
                self._ensure_cross_group_lot_order_conn(conn,tid)
            if fmt=="double7": self._prepare_double7_pairing_conn(conn,tid)
            if fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf"): self._prepare_group_playoffs_conn(conn,tid)
            self._resolve_all_conn(conn,tid,fmt)
            self._maybe_finish_conn(conn,tid,fmt)

    def _maybe_finish_conn(self, conn, tid: str, fmt: str) -> None:
        if self._prepare_required_tiebreaks_conn(conn,tid,fmt):
            return
        rows=self._fetchall(conn,"SELECT * FROM matches WHERE tournament_id=? ORDER BY match_no",(tid,)); mm={int(m["match_no"]):m for m in rows}
        champion=None
        if fmt=="duel1v1": champion=duel_outcome(mm.get(1),mm.get(2)) if mm[1].get("stage")=="DUEL_LEG1" else mm[1].get("winner_player_id")
        elif fmt=="league3_final": champion=mm[4].get("winner_player_id")
        elif fmt=="league4_final": champion=mm[7].get("winner_player_id")
        elif fmt=="double4": champion=mm[6].get("winner_player_id")
        elif fmt=="league5_final": champion=mm[11].get("winner_player_id")
        elif fmt=="groups6": champion=mm[9].get("winner_player_id")
        elif fmt=="groups6_full": champion=mm[11].get("winner_player_id")
        elif fmt=="double6": champion=mm[10].get("winner_player_id")
        elif fmt=="groups7": champion=mm[14].get("winner_player_id")
        elif fmt=="groups7_sf": champion=mm[12].get("winner_player_id")
        elif fmt=="groups8_sf": champion=mm[15].get("winner_player_id")
        elif fmt=="knockout8": champion=mm[7].get("winner_player_id")
        elif fmt=="groups8_barrage": champion=mm[17].get("winner_player_id")
        elif fmt=="double5": champion=mm[8].get("winner_player_id")
        elif fmt=="double7": champion=mm[12].get("winner_player_id")
        elif fmt=="double8": champion=mm[14].get("winner_player_id")
        elif fmt=="swiss8": champion=mm[15].get("winner_player_id")
        elif fmt=="groups9_final4": champion=mm[12].get("winner_player_id")
        elif fmt=="groups9_barrage_final3":
            if all(self._match_played(mm.get(i)) for i in (13,14,15)):
                table=self._final3_table_conn(conn,tid); champion=table[0].get("player_id") if table else None
        elif fmt=="groups9_top8": champion=mm[16].get("winner_player_id")
        elif fmt=="double9": champion=mm[16].get("winner_player_id")
        elif fmt=="groups10_sf": champion=mm[23].get("winner_player_id")
        elif fmt=="swiss10": champion=mm[18].get("winner_player_id")
        elif fmt=="double10": champion=mm[18].get("winner_player_id")
        if champion:
            conn.execute(self._sql("UPDATE tournaments SET status='completed',phase='completed',champion_player_id=?,completed_at=? WHERE id=?"),(champion,now_iso(),tid))

    def undo_last_result(self, tid: str) -> int | None:
        # Undo the match actually played last, not the numerically highest match.
        # This is required because cross-tournament fairness may change play order.
        with self.connect() as conn:
            last=self._fetchone(conn,"""SELECT * FROM matches WHERE tournament_id=? AND (home_score IS NOT NULL OR match_status='skipped')
                ORDER BY played_at DESC,match_no DESC LIMIT 1""",(tid,))
            if not last:return None
            no=int(last["match_no"])
            conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=? AND match_no=?"),(tid,no))
            # Remove sanctions created by the undone match and restore sanctions that
            # had just been served in it. This makes Undo fully reversible.
            conn.execute(self._sql("DELETE FROM tournament_absences WHERE tournament_id=? AND source_match_no=?"),(tid,no))
            conn.execute(self._sql("UPDATE tournament_absences SET served_match_no=NULL,served_at=NULL WHERE tournament_id=? AND served_match_no=?"),(tid,no))
            conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=? AND match_no=?"),(tid,no))
            conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=? AND match_no=?"),(tid,no))
            conn.execute(self._sql("UPDATE matches SET home_score=NULL,away_score=NULL,home_penalties=NULL,away_penalties=NULL,winner_player_id=NULL,played_at=NULL,match_status='pending' WHERE tournament_id=? AND match_no=?"),(tid,no))
            # Rebuild participants only for genuinely pending games. Skipped league matches stay terminal.
            conn.execute(self._sql("UPDATE matches SET home_player_id=NULL,away_player_id=NULL WHERE tournament_id=? AND home_score IS NULL AND COALESCE(match_status,'pending')='pending'"),(tid,))
            conn.execute(self._sql("UPDATE tournaments SET status='active',phase='active',champion_player_id=NULL,completed_at=NULL WHERE id=?"),(tid,))
            meta,extra=self._meta_extra_conn(conn,tid);fmt=meta["format_key"]
            if extra.get("historical_event_fair_play"):
                extra["historical_event_fair_play"].pop(str(no),None)
                if not extra["historical_event_fair_play"]:extra.pop("historical_event_fair_play",None)
            last_stage=str(last.get("stage") or "")
            undone_group=str(last.get("group_name") or "") if last_stage in ("GROUP","LEAGUE") else ""
            reset_tiebreak_draws=False
            if undone_group:
                group_lots=extra.get("group_lot_order") or {}
                group_lots.pop(undone_group,None)
                if group_lots: extra["group_lot_order"]=group_lots
                else: extra.pop("group_lot_order",None)
                extra.pop("cross_group_lot_order",None)
                reset_tiebreak_draws=True
            if fmt in ("swiss8","swiss10") and last_stage.startswith("SWISS_"):
                extra.pop("swiss_lot_order",None)
                reset_tiebreak_draws=True
            if fmt=="groups9_barrage_final3" and last_stage=="FINAL3":
                extra.pop("final3_lot_order",None)
                reset_tiebreak_draws=True
            if reset_tiebreak_draws:
                extra["visible_draws"]=[e for e in (extra.get("visible_draws") or []) if e.get("draw_mode")!="tiebreak"]
            # DE5 opponent is now an early draw of the symbolic W1/W2 route.
            # Undoing M1/M2 must not silently reroll a draw the room has already seen.
            if fmt=="double7":
                if no<=3:
                    extra["d7_wb_draw"]=None;extra["d7_wb_draw_ack"]=False
                    extra["d7_lb_bye_match"]=None;extra["d7_lb_draw_ack"]=False;extra["d7_pairing"]=None
                elif no<=6:
                    extra["d7_pairing"]=None
                extra["visible_draws"]=[e for e in (extra.get("visible_draws") or []) if e.get("special_kind")!="double7_lb_cross"]
            if fmt=="double8":
                if no<=4:
                    extra["d8_wb_draw"]=None;extra["d8_wb_draw_ack"]=False
                if no<=8:
                    extra["d8_lb_cross"]=None
                    extra["visible_draws"]=[e for e in (extra.get("visible_draws") or []) if e.get("special_kind")!="double8_lb_cross"]
            group_end=6 if fmt in ("groups6","groups6_full") else (9 if fmt in ("groups7","groups7_sf") else (12 if fmt in ("groups8_sf","groups8_barrage") else (20 if fmt=="groups10_sf" else 0)))
            if group_end and no<=group_end:
                extra.pop("playoff_sources",None);extra.pop("playoff_display_sources",None);extra["playoff_reveal_ack"]=False
            conn.execute(self._sql("UPDATE flex_tournament_meta SET extra_json=? WHERE tournament_id=?"),(json.dumps(extra),tid))
            if fmt=="double7":self._prepare_double7_pairing_conn(conn,tid)
            if fmt in ("groups6","groups6_full","groups7","groups7_sf","groups8_sf","groups8_barrage","groups10_sf"):self._prepare_group_playoffs_conn(conn,tid)
            self._resolve_all_conn(conn,tid,fmt)
            return no

    def _final3_table_conn(self, conn, tid: str) -> list[dict]:
        rows=[m for m in self._matches_conn(conn,tid) if m.get("stage")=="FINAL3" and m.get("home_score") is not None]
        ids=[]
        for m in rows:
            for pid in (m.get("home_player_id"),m.get("away_player_id")):
                if pid and pid not in ids:ids.append(pid)
        if not ids:return []
        _meta,extra=self._meta_extra_conn(conn,tid);lot={str(k):int(v) for k,v in (extra.get("final3_lot_order") or {}).items()}
        stats={pid:{"player_id":pid,"m":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"gd":0,"pts":0} for pid in ids};h2h={}
        for m in rows:
            h,a=m["home_player_id"],m["away_player_id"];hs,aw=int(m["home_score"]),int(m["away_score"]);w=m.get("winner_player_id")
            for pid,gf,ga in ((h,hs,aw),(a,aw,hs)):stats[pid]["m"]+=1;stats[pid]["gf"]+=gf;stats[pid]["ga"]+=ga
            if w==h:stats[h]["w"]+=1;stats[a]["l"]+=1;stats[h]["pts"]+=3
            elif w==a:stats[a]["w"]+=1;stats[h]["l"]+=1;stats[a]["pts"]+=3
            else:stats[h]["d"]+=1;stats[a]["d"]+=1;stats[h]["pts"]+=1;stats[a]["pts"]+=1
            h2h[frozenset((h,a))]=w
        for r in stats.values():r["gd"]=r["gf"]-r["ga"]
        out=list(stats.values());out.sort(key=lambda r:(r["pts"],r["gd"],r["gf"],-lot.get(str(r["player_id"]),10**9)),reverse=True)
        # Historical group-stage seed remains display-only until a visible lot is acknowledged.
        seed={}
        for g in ("A","B","C"):
            for i,r in enumerate(self._table_from_conn(conn,tid,g),1):seed[r["player_id"]]=(i,-int(r.get("pts",0)),-int(r.get("gd",0)),-int(r.get("gf",0)))
        i=0
        while i<len(out):
            key=(out[i]["pts"],out[i]["gd"],out[i]["gf"]);j=i+1
            while j<len(out) and (out[j]["pts"],out[j]["gd"],out[j]["gf"])==key:j+=1
            block=out[i:j];resolved_h2h=False
            if j-i==2:
                a,b=out[i],out[i+1];w=h2h.get(frozenset((a["player_id"],b["player_id"])))
                if w==b["player_id"]:out[i],out[i+1]=b,a;resolved_h2h=True
                elif w==a["player_id"]:resolved_h2h=True
            if j-i>1 and not resolved_h2h:
                if all(str(r["player_id"]) in lot for r in block):
                    out[i:j]=sorted(block,key=lambda r:int(lot[str(r["player_id"])]))
                else:
                    lot_ids=sorted(str(r["player_id"]) for r in block)
                    for r in block:r["lot_needed_ids"]=lot_ids
                    out[i:j]=sorted(block,key=lambda r:seed.get(r["player_id"],(99,0,0,0)))
            i=j
        names={r["player_id"]:r for r in self._fetchall(conn,"SELECT tp.player_id,p.name,tp.team FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id=?",(tid,))}
        for pos,r in enumerate(out,1):
            r["position"]=pos;r["name"]=(names.get(r["player_id"]) or {}).get("name","?");r["team"]=(names.get(r["player_id"]) or {}).get("team","")
        return out

    def standings(self, tid: str) -> dict[str,list[dict]]:
        with self.connect() as conn:
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,)); fmt=meta["format_key"]
            if fmt in ("league3_final", "league4_final", "league5_final"): return {"L":self._table_from_conn(conn,tid,"L")}
            if fmt in ("groups6", "groups6_full", "groups7", "groups7_sf", "groups8_sf", "groups8_barrage","groups10_sf"): return {"A":self._table_from_conn(conn,tid,"A"),"B":self._table_from_conn(conn,tid,"B")}
            if fmt in ("groups9_final4","groups9_barrage_final3","groups9_top8"):
                out={"A":self._table_from_conn(conn,tid,"A"),"B":self._table_from_conn(conn,tid,"B"),"C":self._table_from_conn(conn,tid,"C")}
                if fmt=="groups9_barrage_final3": out["F3"]=self._final3_table_conn(conn,tid)
                return out
            if fmt in ("swiss8","swiss10"): return {"S":self._swiss_table_conn(conn,tid)}
            return {}

    def abandon_tournament(self, tid: str) -> dict:
        """Close an official tournament early without deleting already played matches.

        The event remains official and visible in history, but has no champion, podium or
        settlement. Played matches/scorers stay available to match-based statistics,
        Awards, team/scorer stats, H2H, badges and global match/goal milestones.
        """
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT id,status,is_test FROM tournaments WHERE id=?",(tid,))
            if not t: raise ValueError("Nie znaleziono turnieju.")
            if str(t.get("status") or "")!="active": raise ValueError("Tylko trwający turniej można zakończyć jako niedokończony.")
            if int(t.get("is_test") or 0): raise ValueError("Turniej testowy można po prostu zresetować.")
            meta=self._fetchone(conn,"SELECT format_key FROM flex_tournament_meta WHERE tournament_id=?",(tid,))
            if not meta or str(meta.get("format_key") or "")=="duel1v1":
                raise ValueError("Mecz 1 vs 1 musi zostać normalnie zakończony wynikiem.")
            played=self._fetchone(conn,"SELECT COUNT(*) AS n FROM matches WHERE tournament_id=? AND home_score IS NOT NULL",(tid,))
            played_n=int((played or {}).get("n") or 0)
            if played_n<=0:
                raise ValueError("Nie rozegrano jeszcze żadnego meczu. Jeśli chcesz zrezygnować z turnieju, użyj resetu.")
            total=self._fetchone(conn,"SELECT COUNT(*) AS n FROM matches WHERE tournament_id=?",(tid,))
            total_n=int((total or {}).get("n") or 0)
            closed_at=now_iso()
            conn.execute(self._sql("UPDATE tournaments SET status='abandoned',phase='abandoned',champion_player_id=NULL,completed_at=? WHERE id=?"),(closed_at,tid))
            if self._setting_get_conn(conn,CURRENT_KEY)==tid:
                self._setting_set_conn(conn,CURRENT_KEY,"")
            return {"id":tid,"played":played_n,"total":total_n,"closed_at":closed_at}

    def reset_current(self, tid: str) -> None:
        with self.connect() as conn:
            conn.execute(self._sql("DELETE FROM flex_live_events WHERE tournament_id=?"),(tid,))
            conn.execute(self._sql("DELETE FROM flex_match_sources WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM tournament_absences WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM matches WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM tournament_players WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM flex_tournament_meta WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM tournaments WHERE id=?"),(tid,)); self._setting_set_conn(conn,CURRENT_KEY,"")

    def start_new(self) -> None:
        with self.connect() as conn: self._setting_set_conn(conn,CURRENT_KEY,"")

    def clear_flex_history(self) -> None:
        with self.connect() as conn:
            ids=[r["tournament_id"] for r in self._fetchall(conn,"SELECT tournament_id FROM flex_tournament_meta")]
            for tid in ids:
                conn.execute(self._sql("DELETE FROM flex_live_events WHERE tournament_id=?"),(tid,))
                conn.execute(self._sql("DELETE FROM flex_match_sources WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM tournament_absences WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM matches WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM tournament_players WHERE tournament_id=?"),(tid,)); conn.execute(self._sql("DELETE FROM tournaments WHERE id=?"),(tid,))
            conn.execute("DELETE FROM flex_tournament_meta")
            self._setting_set_conn(conn,CURRENT_KEY,"")

    def _finance_ledger_conn(self, conn) -> tuple[list[dict],dict[str,str],int]:
        """Replay official cash events chronologically, including tournament jackpots.

        Old tournaments without cash_player_ids are treated as if everybody played for
        money, preserving v1.7.x behaviour. 1v1 events never consume or create the
        tournament jackpot; if either duelist opted out their stored stake is zero.
        """
        events=self._fetchall(conn,"""
            SELECT t.id,t.created_at,t.completed_at,t.champion_player_id,fm.player_count,fm.format_key,fm.extra_json
            FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
            WHERE t.status='completed' AND t.is_test=0
            ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id
        """)
        parts=self._fetchall(conn,"""SELECT tp.tournament_id,tp.player_id,p.name
            FROM tournament_players tp JOIN players p ON p.id=tp.player_id
            JOIN tournaments t ON t.id=tp.tournament_id
            WHERE t.status='completed' AND t.is_test=0""")
        by_tid=defaultdict(list); names={}
        for r in parts:
            tid=str(r["tournament_id"]);pid=str(r["player_id"]);name=str(r.get("name") or "?")
            by_tid[tid].append(pid);names[pid]=name
        ledger=[];jackpot=0;carry_sources=[]
        for r in events:
            tid=str(r["id"]);pids=list(dict.fromkeys(by_tid.get(tid,[])));champ=str(r.get("champion_player_id") or "")
            try: extra=json.loads(r.get("extra_json") or "{}")
            except Exception: extra={}
            stake=self._stake_cents(extra.get("stake_per_player") or 0);fmt=str(r.get("format_key") or "")
            if "cash_player_ids" in extra:
                cash=[str(x) for x in (extra.get("cash_player_ids") or []) if str(x) in pids]
            else:
                cash=pids.copy()
            entry={
                "id":tid,"created_at":r.get("created_at"),"completed_at":r.get("completed_at"),
                "champion_player_id":champ,"champion_name":names.get(champ,"?"),"player_count":int(r.get("player_count") or len(pids)),
                "format_key":fmt,"stake_cents":stake,"cash_player_ids":cash,"cash_count":len(cash),
                "settled":bool(extra.get("cash_settled") or False),"settled_at":extra.get("cash_settled_at"),
                "contribution_cents":0,"jackpot_in_cents":0,"jackpot_out_cents":jackpot,"prize_cents":0,
                "prize_winner_player_id":None,"prize_winner_name":None,"jackpot_source_ids":[],
            }
            if fmt=="duel1v1":
                if stake>0 and len(cash)==2 and champ in cash:
                    entry["contribution_cents"]=stake*2
                    entry["prize_cents"]=stake*2
                    entry["prize_winner_player_id"]=champ;entry["prize_winner_name"]=names.get(champ,"?")
                entry["jackpot_out_cents"]=jackpot
                ledger.append(entry);continue
            if stake>0 and len(cash)>=2:
                contribution=stake*len(cash);entry["contribution_cents"]=contribution;entry["jackpot_in_cents"]=jackpot
                total=contribution+jackpot
                if champ in cash:
                    entry["prize_cents"]=total;entry["prize_winner_player_id"]=champ;entry["prize_winner_name"]=names.get(champ,"?")
                    entry["jackpot_source_ids"]=carry_sources.copy()
                    jackpot=0;carry_sources=[]
                else:
                    jackpot=total;carry_sources=carry_sources+[tid]
                entry["jackpot_out_cents"]=jackpot
            ledger.append(entry)
        return ledger,names,jackpot

    def finance_event(self, tid: str) -> dict | None:
        with self.connect() as conn:
            ledger,_names,_jackpot=self._finance_ledger_conn(conn)
        return next((dict(x) for x in ledger if str(x.get("id"))==str(tid)),None)

    def current_jackpot_cents(self) -> int:
        with self.connect() as conn:
            _ledger,_names,jackpot=self._finance_ledger_conn(conn)
            return int(jackpot)

    def settlement_tournaments(self, limit: int = 100) -> list[dict]:
        limit=max(1,min(200,int(limit or 100)))
        with self.connect() as conn:
            ledger,_names,_jackpot=self._finance_ledger_conn(conn)
            official=self._fetchall(conn,"""SELECT t.id FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""")
            numbers={str(r["id"]):i+1 for i,r in enumerate(official)}
        rows=list(reversed(ledger))[:limit]
        out=[]
        for r in rows:
            item=dict(r);item["official_no"]=numbers.get(str(r["id"]));item["stake_per_player"]=int(r.get("stake_cents") or 0)/100
            out.append(item)
        return out

    def financial_ranking(self) -> list[dict]:
        with self.connect() as conn:
            ledger,names,_jackpot=self._finance_ledger_conn(conn)
        stats={}
        for e in ledger:
            stake=int(e.get("stake_cents") or 0)
            if stake<=0: continue
            for pid in e.get("cash_player_ids") or []:
                row=stats.setdefault(pid,{"player_id":pid,"name":names.get(pid,"?"),"paid_cents":0,"won_cents":0,"paid_tournaments":0,"wins":0})
                row["paid_cents"]+=stake;row["paid_tournaments"]+=1
            winner=e.get("prize_winner_player_id");prize=int(e.get("prize_cents") or 0)
            if winner and prize>0:
                row=stats.setdefault(winner,{"player_id":winner,"name":names.get(winner,"?"),"paid_cents":0,"won_cents":0,"paid_tournaments":0,"wins":0})
                row["won_cents"]+=prize;row["wins"]+=1
        out=[]
        for row in stats.values():
            item=dict(row);item["balance_cents"]=int(item["won_cents"])-int(item["paid_cents"]);out.append(item)
        out.sort(key=lambda x:(-int(x["balance_cents"]),-int(x["won_cents"]),str(x["name"])))
        return out

    def settlement_summary(self, tournament_ids: list[str]) -> dict:
        requested=list(dict.fromkeys(str(x) for x in (tournament_ids or []) if x))
        if not requested:return {"tournaments":[],"balances":[],"transfers":[],"total_pot_cents":0,"pending_jackpot_cents":0}
        with self.connect() as conn:
            ledger,names,current_jackpot=self._finance_ledger_conn(conn)
        by={str(e["id"]):e for e in ledger};selected=set(x for x in requested if x in by)
        # If a selected tournament receives a carried jackpot, include the source events
        # automatically so debtors and the final creditor balance to zero.
        changed=True
        while changed:
            changed=False
            for tid in list(selected):
                e=by.get(tid) or {}
                for src in e.get("jackpot_source_ids") or []:
                    if src not in selected:
                        selected.add(src);changed=True
        ordered=[e for e in ledger if str(e["id"]) in selected]
        balances=defaultdict(int);total_contrib=0;pending=0
        for e in ordered:
            stake=int(e.get("stake_cents") or 0)
            if stake<=0:continue
            for pid in e.get("cash_player_ids") or []:balances[pid]-=stake
            total_contrib+=int(e.get("contribution_cents") or 0)
            winner=e.get("prize_winner_player_id");prize=int(e.get("prize_cents") or 0)
            if winner and prize>0:balances[str(winner)]+=prize
        # A selected unresolved rollover legitimately has no creditor yet. Surface it
        # instead of creating impossible transfers.
        if ordered:
            latest=ordered[-1]
            if int(latest.get("jackpot_out_cents") or 0)>0 and not latest.get("prize_winner_player_id"):
                pending=int(latest.get("jackpot_out_cents") or 0)
        debtors=[[pid,-amount] for pid,amount in balances.items() if amount<0]
        creditors=[[pid,amount] for pid,amount in balances.items() if amount>0]
        debtors.sort(key=lambda x:(-x[1],names.get(x[0],x[0])));creditors.sort(key=lambda x:(-x[1],names.get(x[0],x[0])))
        transfers=[];i=j=0
        while i<len(debtors) and j<len(creditors):
            amount=min(debtors[i][1],creditors[j][1])
            if amount>0:transfers.append({"from_player_id":debtors[i][0],"from_name":names.get(debtors[i][0],"?"),"to_player_id":creditors[j][0],"to_name":names.get(creditors[j][0],"?"),"amount_cents":amount})
            debtors[i][1]-=amount;creditors[j][1]-=amount
            if debtors[i][1]==0:i+=1
            if creditors[j][1]==0:j+=1
        balance_rows=[{"player_id":pid,"name":names.get(pid,"?"),"balance_cents":amount} for pid,amount in balances.items()]
        balance_rows.sort(key=lambda x:(-x["balance_cents"],x["name"]))
        return {"tournaments":ordered,"balances":balance_rows,"transfers":transfers,"total_pot_cents":total_contrib,
                "pending_jackpot_cents":pending,"current_jackpot_cents":current_jackpot,"expanded_ids":[e["id"] for e in ordered]}

    def completed_tournaments(self, include_tests: bool = False, limit: int = 200) -> list[dict]:
        """Archived FIFA Night events for the read-only history browser.

        Besides normally completed events this includes official tournaments closed early
        with status ``abandoned``. Official numbering counts every official non-duel FIFA
        Night event, so an unfinished night keeps its historical number.
        """
        limit=max(1,min(500,int(limit or 200)))
        with self.connect() as conn:
            official=self._fetchall(conn,"""SELECT t.id FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""")
            numbers={str(r["id"]):i+1 for i,r in enumerate(official)}
            where="WHERE t.status IN ('completed','abandoned')" if include_tests else "WHERE t.status IN ('completed','abandoned') AND t.is_test=0"
            rows=self._fetchall(conn,f"""SELECT t.id,t.status,t.created_at,t.completed_at,t.is_test,t.game_version,t.champion_player_id,p.name champion_name,
                    fm.player_count,fm.format_key,fm.extra_json
                FROM tournaments t
                JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                LEFT JOIN players p ON p.id=t.champion_player_id
                {where}
                ORDER BY COALESCE(t.completed_at,t.created_at) DESC,t.created_at DESC,t.id DESC
                LIMIT {limit}""")
        out=[]
        for r in rows:
            item=dict(r);item["two_leg"]=bool(json.loads(item.pop("extra_json",None) or "{}").get("two_leg"));item["official_no"]=numbers.get(str(r.get("id")));out.append(item)
        return out

    def archived_tournament(self, tid: str) -> dict | None:
        """Exact archive lookup, including entries older than the list's display limit."""
        with self.connect() as conn:
            row=self._fetchone(conn,"""SELECT t.id,t.status,t.created_at,t.completed_at,t.is_test,t.game_version,t.champion_player_id,p.name champion_name,
                    fm.player_count,fm.format_key,fm.extra_json
                FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                LEFT JOIN players p ON p.id=t.champion_player_id
                WHERE t.id=? AND t.status IN ('completed','abandoned')""",(tid,))
            if not row:return None
            row=dict(row);row['two_leg']=bool(json.loads(row.pop('extra_json',None) or '{}').get('two_leg'));row['official_no']=None
            if not int(row.get('is_test') or 0) and row.get('format_key')!='duel1v1':
                official=self._fetchall(conn,"""SELECT t.id FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                    WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                    ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""")
                row['official_no']=next((i+1 for i,r in enumerate(official) if str(r['id'])==str(tid)),None)
            return row

    def last_completed_tournament(self) -> dict | None:
        with self.connect() as conn:
            t=self._fetchone(conn,"""SELECT t.id,t.status,t.created_at,t.completed_at,t.game_version,t.champion_player_id,p.name champion_name
                FROM tournaments t LEFT JOIN players p ON p.id=t.champion_player_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0
                  AND EXISTS (SELECT 1 FROM flex_tournament_meta fm WHERE fm.tournament_id=t.id AND fm.format_key<>'duel1v1')
                ORDER BY COALESCE(t.completed_at,t.created_at) DESC LIMIT 1""")
            if not t: return None
            meta=self._fetchone(conn,"SELECT player_count,format_key FROM flex_tournament_meta WHERE tournament_id=?",(t["id"],))
            if meta:
                t["player_count"]=int(meta["player_count"]); t["format_key"]=meta["format_key"]
            else:
                cnt=self._fetchone(conn,"SELECT COUNT(*) AS c FROM tournament_players WHERE tournament_id=?",(t["id"],))
                t["player_count"]=int(cnt["c"]) if cnt else 0; t["format_key"]="classic6"
            return t

    def _delete_tournament_conn(self, conn, tid: str) -> None:
        conn.execute(self._sql("DELETE FROM match_summary_stats WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM flex_live_events WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM flex_match_sources WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM match_scorers WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM tournament_absences WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM match_events WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM flex_tournament_meta WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM matches WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM tournament_players WHERE tournament_id=?"),(tid,))
        conn.execute(self._sql("DELETE FROM tournaments WHERE id=?"),(tid,))
        if self._setting_get_conn(conn,CURRENT_KEY)==tid: self._setting_set_conn(conn,CURRENT_KEY,"")

    def delete_last_completed_tournament(self) -> dict | None:
        with self.connect() as conn:
            t=self._fetchone(conn,"""SELECT t.id,t.status,t.created_at,t.completed_at,t.champion_player_id,p.name champion_name
                FROM tournaments t LEFT JOIN players p ON p.id=t.champion_player_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0
                  AND EXISTS (SELECT 1 FROM flex_tournament_meta fm WHERE fm.tournament_id=t.id AND fm.format_key<>'duel1v1')
                ORDER BY COALESCE(t.completed_at,t.created_at) DESC LIMIT 1""")
            if not t: return None
            cnt=self._fetchone(conn,"SELECT COUNT(*) AS c FROM tournament_players WHERE tournament_id=?",(t["id"],)); t["player_count"]=int(cnt["c"]) if cnt else 0
            self._delete_tournament_conn(conn,t["id"]); return t

    def delete_archived_tournament(self, tid: str) -> dict:
        """Delete one selected archived tournament (or a completed 1 VS 1 match).

        Deletion always requires an explicit admin confirmation in the UI/API. We intentionally do not support deleting one match
        from the middle of a completed multi-match tournament because it would break
        bracket/standings/champion consistency; such corrections should be made before
        the tournament is closed or by deleting the whole archived tournament.
        """
        tid=str(tid or "").strip()
        if not tid: raise ValueError("Brak turnieju do usunięcia.")
        with self.connect() as conn:
            t=self._fetchone(conn,"SELECT id,status,is_test,created_at,completed_at FROM tournaments WHERE id=?",(tid,))
            if not t: raise ValueError("Nie znaleziono turnieju w historii.")
            if str(t.get("status") or "") not in ("completed","abandoned"):
                raise ValueError("Można usuwać tylko zamknięte pozycje z Historii.")
            meta=self._fetchone(conn,"SELECT format_key,player_count FROM flex_tournament_meta WHERE tournament_id=?",(tid,)) or {}
            out=dict(t);out.update(meta)
            self._delete_tournament_conn(conn,tid)
            return out

    def clear_all_history(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM flex_live_events")
            conn.execute("DELETE FROM flex_match_sources")
            conn.execute("DELETE FROM match_scorers")
            conn.execute("DELETE FROM tournament_absences")
            conn.execute("DELETE FROM match_events"); conn.execute("DELETE FROM match_summary_stats")
            conn.execute("DELETE FROM flex_tournament_meta")
            conn.execute("DELETE FROM matches")
            conn.execute("DELETE FROM tournament_players")
            conn.execute("DELETE FROM tournaments")
            # Keep players and remembered lineups. Only live tournament pointers are cleared.
            self._setting_set_conn(conn,CURRENT_KEY,"")

    def team_stats(self) -> list[dict]:
        """Statystyki klubów z rozegranych oficjalnych meczów (Classic + Flex).

        Mecze z oficjalnych turniejów zamkniętych jako niedokończone liczą się do
        bilansu drużyn, ale tytuły pochodzą wyłącznie z ukończonych turniejów.
        """
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            champions=self._fetchall(conn,"""SELECT tp.team,tp.player_id,p.name,t.game_version
                FROM tournaments t
                JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                JOIN tournament_players tp ON tp.tournament_id=t.id AND tp.player_id=t.champion_player_id
                JOIN players p ON p.id=tp.player_id
                WHERE t.status='completed' AND t.is_test=0 AND fm.format_key<>'duel1v1' AND tp.team<>''""")
        agg=defaultdict(lambda:{"display":None,"matches":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"titles":0,"players":set()})
        by_player=defaultdict(lambda:{"display":None,"player_name":None,"matches":0,"w":0,"d":0,"l":0,"gf":0,"ga":0})
        for m in matches:
            for side in ("home","away"):
                pid=m.get(f"{side}_player_id"); team=" ".join(str(m.get(f"{side}_team") or "").strip().split())
                if not pid or not team: continue
                if normalize_game_version(m.get("game_version"))=="FC26" and self._is_helper_team(team):
                    continue
                nt=self._norm_team_name(team); rec=agg[nt]; rec["display"]=rec["display"] or team; rec["matches"]+=1; rec["players"].add(pid)
                hs,ass=self._stats_score_pair(m)
                gf,ga=(hs,ass) if side=="home" else (ass,hs)
                rec["gf"]+=gf; rec["ga"]+=ga
                team_result=self._team_result_from_score(hs,ass,side=="home")
                rec[{"W":"w","D":"d","L":"l"}[team_result]]+=1
                pr=by_player[(nt,pid)]; pr["display"]=pr["display"] or team; pr["player_name"]=m.get(f"{side}_name") or "?"; pr["matches"]+=1; pr["gf"]+=gf; pr["ga"]+=ga; pr[{"W":"w","D":"d","L":"l"}[team_result]]+=1
        for c in champions:
            team=" ".join(str(c.get("team") or "").strip().split())
            if team:
                if normalize_game_version(c.get("game_version"))=="FC26" and self._is_helper_team(team):
                    continue
                nt=self._norm_team_name(team); agg[nt]["display"]=agg[nt]["display"] or team; agg[nt]["titles"]+=1; agg[nt]["players"].add(c["player_id"])
        best_by_team={}
        for (nt,pid),v in by_player.items():
            played=v["matches"] or 1; score=(v["w"],v["w"]/played,v["gf"]-v["ga"],v["gf"])
            old=best_by_team.get(nt)
            if not old or score>old[0]: best_by_team[nt]=(score,v)
        out=[]
        for nt,v in agg.items():
            if not v["matches"]: continue
            bp=(best_by_team.get(nt) or (None,{}))[1]
            out.append({"team":v["display"] or nt,"matches":v["matches"],"w":v["w"],"d":v["d"],"l":v["l"],"gf":v["gf"],"ga":v["ga"],
                        "gd":v["gf"]-v["ga"],"titles":v["titles"],"players":len(v["players"]),"win_pct":round(v["w"]/v["matches"]*100,1),
                        "goals_per_match":round(v["gf"]/v["matches"],2),"best_player":bp.get("player_name") or "—","best_player_wins":bp.get("w",0)})
        out.sort(key=lambda x:(x["titles"],x["w"],x["win_pct"],x["gd"]),reverse=True)
        return out

    def belt_state(self, matches=None) -> dict:
        with self.connect() as conn:
            if matches is None:matches=self._official_matches_conn(conn)
            seed=self._fetchone(conn,"""SELECT t.id,t.champion_player_id,t.completed_at,t.created_at,p.name FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id JOIN players p ON p.id=t.champion_player_id WHERE t.is_test=0 AND t.status='completed' AND fm.format_key<>'duel1v1' ORDER BY COALESCE(t.completed_at,t.created_at),t.id LIMIT 1""")
            # Number archived official FIFA Nights exactly like profiles/history. Duels
            # have no FIFA Night number; live tournaments are not numbered prematurely.
            archived=self._fetchall(conn,"""SELECT t.id FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""")
        result=belt_replay(matches,seed,self._result_for_player)
        official_numbers={str(row['id']):i for i,row in enumerate(archived,1)}
        for item in result['history']:
            tid=str(item['tournament_id'])
            item['event_context']=('1 VS 1 · Dwumecz' if item['duel'] else '1 VS 1') if item.get('format_key')=='duel1v1' else (f'FIFA Night #{official_numbers[tid]}' if tid in official_numbers else 'FIFA Night (w toku)')
        if seed:seed['official_no']=official_numbers.get(str(seed['id']))
        return result

    def player_belt(self, pid, matches=None):
        b=self.belt_state(matches)
        return {**b['players'].get(pid,{'captures':0,'defenses':0,'best_streak':0,'matches':0}), 'current':b['holder_id']==pid,'streak':b['streak'] if b['holder_id']==pid else 0,'history':[m for m in b['history'] if pid in (m['home_id'],m['away_id'])]}

    def competition_preview(self, matches):
        with self.connect() as conn:official=self._official_matches_conn(conn)
        ratings,changes,_=replay_elo(official,self._result_for_player)
        belt=self.belt_state(official)
        out=[]
        for m in matches:
            if m.get('home_score') is not None and m.get('tournament_id') and m.get('match_no') is not None:
                key=(str(m['tournament_id']),int(m['match_no']))
                h=changes.get((*key,m.get('home_player_id')));a=changes.get((*key,m.get('away_player_id')))
                out.append({'home_elo':round(h['elo']), 'away_elo':round(a['elo']), 'home_delta':round(h['delta'],1), 'away_delta':round(a['delta'],1)} if h and a else None)
            else:out.append(match_preview(ratings,belt,m))
        return out

    def elo_ranking(self, matches=None) -> list[dict]:
        if matches is None:
            with self.connect() as conn:
                matches=self._official_matches_conn(conn)
        return replay_elo(matches,self._result_for_player)[0]

    def player_profile(self, pid: str) -> dict | None:
        """Profil gracza i historia jego oficjalnych meczów."""
        base=next((x for x in self.all_time_stats() if x["player_id"]==pid),None)
        if not base:return None
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            summary_rows=self._fetchall(conn,"""
                SELECT ms.tournament_id,ms.match_no,ms.stats_json,m.home_player_id,m.away_player_id
                FROM match_summary_stats ms
                JOIN matches m ON m.tournament_id=ms.tournament_id AND m.match_no=ms.match_no
                JOIN tournaments t ON t.id=m.tournament_id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0
                  AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'
                ORDER BY COALESCE(m.played_at,t.completed_at,t.created_at),m.tournament_id,m.match_no
            """)
            event_rows=self._fetchall(conn,"""
                SELECT me.tournament_id,me.match_no,me.event_order,me.event_type,me.minute_label,
                       me.actor_player_id,me.credited_player_id,me.actor_team_name,me.credited_team_name,
                       me.footballer_name,me.related_footballer_name,me.synthetic_de
                FROM match_events me
                JOIN matches m ON m.tournament_id=me.tournament_id AND m.match_no=me.match_no
                JOIN tournaments t ON t.id=m.tournament_id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0
                  AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'
                  AND (m.home_player_id=? OR m.away_player_id=?)
                ORDER BY COALESCE(m.played_at,t.completed_at,t.created_at),m.tournament_id,m.match_no,me.event_order,me.id
            """,(pid,pid))
            official_rows=self._fetchall(conn,"""
                SELECT t.id,t.status,t.champion_player_id,t.created_at,t.completed_at,t.game_version,fm.format_key,fm.player_count
                FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id
            """)
            participations=self._fetchall(conn,"""SELECT tp.tournament_id,tp.team FROM tournament_players tp
                JOIN tournaments t ON t.id=tp.tournament_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE tp.player_id=? AND t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'""",(pid,))
            team_by_tid={str(r['tournament_id']):r.get('team') for r in participations}
            placements={}
            for r in official_rows:
                tid0=str(r['id'])
                if tid0 not in team_by_tid or r['status']!='completed' or not r.get('champion_player_id'):continue
                order=self._placement_order_conn(conn,tid0)
                if str(pid) in order:
                    place=order.index(str(pid))+1
                    if r.get('format_key')=='knockout8' and place in (3,4):
                        thirds,tied=self._knockout8_third_conn(conn,tid0)
                        if tied and str(pid) in thirds:place=3
                    placements[tid0]=place
        official_numbers={str(row.get("id") or ""):i+1 for i,row in enumerate(official_rows)}
        summary_by_match={}
        for row in summary_rows:
            try: stats=json.loads(row.get("stats_json") or "{}")
            except Exception: stats={}
            if isinstance(stats,dict):
                summary_by_match[(str(row.get("tournament_id") or ""),int(row.get("match_no") or 0))]=stats
        def _metric(obj,key):
            try:
                value=obj.get(key)
                return None if value is None or isinstance(value,bool) else float(value)
            except Exception:return None
        def _fin_side(stats,side):
            raw=stats.get(side) or {}
            return {'xg_for':_metric(raw,'expected_goals'),'shots_for':_metric(raw,'shots')}
        reference_pairs=[]
        for m in matches:
            if not m.get('home_player_id') or not m.get('away_player_id') or m.get('home_player_id')==m.get('away_player_id') or m.get('away_score') is None:continue
            stats=summary_by_match.get((str(m['tournament_id']),int(m['match_no']))) or {}
            if not stats.get('usable_for_awards'):continue
            hs,ass=self._stats_score_pair(m)
            reference_pairs.append((hs,ass,_fin_side(stats,'home'),_fin_side(stats,'away')))
        rating_reference=dna_reference(reference_pairs)
        events_by_match=defaultdict(list)
        for row in event_rows:
            events_by_match[(str(row.get("tournament_id") or ""),int(row.get("match_no") or 0))].append(row)
        own=[m for m in matches if pid in (m.get("home_player_id"),m.get("away_player_id"))]
        teams=defaultdict(lambda:{"matches":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"display":None})
        opponents=defaultdict(lambda:{"name":None,"meetings":0,"w":0,"d":0,"l":0,"gf":0,"ga":0})
        history=[]
        for m in own:
            home=m.get("home_player_id")==pid
            team_raw=m.get("home_team") if home else m.get("away_team")
            team=" ".join(str(team_raw or "").strip().split())
            opp=m.get("away_player_id") if home else m.get("home_player_id"); opp_name=m.get("away_name") if home else m.get("home_name")
            hs,ass=self._stats_score_pair(m); gf,ga=(hs,ass) if home else (ass,hs)
            result=self._result_for_player(m,pid)
            team_result=self._team_result_from_score(hs,ass,home)
            if team:
                nt=self._norm_team_name(team); tr=teams[nt];tr["display"]=tr["display"] or team;tr["matches"]+=1;tr["gf"]+=gf;tr["ga"]+=ga;tr[{"W":"w","D":"d","L":"l"}[team_result]]+=1
            if opp:
                orc=opponents[opp];orc["name"]=opp_name or "?";orc["meetings"]+=1;orc["gf"]+=gf;orc["ga"]+=ga;orc[{"W":"w","D":"d","L":"l"}[result]]+=1
            score=f"{m['home_score']}:{m['away_score']}"
            player_score=f"{m['home_score']}:{m['away_score']}" if home else f"{m['away_score']}:{m['home_score']}"
            if m.get("home_penalties") is not None and m.get("away_penalties") is not None:
                pen_label="k. dwumeczu" if m.get("stage")=="DUEL_LEG2" else "k."
                score+=f" ({pen_label} {m['home_penalties']}:{m['away_penalties']})"
                player_score+=(f" ({pen_label} {m['home_penalties']}:{m['away_penalties']})" if home else f" ({pen_label} {m['away_penalties']}:{m['home_penalties']})")
            tid=str(m.get("tournament_id") or "");match_no=int(m.get("match_no") or 0);fmt=str(m.get("format_key") or "")
            event_context=("1 VS 1 · Dwumecz" if str(m.get("stage")).startswith("DUEL_LEG") else "1 VS 1") if fmt=="duel1v1" else (f"FIFA Night #{official_numbers[tid]}" if tid in official_numbers else "FIFA Night (w toku)")
            summary_detail=None
            stats=summary_by_match.get((tid,match_no)) or {}
            if isinstance(stats,dict) and bool(stats.get("usable_for_awards")):
                shome=stats.get("home") or {};saway=stats.get("away") or {};mine,sopp=(shome,saway) if home else (saway,shome)
                summary_detail={
                    "xg_for":_metric(mine,"expected_goals"),"xg_against":_metric(sopp,"expected_goals"),
                    "shots_for":_metric(mine,"shots"),"shots_against":_metric(sopp,"shots"),
                    "possession_for":_metric(mine,"possession"),"possession_against":_metric(sopp,"possession"),
                    "fouls_for":_metric(mine,"fouls"),"fouls_against":_metric(sopp,"fouls"),
                }
                if not any(v is not None for v in summary_detail.values()):summary_detail=None
            event_detail=[]
            for er in events_by_match.get((tid,match_no),[]):
                if int(er.get("synthetic_de") or 0):continue
                event_detail.append({
                    "event_type":str(er.get("event_type") or ""),"minute_label":str(er.get("minute_label") or ""),
                    "footballer_name":str(er.get("footballer_name") or ""),"related_footballer_name":str(er.get("related_footballer_name") or ""),
                    "team":str(er.get("actor_team_name") or er.get("credited_team_name") or ""),
                })
            history.append({"result":result,"played_at":m.get("played_at") or m.get("completed_at") or m.get("created_at"),"stage":m.get("stage"),
                            "tournament_id":tid,"match_no":match_no,"format_key":fmt,"event_context":event_context,
                            "opponent":opp_name or "?","team":team or "—","opponent_team":m.get("away_team") if home else m.get("home_team"),
                            "score":score,"player_score":player_score,"summary":summary_detail,"events":event_detail})
        team_rows=[]
        for v in teams.values():
            team_rows.append({"team":v["display"],"matches":v["matches"],"w":v["w"],"d":v["d"],"l":v["l"],"gf":v["gf"],"ga":v["ga"],"gd":v["gf"]-v["ga"],"win_pct":round(v["w"]/v["matches"]*100,1)})
        team_rows.sort(key=lambda x:(x["matches"],x["w"],x["win_pct"]),reverse=True)
        opp_rows=[{"player_id":opid,**v} for opid,v in opponents.items()]
        frequent=max(opp_rows,key=lambda x:(x["meetings"],x["w"]+x["l"]),default=None)
        nemesis=max((x for x in opp_rows if x["l"]>0),key=lambda x:(x["l"]-x["w"],x["l"],x["meetings"]),default=None)
        favorite=max((x for x in opp_rows if x["w"]>0),key=lambda x:(x["w"]-x["l"],x["w"],x["meetings"]),default=None)
        last_results=[self._result_for_player(m,pid) for m in own[-5:]]

        # Advanced Stats use only trusted HOME/AWAY-mapped Summary values. Missing
        # historical Summary is ignored rather than treated as zero. The profile
        # intentionally exposes the averages only, not a visible Summary-match count.
        adv={
            "xg_for":0.0,"xg_against":0.0,"xg_n":0,
            "shots_for":0.0,"shots_against":0.0,"shots_n":0,
            "possession":0.0,"possession_n":0,
            "fouls":0.0,"fouls_n":0,
        }
        def _num(v):
            try:
                if v is None or isinstance(v,bool):return None
                return float(v)
            except Exception:return None
        for row in summary_rows:
            if str(pid) not in (str(row.get("home_player_id") or ""),str(row.get("away_player_id") or "")):continue
            try:stats=json.loads(row.get("stats_json") or "{}")
            except Exception:stats={}
            if not isinstance(stats,dict) or not bool(stats.get("usable_for_awards")):
                continue
            home=stats.get("home") or {};away=stats.get("away") or {}
            mine,opp=(home,away) if str(row.get("home_player_id") or "")==str(pid) else (away,home)
            xgf=_num(mine.get("expected_goals"));xga=_num(opp.get("expected_goals"))
            if xgf is not None and xga is not None:
                adv["xg_for"]+=xgf;adv["xg_against"]+=xga;adv["xg_n"]+=1
            shf=_num(mine.get("shots"));sha=_num(opp.get("shots"))
            if shf is not None and sha is not None:
                adv["shots_for"]+=shf;adv["shots_against"]+=sha;adv["shots_n"]+=1
            pos=_num(mine.get("possession"))
            if pos is not None:
                adv["possession"]+=pos;adv["possession_n"]+=1
            fouls=_num(mine.get("fouls"))
            if fouls is not None:
                adv["fouls"]+=fouls;adv["fouls_n"]+=1
        advanced_stats={}
        if adv["xg_n"]:
            advanced_stats.update({
                "xg_per_match":round(adv["xg_for"]/adv["xg_n"],2),
                "xga_per_match":round(adv["xg_against"]/adv["xg_n"],2),
                "xgd_per_match":round((adv["xg_for"]-adv["xg_against"])/adv["xg_n"],2),
            })
        if adv["shots_n"]:
            advanced_stats.update({
                "shots_per_match":round(adv["shots_for"]/adv["shots_n"],1),
                "shots_against_per_match":round(adv["shots_against"]/adv["shots_n"],1),
            })
        if adv["possession_n"]:
            advanced_stats["possession_pct"]=round(adv["possession"]/adv["possession_n"],1)
        if adv["fouls_n"]:
            advanced_stats["fouls_per_match"]=round(adv["fouls"]/adv["fouls_n"],1)
        # Reuse the full official match list, not the 15-row recent history slice.
        # Archived FIFA Night only; 1v1 and tests never enter the tournament chart.
        import math
        tournament_stats=defaultdict(lambda:{"w":0,"d":0,"l":0,"gf":0,"ga":0,"xg":[]})
        for m,hist in zip(own,history):
            tid0=hist["tournament_id"]
            if tid0 not in team_by_tid:continue
            row=tournament_stats[tid0]
            row[{"W":"w","D":"d","L":"l"}[hist["result"]]]+=1
            hs,ass=self._stats_score_pair(m)
            gf,ga=(hs,ass) if m.get("home_player_id")==pid else (ass,hs)
            row["gf"]+=gf;row["ga"]+=ga
            xg=(hist.get("summary") or {}).get("xg_for")
            if xg is not None and math.isfinite(xg) and xg>=0:row["xg"].append(xg)
        elo_rows,elo_matches,elo_tournaments=replay_elo(matches,self._result_for_player)
        elo=next((r for r in elo_rows if r['player_id']==pid),None)
        dna_samples=[]
        for m,hist in zip(own,history):
            hs,ass=self._stats_score_pair(m)
            gf,ga=(hs,ass) if m.get('home_player_id')==pid else (ass,hs)
            key=(hist['tournament_id'],hist['match_no'])
            hist.update({'elo':elo_matches.get((*key,pid))})
            ev=[e for e in events_by_match.get(key,[]) if not int(e.get('synthetic_de') or 0)]
            # Mentality uses actual score, not the technical DE advantage. For
            # comeback/lead retention require a complete, correctly attributed goal timeline.
            goal_types={'normal_goal','penalty_goal','own_goal'}
            goals=[e for e in ev if e.get('event_type') in goal_types]
            sides=[('for' if e.get('credited_player_id')==pid else 'against'
                    if e.get('credited_player_id') in (m.get('home_player_id'),m.get('away_player_id')) else None) for e in goals]
            hp,ap=m.get('home_penalties'),m.get('away_penalties')
            shootout=None
            if m.get("stage")!="DUEL_LEG2" and gf==ga and hp is not None and ap is not None and hp!=ap:
                shootout='W' if (hp>ap)==(m.get('home_player_id')==pid) else 'L'
            decisive=(m.get('format_key')!='duel1v1' and m.get('stage') in
                      {'QF','BARRAGE','SF','LB','LB_FINAL','WB_FINAL','FINAL','RESET_FINAL','FINAL3'})
            pressure=pressure_observations(gf,ga,shootout=shootout,decisive=decisive,goal_sides=sides if goals else None)
            dna_samples.append({'gf':gf,'ga':ga,'summary':hist.get('summary'),'pressure':pressure,'result':hist.get('result')})
        career=[]
        for r in official_rows:
            tid0=str(r["id"])
            if tid0 not in team_by_tid:continue
            row=tournament_stats[tid0];n=row["w"]+row["d"]+row["l"]
            career.append({"tournament_id":tid0,"official_no":official_numbers[tid0],"status":r["status"],
                "date":r.get("completed_at") or r.get("created_at"),"format_key":r.get("format_key"),"game_version":r.get("game_version"),
                "player_count":int(r.get("player_count") or 0),"team":team_by_tid[tid0] or "—","place":placements.get(tid0),
                "matches":n,**{k:row[k] for k in ("w","d","l","gf","ga")},
                "win_pct":round(100*row["w"]/n,1) if n else None,"goals_per_match":round(row["gf"]/n,2) if n else None,
                "xg_per_match":round(sum(row["xg"])/len(row["xg"]),2) if row["xg"] else None,"elo":elo_tournaments.get((tid0,pid))})
        return {**base,"form":last_results,"teams":team_rows,"most_frequent":frequent,"nemesis":nemesis,"favorite":favorite,"history":history[-15:][::-1],"advanced_stats":advanced_stats,"tournament_history":career[::-1],"elo":elo,"player_dna":player_dna(dna_samples,rating_reference),"belt":self.player_belt(pid,matches)}


    def player_award_wins(self, player_id: str) -> list[dict]:
        """Organizer-selected individual Awards, deduplicated by Awards season.

        Season 1 may have a copied legacy ``flex_award_selections_<year>`` key after
        migration. Prefer the explicit ``season_N`` scope so player profiles do not
        show the same Award twice.
        """
        pid=str(player_id or "")
        if not pid:return []
        titles={
            "player_year":"Gracz Sezonu","offensive":"Ofensywny Gracz Sezonu","defense":"Beton Sezonu",
            "player_scorers":"Król Strzelców FIFA Night","clutch":"Clutch Player Sezonu",
            "late_king":"Król Końcówek","comeback_king":"Comeback King","fair_play":"Fair Play",
            "regular":"Najbardziej Regularny","progress":"Największy Progres","spectacle":"Najbardziej Widowiskowy Gracz",
            "penalties":"Król Karnych","duel":"Król 1 vs 1","universal":"Najbardziej Uniwersalny Gracz",
            "wildcards":"Król Wild Cardów","debut":"Debiut Sezonu","outsider":"Najlepszy spoza dominatorów",
            "finance":"Rekin Finansowy",
        }
        direct=set(titles)-{"player_scorers"}
        with self.connect() as conn:
            rows=self._fetchall(conn,"SELECT key,value FROM app_settings WHERE key LIKE ?",("flex_award_selections_%",))
        explicit_seasons=[]; legacy=[]
        for r in rows:
            key=str(r.get("key") or "")
            m=re.search(r"flex_award_selections_season_(\d+)$",key)
            if m: explicit_seasons.append((int(m.group(1)),r))
            else:
                m=re.search(r"flex_award_selections_(\d{4})$",key)
                if m: legacy.append((int(m.group(1)),r))
        source=[]
        source.extend((f"Sezon {no}",no,r) for no,r in explicit_seasons)
        # Keep genuinely old calendar scopes only when no season-scoped data exists for
        # the current system. This avoids the Season 1 migration duplicate.
        if not explicit_seasons:
            source.extend((str(year),year,r) for year,r in legacy)
        out=[]
        for period_label,order_no,r in source:
            try:data=json.loads(r.get("value") or "{}")
            except Exception:continue
            for cat,sel in (data or {}).items():
                cat=str(cat);sel=sel or {};cid=str(sel.get("id") or "")
                belongs=(cat in direct and cid==pid) or (cat=="player_scorers" and cid.split("|",1)[0]==pid)
                if belongs:
                    out.append({"year":order_no,"season_no":order_no if period_label.startswith("Sezon ") else None,"period":period_label,"key":cat,"title":titles.get(cat,cat),"name":str(sel.get("name") or ""),"selected_at":sel.get("selected_at")})
        out.sort(key=lambda x:(int(x.get("year") or 0),x["title"]))
        return out

    def player_trophy_case(self, player_id: str, center=None, awards=None) -> dict:
        """Badges, selected annual awards and global milestone moments connected with a player."""
        pid=str(player_id or "")
        if not pid:return {"badges":[],"badge_count":0,"badge_total":0,"awards":[],"milestones":[]}
        ach=self.achievement_center() if center is None else center
        pa=next((x for x in ach.get("players",[]) if str(x.get("player_id"))==pid),None) or {}
        with self.connect() as conn:
            prow=self._fetchone(conn,"SELECT name FROM players WHERE id=?",(pid,))
        pname=str((prow or {}).get("name") or "")
        milestones=[]
        for x in self.global_milestones().get("timeline",[]):
            detail=str(x.get("detail") or "")
            resolution=x.get("scorer_resolution") or {}
            # Timeline details are rebuilt from current player names, so historical renames remain visible.
            text_hit=bool(pname and pname.casefold() in detail.casefold())
            scorer_hit=str(resolution.get("player_id") or "")==pid
            if text_hit or scorer_hit:
                milestones.append(x)
        milestones.sort(key=lambda x:x.get("earned_at") or "",reverse=True)
        return {
            "badges":pa.get("unlocked") or [],
            "badge_count":int(pa.get("count") or 0),
            "badge_total":int(pa.get("total") or len(ach.get("catalog") or [])),
            "awards":self.player_award_wins(pid) if awards is None else awards,
            "milestones":milestones[:12],
        }

    # ------------------------------------------------------------------
    # Achievements & global FIFA Night milestones (v1.8.0 hotfix 18)
    # ------------------------------------------------------------------
    @staticmethod
    def _event_when_match(m: dict) -> str:
        return str(m.get("played_at") or m.get("completed_at") or m.get("created_at") or "")

    @staticmethod
    def _achievement_catalog() -> list[dict]:
        # ``category`` is presentation metadata only. It lets the public badge guide
        # stay readable as the collection grows; achievement logic still keys only on
        # ``key`` and historical unlock moments never depend on the UI grouping.
        return [
            {"key":"first_blood","icon":"🥇","name":"Pierwsza krew","desc":"Pierwsze oficjalne zwycięstwo.","category":"career"},
            {"key":"first_title","icon":"🏆","name":"Pierwszy skalp","desc":"Pierwszy wygrany turniej FIFA Night.","category":"career"},
            {"key":"wins_10","icon":"🔟","name":"10 zwycięstw","desc":"10 oficjalnych zwycięstw.","category":"career"},
            {"key":"wins_50","icon":"5️⃣0️⃣","name":"50 zwycięstw","desc":"50 oficjalnych zwycięstw.","category":"career"},
            {"key":"matches_100","icon":"💯","name":"100 meczów","desc":"100 oficjalnych meczów.","category":"career"},
            {"key":"goals_100","icon":"⚽","name":"100 goli","desc":"100 strzelonych goli w oficjalnych meczach.","category":"career"},
            {"key":"titles_5","icon":"👑","name":"Pięciokrotny mistrz","desc":"5 wygranych turniejów FIFA Night.","category":"career"},
            {"key":"on_fire","icon":"🔥","name":"On Fire","desc":"5 oficjalnych zwycięstw z rzędu.","category":"rivalry"},
            {"key":"unstoppable","icon":"🚀","name":"Nie do zatrzymania","desc":"10 oficjalnych zwycięstw z rzędu.","category":"rivalry"},
            {"key":"wall","icon":"🧱","name":"Mur","desc":"3 czyste konta z rzędu.","category":"rivalry"},
            {"key":"massacre","icon":"💥","name":"Masakra","desc":"Zwycięstwo różnicą co najmniej 5 goli.","category":"match"},
            {"key":"thriller","icon":"🎬","name":"Thriller","desc":"Wygrany mecz jedną bramką, w którym padło co najmniej 7 goli.","category":"match"},
            {"key":"ice_cold","icon":"🥶","name":"Ice Cold","desc":"Wygrana seria rzutów karnych.","category":"match"},
            {"key":"many_clubs","icon":"🔄","name":"Człowiek wielu klubów","desc":"Zwycięstwo oficjalnego meczu pięcioma różnymi drużynami.","category":"teams"},
            {"key":"wild_one","icon":"🎲","name":"Wild One","desc":"Wygrany turniej drużyną z Wild Carda.","category":"teams"},
            {"key":"perfect_night","icon":"💯","name":"Perfect Night","desc":"Wygraj FIFA Night, wygrywając każdy swój mecz w regulaminowych 90 minutach — bez remisu, dogrywki i serii karnych.","category":"tournament"},
            {"key":"unkillable","icon":"🔥","name":"Nie do zabicia","desc":"Wygraj mecz po tym, jak przegrywałeś co najmniej 3 golami.","category":"match"},
            {"key":"ten_men","icon":"🟥","name":"W dziesiątkę raźniej","desc":"Wygraj mecz mimo czerwonej kartki dla swojej drużyny.","category":"match"},
            {"key":"penalty_executioner","icon":"🎯","name":"Egzekutor z wapna","desc":"Zdobądź 10 goli z rzutów karnych w trakcie meczu.","category":"hero"},
            {"key":"after_hours","icon":"➕","name":"Po godzinach","desc":"Zdobądź gola na wagę zwycięstwa w dogrywce.","category":"hero"},
            {"key":"hat_trick_express","icon":"🎩","name":"Hat-trick Express","desc":"Niech jeden piłkarz Twojej drużyny zdobędzie hat-tricka w ciągu maksymalnie 15 minut.","category":"hero"},
            {"key":"butcher","icon":"🪓","name":"Rzeźnik","desc":"Uzbieraj 25 punktów dyscyplinarnych w szczegółowo śledzonych meczach (żółta = 1, czerwona = 3).","category":"hero"},
            {"key":"joker","icon":"🃏","name":"Joker","desc":"Zmiennik zdobywa gola na wagę zwycięstwa po wejściu z ławki.","category":"hero"},
            {"key":"from_the_dead","icon":"🐦‍🔥","name":"Powrót zza grobu","desc":"Wygrany Double Elimination po wcześniejszym spadku do Losers Bracket.","category":"tournament"},
            {"key":"shark","icon":"🦈","name":"Rekin","desc":"Historyczny bilans finansowy osiąga co najmniej +250 zł.","category":"finance"},
            {"key":"sponsor","icon":"🤡","name":"Sponsor imprezy","desc":"Historyczny bilans finansowy spada do -250 zł lub niżej.","category":"finance"},
            {"key":"back_to_back","icon":"🏆","name":"Back to Back","desc":"Dwa tytuły FIFA Night z rzędu.","category":"career"},
            {"key":"steel_nerves","icon":"🧊","name":"Nerwy ze stali","desc":"Wygrany finał FIFA Night po rzutach karnych.","category":"tournament"},
            {"key":"executioner","icon":"⚔️","name":"Egzekutor","desc":"Trzy wygrane mecze eliminacyjne w jednym turnieju.","category":"tournament"},
            {"key":"revenge","icon":"😈","name":"Zemsta najlepiej smakuje","desc":"Po wcześniejszej porażce z rywalem w tym samym turnieju pokonaj go później w meczu, po którym odpada lub w finale.","category":"rivalry"},
            {"key":"fortress","icon":"🏰","name":"Twierdza","desc":"Wygraj turniej bez straty ani jednego gola.","category":"tournament"},
            {"key":"on_the_edge","icon":"🫀","name":"Na styku","desc":"Wygraj trzy mecze różnicą jednej bramki w jednym turnieju.","category":"tournament"},
            {"key":"champion_hunter","icon":"🏹","name":"Łowca mistrza","desc":"Pokonaj obrońcę tytułu w następnym FIFA Night.","category":"rivalry"},
            {"key":"last_ticket","icon":"🎟️","name":"Rzutem na taśmę","desc":"Wyjdź z grupy z ostatniego premiowanego miejsca i wygraj cały turniej.","category":"tournament"},
            {"key":"rebirth","icon":"♻️","name":"Odrodzenie","desc":"Przegraj mecz w grupie lub lidze, a mimo to wygraj cały turniej.","category":"tournament"},

            # R27 — approved additions. Summary-based badges are intentionally
            # conservative and never infer missing historical statistics.
            {"key":"full_control","icon":"👑","name":"Pełna kontrola","desc":"Wygraj mecz z co najmniej 60% posiadania, przewagą xG minimum 1,00 i co najmniej 5 strzałami więcej od rywala.","category":"match"},
            {"key":"century_heist","icon":"🦹","name":"Napad stulecia","desc":"Wygraj mecz mimo xG niższego od rywala o co najmniej 1,50.","category":"match"},
            {"key":"siege","icon":"💣","name":"Oblężenie","desc":"Osiągnij w jednym meczu co najmniej 15 strzałów i 3,00 xG.","category":"match"},
            {"key":"missed_penalty_win","icon":"😬","name":"Zmarnowana jedenastka","desc":"Wygraj mecz mimo niewykorzystanego rzutu karnego w trakcie gry.","category":"match"},
            {"key":"own_goal_recovery","icon":"🤦","name":"Sam sobie utrudnił","desc":"Wygraj mecz mimo samobója własnej drużyny.","category":"match"},
            {"key":"eternal_finalist","icon":"🥈","name":"Wieczny finalista","desc":"Przegraj trzy finały FIFA Night bez zdobycia tytułu pomiędzy nimi.","category":"career"},
            {"key":"nemesis_h2h","icon":"👻","name":"Nemezis","desc":"Pokonaj tego samego rywala pięć razy z rzędu.","category":"rivalry"},
            {"key":"curse_breaker","icon":"🔄","name":"Przełamanie klątwy","desc":"Po trzech kolejnych porażkach z jednym rywalem wygraj z nim trzy kolejne mecze.","category":"rivalry"},
            {"key":"conquer_everyone","icon":"🌐","name":"Pogromca wszystkich","desc":"Pokonaj każdego rywala, z którym masz co najmniej 3 oficjalne H2H, przy minimum 4 takich rywalach.","category":"rivalry"},
            {"key":"double_crown","icon":"🌎","name":"Podwójna korona","desc":"Zdobądź tytuł FIFA Night klubem oraz reprezentacją.","category":"teams"},
            {"key":"many_colors_champion","icon":"👕","name":"Mistrz wielu barw","desc":"Zdobądź tytuł FIFA Night co najmniej trzema różnymi drużynami.","category":"teams"},
            {"key":"big_jump","icon":"💸","name":"Wielki skok","desc":"Zakończ jeden turniej FIFA Night z wynikiem finansowym co najmniej +200 zł netto.","category":"finance"},
            {"key":"return_to_throne","icon":"👑","name":"Powrót na tron","desc":"Po wcześniejszym mistrzostwie wróć po tytuł po co najmniej pięciu swoich kolejnych FIFA Night bez mistrzostwa.","category":"career"},
            {"key":"club_legend","icon":"🏛️","name":"Klubowa legenda","desc":"Zdobądź trzy tytuły FIFA Night tym samym klubem.","category":"teams"},
            {"key":"one_man_army","icon":"🦸","name":"One Man Army","desc":"Wygraj mecz, zdobywając minimum 3 gole, wszystkie autorstwa jednego piłkarza Twojej drużyny.","category":"hero"},
            {"key":"gas_to_floor","icon":"🔥","name":"Gaz do dechy","desc":"Zdobądź co najmniej 3 gole w pięciu kolejnych oficjalnych meczach.","category":"rivalry"},
            {"key":"five_pack","icon":"✋","name":"Pięciopak","desc":"Niech jeden piłkarz Twojej drużyny zdobędzie 5 goli w jednym oficjalnym meczu.","category":"hero"},
            {"key":"miss_to_hero","icon":"🚫","name":"Z pudła do bohatera","desc":"Ten sam piłkarz nie wykorzystuje karnego, a później zdobywa gola na wagę zwycięstwa.","category":"hero"},
        ]

    def achievement_center(self) -> dict:
        """Return player badges with the historical moment each badge was first earned.

        General match-based badges include every official match, including 1v1. Tournament
        badges deliberately ignore 1v1. Once a historical sequence crosses a condition,
        the first crossing is reported even if the player's current form/balance later changes.
        """
        catalog=self._achievement_catalog()
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            names={str(r["id"]):str(r["name"]) for r in self._fetchall(conn,"SELECT id,name FROM players")}
            events=self._fetchall(conn,"""SELECT t.id,t.status,t.champion_player_id,t.completed_at,t.created_at,t.game_version,fm.format_key,fm.extra_json
                FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""")
            tps=self._fetchall(conn,"""SELECT tp.tournament_id,tp.player_id,tp.team,tp.group_name,tp.tie_order
                FROM tournament_players tp JOIN tournaments t ON t.id=tp.tournament_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0""")
            ledger,_finance_names,_jackpot=self._finance_ledger_conn(conn)
            detailed_events=self._fetchall(conn,"""SELECT me.tournament_id,me.match_no,me.event_order,me.event_type,
                    me.minute,me.stoppage,me.minute_label,me.actor_player_id,me.credited_player_id,
                    me.footballer_name,me.normalized_footballer,me.related_footballer_name,me.synthetic_de,me.confidence
                FROM match_events me
                JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.is_test=0
                ORDER BY me.tournament_id,me.match_no,me.event_order,me.id""")
            summary_rows=self._fetchall(conn,"""SELECT ms.tournament_id,ms.match_no,ms.stats_json
                FROM match_summary_stats ms
                JOIN matches m ON m.tournament_id=ms.tournament_id AND m.match_no=ms.match_no
                JOIN tournaments t ON t.id=m.tournament_id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0
                  AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'""")
            final_rows=self._fetchall(conn,"""SELECT m.tournament_id,m.match_no,m.stage,m.home_player_id,m.away_player_id
                FROM matches m JOIN tournaments t ON t.id=m.tournament_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status='completed' AND t.is_test=0 AND fm.format_key<>'duel1v1'
                  AND m.home_score IS NOT NULL AND m.stage IN ('FINAL','RESET_FINAL')
                ORDER BY COALESCE(t.completed_at,t.created_at),m.tournament_id,m.match_no""")
        detailed_by_match=defaultdict(list)
        for e in detailed_events:
            detailed_by_match[(str(e.get("tournament_id") or ""),int(e.get("match_no") or 0))].append(e)
        team_by={(str(r["tournament_id"]),str(r["player_id"])):str(r.get("team") or "") for r in tps}
        group_by={(str(r["tournament_id"]),str(r["player_id"])):str(r.get("group_name") or "") for r in tps}
        group_players=defaultdict(list);tie_by={}
        for r in tps:
            tid0,pid0,grp0=str(r["tournament_id"]),str(r["player_id"]),str(r.get("group_name") or "")
            tie_by[(tid0,pid0)]=int(r.get("tie_order") or 0)
            if grp0:group_players[(tid0,grp0)].append(pid0)
        tournament_no={str(e["id"]):i+1 for i,e in enumerate(events)}
        event_by={str(e["id"]):e for e in events}
        participants_by_tid=defaultdict(set)
        for r in tps:participants_by_tid[str(r["tournament_id"])].add(str(r["player_id"]))
        team_mode_by_tid={}
        for e in events:
            try:_extra=json.loads(e.get("extra_json") or "{}")
            except Exception:_extra={}
            team_mode_by_tid[str(e["id"])]=effective_team_mode(e.get("game_version"),_extra.get("team_mode") or "clubs")
        summary_by_match={}
        for row in summary_rows:
            try:_stats=json.loads(row.get("stats_json") or "{}")
            except Exception:_stats={}
            if isinstance(_stats,dict) and bool(_stats.get("usable_for_awards")):
                summary_by_match[(str(row.get("tournament_id") or ""),int(row.get("match_no") or 0))]=_stats
        final_runner_by_tid={}
        for row in final_rows:
            tid0=str(row.get("tournament_id") or "");champ0=str((event_by.get(tid0) or {}).get("champion_player_id") or "")
            if not champ0:continue
            home0=str(row.get("home_player_id") or "");away0=str(row.get("away_player_id") or "")
            if champ0 in {home0,away0}:
                final_runner_by_tid[tid0]=away0 if home0==champ0 else home0

        unlocked=defaultdict(dict)
        progress=defaultdict(lambda:{
            "wins":0,"matches":0,"goals":0,"titles":0,"max_win_streak":0,"max_clean_streak":0,
            "pen_wins":0,"win_teams":set(),"max_margin":0,"balance_cents":0,"max_balance_cents":0,"min_balance_cents":0,
            "title_streak":0,"max_title_streak":0,"max_elim_wins_tournament":0,"max_close_wins_tournament":0,
            "penalty_goals":0,"discipline_points":0,"max_comeback_deficit":0,
            "max_three_goal_streak":0,"max_h2h_win_streak":0,"h2h_qualified_count":0,"h2h_beaten_qualified":0,
            "max_lost_final_streak":0,"title_modes":set(),"title_teams":set(),"title_team_labels":{},"max_title_team_count":0,"max_title_drought":0,
            "max_event_net_cents":0,"max_summary_xg":0.0,"max_summary_shots":0,"max_footballer_goals_match":0,
            "max_one_man_army_goals":0,
        })
        win_streak=defaultdict(int);clean_streak=defaultdict(int);three_goal_streak=defaultdict(int)
        h2h_history=defaultdict(list);h2h_counts=defaultdict(int);h2h_wins=defaultdict(int);h2h_win_streak=defaultdict(int)
        lost_final_streak=defaultdict(int);had_title=defaultdict(bool);title_drought=defaultdict(int)
        title_team_counts=defaultdict(lambda:defaultdict(int))

        match_by={(str(m.get("tournament_id") or ""),int(m.get("match_no") or 0)):m for m in matches}

        def match_context(pid,tid,match_no):
            if tid is None or match_no is None:return ""
            pid=str(pid or "");tid=str(tid or "")
            m=match_by.get((tid,int(match_no)))
            if not m:return ""
            home_pid=str(m.get("home_player_id") or "");away_pid=str(m.get("away_player_id") or "")
            if pid not in {home_pid,away_pid}:return ""
            home=(pid==home_pid)
            fmt=str(m.get("format_key") or (event_by.get(tid) or {}).get("format_key") or "")
            hs,ass=self._stats_score_pair(m,fmt)
            gf,ga=(hs,ass) if home else (ass,hs)
            opp=(m.get("away_name") if home else m.get("home_name")) or names.get(away_pid if home else home_pid,"?")
            score=f"{gf}:{ga}"
            hp=m.get("home_penalties");ap=m.get("away_penalties")
            if hp is not None and ap is not None:
                pf,pa=(int(hp),int(ap)) if home else (int(ap),int(hp))
                score+=f" (k. {pf}:{pa})"
            return f"vs {opp} • {score}"

        def event_context(tid,match_no=None):
            if not tid:return ""
            tid=str(tid)
            no=tournament_no.get(tid)
            if no:return f"FIFA Night #{no}"
            if match_no is not None:
                m=match_by.get((tid,int(match_no))) or {}
                fmt=str(m.get("format_key") or "")
                if fmt=="duel1v1":return "1 vs 1"
                if fmt:return "FIFA Night (w toku)"
            return ""

        def team_context(pid,tid,match_no=None):
            if not pid or not tid:return ""
            pid=str(pid);tid=str(tid)
            if match_no is not None:
                m=match_by.get((tid,int(match_no))) or {}
                if str(m.get("home_player_id") or "")==pid:return str(m.get("home_team") or "").strip()
                if str(m.get("away_player_id") or "")==pid:return str(m.get("away_team") or "").strip()
            return str(team_by.get((tid,pid),"") or "").strip()

        def award(pid,key,when="",tid=None,match_no=None,detail=""):
            pid=str(pid or "")
            if not pid or key in unlocked[pid]: return
            unlocked[pid][key]={"key":key,"earned_at":str(when or ""),"tournament_id":str(tid) if tid else None,
                                "tournament_no":tournament_no.get(str(tid)) if tid else None,"match_no":int(match_no) if match_no is not None else None,
                                "event_context":event_context(tid,match_no),"match_context":match_context(pid,tid,match_no),
                                "team_context":team_context(pid,tid,match_no),"detail":str(detail or "")}

        def _num(v):
            try:
                if v is None or isinstance(v,bool):return None
                return float(v)
            except Exception:return None

        # Match achievements in true chronological order.
        for m in matches:
            tid=str(m.get("tournament_id") or "");no=int(m.get("match_no") or 0);when=self._event_when_match(m)
            hs,ass=int(m.get("home_score") or 0),int(m.get("away_score") or 0)
            fmt_here=str((event_by.get(tid) or {}).get("format_key") or "")
            wb_bonus=1 if fmt_here.startswith("double") and str(m.get("stage") or "")=="FINAL" else 0
            actual_hs=max(0,hs-wb_bonus)
            for pid,home in ((str(m.get("home_player_id") or ""),True),(str(m.get("away_player_id") or ""),False)):
                if not pid: continue
                pr=progress[pid];pr["matches"]+=1
                gf=(actual_hs if home else ass);ga=(ass if home else actual_hs);pr["goals"]+=gf
                three_goal_streak[pid]=three_goal_streak[pid]+1 if gf>=3 else 0
                pr["max_three_goal_streak"]=max(pr["max_three_goal_streak"],three_goal_streak[pid])
                if three_goal_streak[pid]>=5:
                    award(pid,"gas_to_floor",when,tid,no,"Co najmniej 3 gole w 5 kolejnych oficjalnych meczach")
                if pr["matches"]==100: award(pid,"matches_100",when,tid,no,f"100. mecz: {m.get('home_name')} {hs}:{ass} {m.get('away_name')}")
                if pr["goals"]>=100 and "goals_100" not in unlocked[pid]: award(pid,"goals_100",when,tid,no,f"Próg 100 goli przekroczony w meczu {m.get('home_name')} {hs}:{ass} {m.get('away_name')}")
                result=self._result_for_player(m,pid)
                if result=="W":
                    pr["wins"]+=1;win_streak[pid]+=1;clean_streak[pid]=clean_streak[pid]+1 if ga==0 else 0
                    if pr["wins"]==1: award(pid,"first_blood",when,tid,no,"")
                    if pr["wins"]==10: award(pid,"wins_10",when,tid,no,"10. oficjalne zwycięstwo")
                    if pr["wins"]==50: award(pid,"wins_50",when,tid,no,"50. oficjalne zwycięstwo")
                    if win_streak[pid]>=5: award(pid,"on_fire",when,tid,no,"5 zwycięstw z rzędu")
                    if win_streak[pid]>=10: award(pid,"unstoppable",when,tid,no,"10 zwycięstw z rzędu")
                    margin=gf-ga;pr["max_margin"]=max(pr["max_margin"],margin)
                    if margin>=5: award(pid,"massacre",when,tid,no,"")
                    if margin==1 and gf+ga>=7: award(pid,"thriller",when,tid,no,"")
                    team=(m.get("home_team") if home else m.get("away_team")) or ""
                    if str(team).strip():
                        pr["win_teams"].add(self._norm_team_name(str(team)))
                        if len(pr["win_teams"])>=5: award(pid,"many_clubs",when,tid,no,"Wygrana pięcioma różnymi drużynami")
                else:
                    win_streak[pid]=0
                    clean_streak[pid]=clean_streak[pid]+1 if ga==0 else 0
                pr["max_win_streak"]=max(pr["max_win_streak"],win_streak[pid]);pr["max_clean_streak"]=max(pr["max_clean_streak"],clean_streak[pid])
                if clean_streak[pid]>=3: award(pid,"wall",when,tid,no,"3 czyste konta z rzędu")
                if m.get("home_penalties") is not None and m.get("away_penalties") is not None and int(m["home_penalties"])!=int(m["away_penalties"]):
                    pen_winner=m["home_player_id"] if int(m["home_penalties"])>int(m["away_penalties"]) else m["away_player_id"]
                    if pid==pen_winner:pr["pen_wins"]+=1;award(pid,"ice_cold",when,tid,no,"")

            # H2H streak/history achievements are updated only by the two players'
            # direct meetings. Matches against anybody else do not interrupt them.
            home_pid=str(m.get("home_player_id") or "");away_pid=str(m.get("away_player_id") or "")
            if home_pid and away_pid:
                rh=self._result_for_player(m,home_pid)
                for pid0,opp0,res0 in ((home_pid,away_pid,rh),(away_pid,home_pid,"L" if rh=="W" else ("W" if rh=="L" else "D"))):
                    hk=(pid0,opp0);h2h_counts[hk]+=1
                    if res0=="W":
                        h2h_wins[hk]+=1;h2h_win_streak[hk]+=1
                    else:
                        h2h_win_streak[hk]=0
                    progress[pid0]["max_h2h_win_streak"]=max(progress[pid0]["max_h2h_win_streak"],h2h_win_streak[hk])
                    if h2h_win_streak[hk]>=5:
                        award(pid0,"nemesis_h2h",when,tid,no,f"5 zwycięstw z rzędu z {names.get(opp0,'rywalem')}")
                    h2h_history[hk].append(res0)
                    if len(h2h_history[hk])>6:h2h_history[hk]=h2h_history[hk][-6:]
                    if h2h_history[hk]==["L","L","L","W","W","W"]:
                        award(pid0,"curse_breaker",when,tid,no,f"Od 0:3 do trzech kolejnych zwycięstw z {names.get(opp0,'rywalem')}")
                for pid0 in (home_pid,away_pid):
                    qualified=[opp0 for (owner,opp0),count in h2h_counts.items() if owner==pid0 and count>=3]
                    beaten=[opp0 for opp0 in qualified if h2h_wins[(pid0,opp0)]>0]
                    progress[pid0]["h2h_qualified_count"]=len(qualified);progress[pid0]["h2h_beaten_qualified"]=len(beaten)
                    if len(qualified)>=4 and len(beaten)==len(qualified):
                        award(pid0,"conquer_everyone",when,tid,no,f"Pokonani wszyscy kwalifikujący się rywale ({len(qualified)})")

            # Summary badges use only trusted HOME/AWAY-mapped snapshots. Missing old
            # Summary rows stay neutral and never count as zeros.
            stats=summary_by_match.get((tid,no))
            if isinstance(stats,dict):
                shome=stats.get("home") or {};saway=stats.get("away") or {}
                for pid0,is_home in ((home_pid,True),(away_pid,False)):
                    if not pid0:continue
                    mine,opp=(shome,saway) if is_home else (saway,shome)
                    xgf=_num(mine.get("expected_goals"));xga=_num(opp.get("expected_goals"))
                    shots=_num(mine.get("shots"));opp_shots=_num(opp.get("shots"));pos=_num(mine.get("possession"))
                    if xgf is not None:progress[pid0]["max_summary_xg"]=max(progress[pid0]["max_summary_xg"],xgf)
                    if shots is not None:progress[pid0]["max_summary_shots"]=max(progress[pid0]["max_summary_shots"],int(shots))
                    if xgf is not None and shots is not None and xgf>=3.0 and shots>=15:
                        award(pid0,"siege",when,tid,no,f"{int(shots)} strzałów • xG {xgf:.2f}")
                    if self._result_for_player(m,pid0)=="W" and xgf is not None and xga is not None:
                        if xga-xgf>=1.5:
                            award(pid0,"century_heist",when,tid,no,f"Wygrana mimo xG {xgf:.2f}:{xga:.2f}")
                        if pos is not None and shots is not None and opp_shots is not None and pos>=60.0 and xgf-xga>=1.0 and shots-opp_shots>=5:
                            award(pid0,"full_control",when,tid,no,f"{pos:.0f}% posiadania • xG +{xgf-xga:.2f} • strzały {int(shots)}:{int(opp_shots)}")

            # New-era badges based on the confirmed EA FC event timeline. These are
            # never inferred for older/manual matches that have no detailed events.
            evs=list(detailed_by_match.get((tid,no),[]))
            if evs:
                evs.sort(key=lambda e:(int(e.get("event_order") or 10**9),int(e.get("minute") or 0),int(e.get("stoppage") or 0)))
                home_pid=str(m.get("home_player_id") or "");away_pid=str(m.get("away_player_id") or "")
                rh=self._result_for_player(m,home_pid) if home_pid else "D"
                winner=home_pid if rh=="W" else (away_pid if rh=="L" else "")

                # Cumulative event counters: penalty goals and discipline points.
                for e in evs:
                    et=str(e.get("event_type") or "")
                    actor=str(e.get("actor_player_id") or "")
                    credited=str(e.get("credited_player_id") or "")
                    synthetic=bool(int(e.get("synthetic_de") or 0))
                    if et=="penalty_goal" and credited and not synthetic:
                        progress[credited]["penalty_goals"]+=1
                        if progress[credited]["penalty_goals"]>=10:
                            award(credited,"penalty_executioner",when,tid,no,"10. gol z rzutu karnego w trakcie meczu")
                    if actor and et in {"yellow_card","red_card"}:
                        progress[actor]["discipline_points"] += 1 if et=="yellow_card" else 3
                        if progress[actor]["discipline_points"]>=25:
                            award(actor,"butcher",when,tid,no,f"25 pkt dyscyplinarnych (aktualnie {progress[actor]['discipline_points']})")

                # W dziesiątkę raźniej: a red card for the eventual match winner.
                if winner and any(str(e.get("event_type") or "")=="red_card" and str(e.get("actor_player_id") or "")==winner for e in evs):
                    award(winner,"ten_men",when,tid,no,"Zwycięstwo mimo czerwonej kartki")
                if winner and any(str(e.get("event_type") or "")=="penalty_miss" and str(e.get("actor_player_id") or "")==winner for e in evs):
                    award(winner,"missed_penalty_win",when,tid,no,"Zwycięstwo mimo niewykorzystanego karnego")
                if winner and any(str(e.get("event_type") or "")=="own_goal" and not int(e.get("synthetic_de") or 0)
                                  and str(e.get("actor_player_id") or "")==winner for e in evs):
                    award(winner,"own_goal_recovery",when,tid,no,"Zwycięstwo mimo samobója własnej drużyny")

                # Goal-sequence badges require a complete REAL goal timeline. The
                # synthetic +1 in a DE Grand Final is excluded from achievements.
                goal_types={"normal_goal","penalty_goal","own_goal"}
                real_goals=[e for e in evs if str(e.get("event_type") or "") in goal_types and not int(e.get("synthetic_de") or 0)]
                known_goals=[e for e in real_goals if str(e.get("credited_player_id") or "") in {home_pid,away_pid}]
                expected_h=actual_hs; expected_a=ass
                goals_complete=(len(real_goals)==len(known_goals)==expected_h+expected_a and
                                sum(1 for e in known_goals if str(e.get("credited_player_id") or "")==home_pid)==expected_h and
                                sum(1 for e in known_goals if str(e.get("credited_player_id") or "")==away_pid)==expected_a)
                if goals_complete:
                    # Replay from 0:0 and remember the largest deficit later overcome
                    # by the eventual real-score winner.
                    actual_winner=home_pid if expected_h>expected_a else (away_pid if expected_a>expected_h else "")
                    if actual_winner:
                        score={home_pid:0,away_pid:0};max_deficit=0
                        other=away_pid if actual_winner==home_pid else home_pid
                        for e in known_goals:
                            credited=str(e.get("credited_player_id") or "")
                            score[credited]+=1
                            max_deficit=max(max_deficit,score.get(other,0)-score.get(actual_winner,0))
                        progress[actual_winner]["max_comeback_deficit"]=max(progress[actual_winner]["max_comeback_deficit"],max_deficit)
                        if max_deficit>=3:
                            award(actual_winner,"unkillable",when,tid,no,f"Zwycięstwo po przegrywaniu {max_deficit} golami")

                        # The match-winning goal is the winner's (loser's final score + 1)th goal.
                        loser_final=expected_a if actual_winner==home_pid else expected_h
                        winner_goal_no=0;winning_goal=None
                        for e in known_goals:
                            if str(e.get("credited_player_id") or "")==actual_winner:
                                winner_goal_no+=1
                                if winner_goal_no==loser_final+1:
                                    winning_goal=e;break
                        if winning_goal:
                            try: win_minute=int(winning_goal.get("minute"))
                            except Exception: win_minute=0
                            scorer=" ".join(str(winning_goal.get("footballer_name") or "").strip().split())
                            if win_minute>90:
                                award(actual_winner,"after_hours",when,tid,no,f"Zwycięski gol w dogrywce: {scorer or '—'} {winning_goal.get('minute_label') or str(win_minute)+"'"}")

                            # Joker: the decisive scorer had previously entered as a substitute.
                            # For substitution events footballer_name = player IN, related = player OUT.
                            scorer_norm=self._norm_scorer_name(scorer)
                            if scorer_norm:
                                win_order=int(winning_goal.get("event_order") or 10**9)
                                sub=next((x for x in evs if str(x.get("event_type") or "")=="substitution"
                                          and str(x.get("actor_player_id") or "")==actual_winner
                                          and self._norm_scorer_name(str(x.get("footballer_name") or ""))==scorer_norm
                                          and int(x.get("event_order") or 10**9)<win_order),None)
                                if sub:
                                    award(actual_winner,"joker",when,tid,no,f"{scorer} wszedł z ławki i zdobył gola na wagę zwycięstwa")
                                miss=next((x for x in evs if str(x.get("event_type") or "")=="penalty_miss"
                                           and str(x.get("actor_player_id") or "")==actual_winner
                                           and self._norm_scorer_name(str(x.get("footballer_name") or ""))==scorer_norm
                                           and int(x.get("event_order") or 10**9)<win_order),None)
                                if miss:
                                    award(actual_winner,"miss_to_hero",when,tid,no,f"{scorer}: pudło z karnego, potem zwycięski gol")

                    # One Man Army uses the official match winner, so a win after a
                    # shoot-out can qualify as long as all regulation/ET goals were
                    # scored by one real footballer. Shoot-out kicks are never in this timeline.
                    if winner:
                        winner_goals=[x for x in known_goals if str(x.get("credited_player_id") or "")==winner]
                        if winner_goals and all(str(x.get("event_type") or "") in {"normal_goal","penalty_goal"} for x in winner_goals):
                            scorers=[(" ".join(str(x.get("footballer_name") or "").strip().split()),self._norm_scorer_name(str(x.get("footballer_name") or ""))) for x in winner_goals]
                            norms={norm for _name,norm in scorers if norm}
                            if len(norms)==1 and len(scorers)==len(winner_goals) and all(norm for _name,norm in scorers):
                                progress[winner]["max_one_man_army_goals"]=max(progress[winner]["max_one_man_army_goals"],len(winner_goals))
                                if len(winner_goals)>=3:
                                    hero=scorers[0][0]
                                    award(winner,"one_man_army",when,tid,no,f"{hero}: wszystkie {len(winner_goals)} goli zwycięzcy")

                    # Hat-trick Express can be earned by either participant, even if
                    # they do not win the match. Own goals are never scorer goals.
                    scorer_goals=defaultdict(list)
                    for e in known_goals:
                        if str(e.get("event_type") or "") not in {"normal_goal","penalty_goal"}:continue
                        pid0=str(e.get("credited_player_id") or "")
                        scorer=" ".join(str(e.get("footballer_name") or "").strip().split())
                        norm=self._norm_scorer_name(scorer)
                        try:minute=int(e.get("minute"))
                        except Exception:continue
                        try:stoppage=int(e.get("stoppage") or 0)
                        except Exception:stoppage=0
                        if pid0 and norm:
                            scorer_goals[(pid0,norm,scorer)].append((minute+max(stoppage,0),e))
                    for (pid0,_norm,scorer),seq in scorer_goals.items():
                        seq.sort(key=lambda x:(x[0],int(x[1].get("event_order") or 10**9)))
                        progress[pid0]["max_footballer_goals_match"]=max(progress[pid0]["max_footballer_goals_match"],len(seq))
                        if len(seq)>=5:
                            award(pid0,"five_pack",when,tid,no,f"{scorer}: {len(seq)} goli w jednym meczu")
                        for i in range(2,len(seq)):
                            span=seq[i][0]-seq[i-2][0]
                            if span<=15:
                                award(pid0,"hat_trick_express",when,tid,no,f"{scorer}: hat-trick w {span} min")
                                break

        # Tournament-context achievements.  These need the history inside one FIFA Night,
        # so they are evaluated per completed tournament instead of as global streaks.
        elimination_stages={"QF","BARRAGE","SF","LB","LB_FINAL","FINAL","RESET_FINAL"}
        proper_events=[e for e in events if str(e.get("format_key") or "")!="duel1v1"]
        completed_events=[e for e in events if str(e.get("status") or "")=="completed"]
        defending_champion_by_tid={}
        prev_champ_for_event=None
        for e in proper_events:
            defending_champion_by_tid[str(e["id"])]=prev_champ_for_event
            if e.get("champion_player_id"):prev_champ_for_event=str(e.get("champion_player_id") or "")

        def actual_scores(m: dict) -> tuple[int,int]:
            hs,ass=int(m.get("home_score") or 0),int(m.get("away_score") or 0)
            tid=str(m.get("tournament_id") or "")
            fmt=str((event_by.get(tid) or {}).get("format_key") or "")
            if fmt.startswith("double") and str(m.get("stage") or "")=="FINAL":hs=max(0,hs-1)
            return hs,ass

        for e in proper_events:
            tid=str(e["id"]);defending=defending_champion_by_tid.get(tid)
            tmatches=[m for m in matches if str(m.get("tournament_id") or "")==tid]
            tmatches.sort(key=lambda m:(self._event_when_match(m),int(m.get("match_no") or 0)))
            prior_losses=defaultdict(set);elim_wins=defaultdict(int);close_wins=defaultdict(int)
            for m in tmatches:
                home=str(m.get("home_player_id") or "");away=str(m.get("away_player_id") or "")
                if not home or not away:continue
                rh=self._result_for_player(m,home)
                if rh=="D":continue
                winner=home if rh=="W" else away;loser=away if winner==home else home
                stage=str(m.get("stage") or "");when=self._event_when_match(m);no=int(m.get("match_no") or 0)
                hs,ass=actual_scores(m);margin=abs(hs-ass)

                if margin==1:
                    close_wins[winner]+=1
                    progress[winner]["max_close_wins_tournament"]=max(progress[winner]["max_close_wins_tournament"],close_wins[winner])
                    if close_wins[winner]>=3:
                        award(winner,"on_the_edge",when,tid,no,f"3. wygrana jedną bramką w tym turnieju: {m.get('home_name')} {int(m.get('home_score') or 0)}:{int(m.get('away_score') or 0)} {m.get('away_name')}")

                if stage in elimination_stages:
                    elim_wins[winner]+=1
                    progress[winner]["max_elim_wins_tournament"]=max(progress[winner]["max_elim_wins_tournament"],elim_wins[winner])
                    if elim_wins[winner]>=3:
                        award(winner,"executioner",when,tid,no,"3. wygrany mecz eliminacyjny w tym turnieju")
                    if loser in prior_losses[winner]:
                        award(winner,"revenge",when,tid,no,f"Rewanż z {names.get(loser,'rywalem')} zakończony zwycięstwem w meczu eliminacyjnym")

                if stage in {"FINAL","RESET_FINAL"} and m.get("home_penalties") is not None and m.get("away_penalties") is not None:
                    award(winner,"steel_nerves",when,tid,no,f"Finał po karnych {m.get('home_penalties')}:{m.get('away_penalties')}")

                if defending and loser==defending and winner!=defending:
                    award(winner,"champion_hunter",when,tid,no,f"Pokonany obrońca tytułu: {names.get(defending,'?')}")

                prior_losses[loser].add(winner)

        # Tournament achievements require a completed tournament. An unfinished official
        # event keeps its match achievements, but never creates a title/podium badge.
        previous_champ=None
        for e in completed_events:
            tid=str(e["id"]);champ=str(e.get("champion_player_id") or "");when=str(e.get("completed_at") or e.get("created_at") or "")
            participants=set(participants_by_tid.get(tid) or set())
            runner=str(final_runner_by_tid.get(tid) or "")

            # Career arcs are based only on FIFA Nights the player actually entered.
            # A non-final appearance does not reset a streak of lost finals, while a
            # championship does. The return-to-throne drought counts every completed
            # entered tournament after a player's previous title.
            for pid0 in participants:
                if champ and pid0==champ:
                    if had_title[pid0] and title_drought[pid0]>=5:
                        award(pid0,"return_to_throne",when,tid,None,f"Powrót po {title_drought[pid0]} swoich turniejach bez tytułu")
                    progress[pid0]["max_title_drought"]=max(progress[pid0]["max_title_drought"],title_drought[pid0])
                    had_title[pid0]=True;title_drought[pid0]=0
                elif had_title[pid0]:
                    title_drought[pid0]+=1
                    progress[pid0]["max_title_drought"]=max(progress[pid0]["max_title_drought"],title_drought[pid0])
            if champ:
                lost_final_streak[champ]=0
            if runner and runner!=champ:
                lost_final_streak[runner]+=1
                progress[runner]["max_lost_final_streak"]=max(progress[runner]["max_lost_final_streak"],lost_final_streak[runner])
                if lost_final_streak[runner]>=3:
                    award(runner,"eternal_finalist",when,tid,None,"Trzeci przegrany finał bez tytułu pomiędzy")

            if not champ:
                previous_champ=None;continue
            pr=progress[champ];pr["titles"]+=1
            if pr["titles"]==1: award(champ,"first_title",when,tid,None,f"Mistrz FIFA Night #{tournament_no.get(tid,'?')}")
            if pr["titles"]==5: award(champ,"titles_5",when,tid,None,"5. tytuł FIFA Night")
            if previous_champ==champ:
                pr["title_streak"]+=1
            else:
                pr["title_streak"]=1
            pr["max_title_streak"]=max(pr["max_title_streak"],pr["title_streak"])
            if pr["title_streak"]>=2: award(champ,"back_to_back",when,tid,None,"Dwa tytuły z rzędu")
            previous_champ=champ
            team=" ".join(str(team_by.get((tid,champ),"") or "").strip().split())
            version=normalize_game_version(e.get("game_version"));mode=team_mode_by_tid.get(tid,"clubs")
            pr["title_modes"].add(mode)
            if {"clubs","national"}.issubset(pr["title_modes"]):
                award(champ,"double_crown",when,tid,None,"Tytuł klubem i reprezentacją")
            if team:
                nt=self._norm_team_name(team);pr["title_teams"].add(nt);pr["title_team_labels"].setdefault(nt,team)
                if len(pr["title_teams"])>=3:
                    title_team_list=", ".join(pr["title_team_labels"].values())
                    award(champ,"many_colors_champion",when,tid,None,f"Mistrzowskie drużyny: {title_team_list}")
                if mode=="clubs":
                    title_team_counts[champ][nt]+=1
                    pr["max_title_team_count"]=max(pr["max_title_team_count"],title_team_counts[champ][nt])
                    if title_team_counts[champ][nt]>=3:
                        award(champ,"club_legend",when,tid,None,f"3. tytuł klubem {team}")
            if self._is_wildcard_team(team,version,mode):
                award(champ,"wild_one",when,tid,None,f"Tytuł Wild Cardem: {team}")
            own=[m for m in matches if str(m.get("tournament_id"))==tid and champ in (str(m.get("home_player_id") or ""),str(m.get("away_player_id") or ""))]
            if own:
                # Perfect Night means ONLY regulation-time wins. A shoot-out is a
                # draw after 90', and any confirmed goal after minute 90 proves the
                # match went to extra time. For legacy matches without a detailed
                # timeline, we can still reject known shoot-outs but cannot invent
                # an unrecorded extra time.
                perfect=True
                for pm in own:
                    if self._result_for_player(pm,champ)!="W":
                        perfect=False;break
                    if pm.get("home_penalties") is not None or pm.get("away_penalties") is not None:
                        perfect=False;break
                    pevs=detailed_by_match.get((tid,int(pm.get("match_no") or 0)),[])
                    if any(str(x.get("event_type") or "") in {"normal_goal","penalty_goal","own_goal"}
                           and not int(x.get("synthetic_de") or 0) and int(x.get("minute") or 0)>90 for x in pevs):
                        perfect=False;break
                if perfect:
                    award(champ,"perfect_night",when,tid,None,"Mistrzostwo po samych zwycięstwach w regulaminowych 90 minutach")
            if own:
                goals_against=0
                for m in own:
                    ah,aa=actual_scores(m)
                    goals_against += aa if str(m.get("home_player_id") or "")==champ else ah
                if goals_against==0:
                    award(champ,"fortress",when,tid,None,"Tytuł bez straty gola")
            fmt=str(e.get("format_key") or "")
            if fmt.startswith("double") and any(self._result_for_player(m,champ)=="L" for m in own):
                award(champ,"from_the_dead",when,tid,None,"Tytuł po spadku do Losers Bracket")
            if (fmt.startswith("groups") or fmt.startswith("league")) and any(str(m.get("stage") or "") in {"GROUP","LEAGUE"} and self._result_for_player(m,champ)=="L" for m in own):
                award(champ,"rebirth",when,tid,None,"Tytuł mimo wcześniejszej porażki w grupie lub lidze")
            qualifying_last={"groups6":2,"groups6_full":3,"groups7":3,"groups7_sf":2,"groups8_sf":2,"groups8_barrage":3}
            if fmt in qualifying_last:
                grp=group_by.get((tid,champ),"")
                if grp:
                    ids=group_players.get((tid,grp),[])
                    gm=[m for m in matches if str(m.get("tournament_id") or "")==tid and str(m.get("group_name") or "")==grp]
                    ties={pid0:tie_by.get((tid,pid0),0) for pid0 in ids}
                    rows=group_table(ids,gm,ties) if ids else []
                    pos=next((i+1 for i,r in enumerate(rows) if str(r.get("player_id") or "")==champ),None)
                    if pos==qualifying_last[fmt]:
                        award(champ,"last_ticket",when,tid,None,f"Awans z {pos}. miejsca w grupie i tytuł FIFA Night")

        # Historical finance thresholds: simulate balance after each official cash event.
        balances=defaultdict(int)
        for e in ledger:
            when=str(e.get("completed_at") or e.get("created_at") or "");tid=str(e.get("id") or "")
            stake=int(e.get("stake_cents") or 0)
            if stake>0:
                for pid in e.get("cash_player_ids") or []: balances[str(pid)]-=stake
            winner=str(e.get("prize_winner_player_id") or "");prize=int(e.get("prize_cents") or 0)
            if winner and prize>0:balances[winner]+=prize
            touched=set(str(x) for x in (e.get("cash_player_ids") or []))|({winner} if winner else set())
            cash_ids={str(x) for x in (e.get("cash_player_ids") or [])}
            for pid in touched:
                pr=progress[pid];pr["balance_cents"]=balances[pid];pr["max_balance_cents"]=max(pr["max_balance_cents"],balances[pid]);pr["min_balance_cents"]=min(pr["min_balance_cents"],balances[pid])
                event_net=(-stake if pid in cash_ids else 0)+(prize if pid==winner else 0)
                pr["max_event_net_cents"]=max(pr["max_event_net_cents"],event_net)
                if str(e.get("format_key") or "")!="duel1v1" and event_net>=20000:
                    award(pid,"big_jump",when,tid,None,f"{event_net/100:.2f} zł netto w jednym turnieju")
                if balances[pid]>=25000:award(pid,"shark",when,tid,None,f"Bilans osiągnął {balances[pid]/100:.2f} zł")
                if balances[pid]<=-25000:award(pid,"sponsor",when,tid,None,f"Bilans spadł do {balances[pid]/100:.2f} zł")

        # Include every player with official history, even if no badge yet.
        participant_ids=set()
        for m in matches:
            participant_ids|={str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")}
        played_ids=set(participant_ids)
        participant_ids|={str(r.get("player_id") or "") for r in tps}
        participant_ids.discard("")
        out=[]
        cat_by={x["key"]:x for x in catalog}
        for pid in sorted(participant_ids,key=lambda x:names.get(x,"?").casefold()):
            pr=progress[pid];earned=[];locked=[]
            for c in catalog:
                if c["key"] in unlocked[pid]: earned.append({**c,**unlocked[pid][c["key"]]})
                else:
                    k=c["key"]
                    if k=="first_blood":pg=f"{pr['wins']}/1 zwycięstwo"
                    elif k=="first_title":pg=f"{pr['titles']}/1 tytuł"
                    elif k=="wins_10":pg=f"{min(pr['wins'],10)}/10 zwycięstw"
                    elif k=="wins_50":pg=f"{min(pr['wins'],50)}/50 zwycięstw"
                    elif k=="matches_100":pg=f"{min(pr['matches'],100)}/100 meczów"
                    elif k=="goals_100":pg=f"{min(pr['goals'],100)}/100 goli"
                    elif k=="titles_5":pg=f"{min(pr['titles'],5)}/5 tytułów"
                    elif k=="on_fire":pg=f"najlepsza seria: {pr['max_win_streak']}/5"
                    elif k=="unstoppable":pg=f"najlepsza seria: {pr['max_win_streak']}/10"
                    elif k=="wall":pg=f"najlepsza seria czystych kont: {pr['max_clean_streak']}/3"
                    elif k=="massacre":pg=f"największa przewaga: {pr['max_margin']}/5"
                    elif k=="thriller":pg="czeka na thriller"
                    elif k=="ice_cold":pg=f"wygrane karne: {pr['pen_wins']}"
                    elif k=="many_clubs":pg=f"{min(len(pr['win_teams']),5)}/5 drużyn"
                    elif k=="wild_one":pg="czeka na tytuł Wild Cardem"
                    elif k=="perfect_night":pg="czeka na mistrzostwo po samych wygranych w 90 minutach"
                    elif k=="unkillable":pg=f"największa odrobiona strata: {pr['max_comeback_deficit']}/3"
                    elif k=="ten_men":pg="czeka na zwycięstwo mimo czerwonej kartki"
                    elif k=="penalty_executioner":pg=f"{min(pr['penalty_goals'],10)}/10 goli z karnych"
                    elif k=="after_hours":pg="czeka na zwycięskiego gola w dogrywce"
                    elif k=="hat_trick_express":pg="czeka na hat-trick w maks. 15 minut"
                    elif k=="butcher":pg=f"{min(pr['discipline_points'],25)}/25 pkt dyscyplinarnych"
                    elif k=="joker":pg="czeka na zwycięskiego gola zmiennika"
                    elif k=="from_the_dead":pg="czeka na mistrzowski powrót z LB"
                    elif k=="shark":pg=f"bilans: {pr['balance_cents']/100:.2f} zł / +250 zł"
                    elif k=="sponsor":pg=f"bilans: {pr['balance_cents']/100:.2f} zł / -250 zł"
                    elif k=="back_to_back":pg=f"najlepsza seria tytułów: {pr['max_title_streak']}/2"
                    elif k=="steel_nerves":pg="czeka na wygrany finał po karnych"
                    elif k=="executioner":pg=f"najlepiej w turnieju: {pr['max_elim_wins_tournament']}/3 meczów eliminacyjnych"
                    elif k=="revenge":pg="czeka na zwycięski rewanż w meczu eliminacyjnym"
                    elif k=="fortress":pg="czeka na tytuł bez straty gola"
                    elif k=="on_the_edge":pg=f"najlepiej w turnieju: {pr['max_close_wins_tournament']}/3 wygranych jedną bramką"
                    elif k=="champion_hunter":pg="czeka na pokonanie obrońcy tytułu"
                    elif k=="last_ticket":pg="czeka na mistrzostwo po awansie z ostatniego premiowanego miejsca"
                    elif k=="rebirth":pg="czeka na tytuł mimo porażki w grupie lub lidze"
                    elif k=="full_control":pg="czeka na mecz pod pełną kontrolą"
                    elif k=="century_heist":pg="czeka na wielką kradzież wyniku"
                    elif k=="siege":pg=f"rekord: {pr['max_summary_shots']} strzałów • xG {pr['max_summary_xg']:.2f}"
                    elif k=="missed_penalty_win":pg="czeka na zwycięstwo mimo pudła z karnego"
                    elif k=="own_goal_recovery":pg="czeka na zwycięstwo mimo własnego samobója"
                    elif k=="eternal_finalist":pg=f"najlepsza seria przegranych finałów: {pr['max_lost_final_streak']}/3"
                    elif k=="nemesis_h2h":pg=f"najlepsza seria H2H: {pr['max_h2h_win_streak']}/5"
                    elif k=="curse_breaker":pg="czeka na serię 3 porażek i 3 zwycięstw z tym samym rywalem"
                    elif k=="conquer_everyone":pg=f"pokonani kwalifikujący się rywale: {pr['h2h_beaten_qualified']}/{max(pr['h2h_qualified_count'],4)}"
                    elif k=="double_crown":pg=f"kluby: {'✓' if 'clubs' in pr['title_modes'] else '—'} • reprezentacje: {'✓' if 'national' in pr['title_modes'] else '—'}"
                    elif k=="many_colors_champion":
                        _teams=", ".join(pr["title_team_labels"].values())
                        pg=f"{min(len(pr['title_teams']),3)}/3 mistrzowskich drużyn"+(f" • {_teams}" if _teams else "")
                    elif k=="big_jump":pg=f"najlepszy turniej: {pr['max_event_net_cents']/100:.2f} zł netto / +200 zł"
                    elif k=="return_to_throne":pg=f"najdłuższa przerwa po tytule: {pr['max_title_drought']}/5 turniejów"
                    elif k=="club_legend":pg=f"najwięcej tytułów jednym klubem: {pr['max_title_team_count']}/3"
                    elif k=="one_man_army":
                        _solo=int(pr["max_one_man_army_goals"] or 0)
                        pg=(f"najlepiej: {_solo}/3 gole — wszystkie jednego strzelca" if _solo else "brak jeszcze wygranego meczu z golami tylko jednego strzelca")
                    elif k=="gas_to_floor":pg=f"najlepsza seria: {pr['max_three_goal_streak']}/5 meczów z 3+ golami"
                    elif k=="five_pack":pg=f"rekord jednego piłkarza: {pr['max_footballer_goals_match']}/5 goli"
                    elif k=="miss_to_hero":pg="czeka na bohatera po niewykorzystanym karnym"
                    else:pg="—"
                    locked.append({**c,"progress":pg})
            earned.sort(key=lambda x:(x.get("earned_at") or "",list(cat_by).index(x["key"])))
            out.append({"player_id":pid,"name":names.get(pid,"?"),"unlocked":earned,"locked":locked,"count":len(earned),"total":len(catalog),"has_profile":pid in played_ids})
        return {"catalog":catalog,"players":out}

    @staticmethod
    def badge_collection_stats(center: dict) -> dict:
        """All-time rarity and shared ranks for the official badge population.

        Use the same replay as the existing badge center, including zero-badge players;
        no separate persistent counters and no new achievement rules.
        """
        catalog=center.get("catalog") or []
        players=center.get("players") or []
        total=len(catalog);population=len(players)
        owners=defaultdict(int)
        for p in players:
            for key in {str(x["key"]) for x in (p.get("unlocked") or [])}:owners[key]+=1
        rarity={c["key"]:{"owners":owners[c["key"]],"players":population,
                "pct":round(100*owners[c["key"]]/population,1) if population else None} for c in catalog}
        rows=[];previous=None;rank=0
        for i,p in enumerate(sorted(players,key=lambda p:(-int(p.get("count") or 0),str(p.get("name") or "").casefold(),str(p.get("player_id") or ""))),1):
            count=int(p.get("count") or 0)
            if count!=previous:rank=i;previous=count
            rows.append({"player_id":p["player_id"],"name":p["name"],"count":count,"total":total,"rank":rank,"has_profile":p.get("has_profile",True)})
        return {"ranking":rows,"rarity":rarity,"player_count":population,"badge_total":total}

    def achievements_unlocked_in_tournament(self, tid: str) -> list[dict]:
        data=self.achievement_center();out=[]
        for p in data.get("players",[]):
            for a in p.get("unlocked",[]):
                if str(a.get("tournament_id") or "")==str(tid):out.append({"player_id":p["player_id"],"player_name":p["name"],**a})
        return out

    def _goal_milestone_resolutions_conn(self, conn) -> dict:
        raw=self._setting_get_conn(conn,"flex_global_goal_milestone_scorers")
        try:return json.loads(raw) if raw else {}
        except Exception:return {}

    def set_goal_milestone_scorer(self, milestone_key: str, scorer_name: str, player_id: str | None = None, player_name: str | None = None) -> None:
        key=str(milestone_key or "").strip();scorer=" ".join(str(scorer_name or "").strip().split())
        if not key or not scorer:raise ValueError("Wybierz lub wpisz strzelca jubileuszowego gola.")
        with self.connect() as conn:
            data=self._goal_milestone_resolutions_conn(conn)
            data[key]={"scorer_name":scorer,"player_id":str(player_id or ""),"player_name":str(player_name or ""),"resolved_at":now_iso()}
            self._setting_set_conn(conn,"flex_global_goal_milestone_scorers",json.dumps(data,ensure_ascii=False))

    def global_milestones(self) -> dict:
        """Historical FIFA Night milestones plus the next counters.

        Match/goal/win counters include all official matches, including 1v1. Tournament
        numbers count only real tournaments. Goal-scorer identity is admin-resolved because
        match_scorers stores totals, not chronological goal order inside a match.
        """
        with self.connect() as conn:
            matches=self._official_matches_conn(conn)
            events_all=self._fetchall(conn,"""SELECT t.id,t.status,t.champion_player_id,t.completed_at,t.created_at,t.game_version,fm.format_key
                FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0
                ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""")
            tps=self._fetchall(conn,"""SELECT tp.tournament_id,tp.player_id,tp.team,p.name
                FROM tournament_players tp JOIN players p ON p.id=tp.player_id
                JOIN tournaments t ON t.id=tp.tournament_id WHERE t.status IN ('completed','abandoned') AND t.is_test=0""")
            scorer_rows=self._fetchall(conn,"""SELECT ms.tournament_id,ms.match_no,ms.side,ms.scorer_name,ms.goals
                FROM match_scorers ms JOIN tournaments t ON t.id=ms.tournament_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0 ORDER BY ms.tournament_id,ms.match_no,ms.side,ms.scorer_name""")
            detailed_goal_rows=self._fetchall(conn,"""SELECT me.*
                FROM match_events me JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0
                  AND me.event_type IN ('normal_goal','penalty_goal','own_goal')
                  AND COALESCE(me.synthetic_de,0)=0
                ORDER BY me.tournament_id,me.match_no,me.event_order,me.id""")
            detailed_event_rows=self._fetchall(conn,"""SELECT me.*
                FROM match_events me JOIN tournaments t ON t.id=me.tournament_id
                WHERE t.status IN ('completed','abandoned') AND t.is_test=0
                  AND me.event_type IN ('penalty_goal','penalty_miss','own_goal','yellow_card','red_card','normal_goal')
                ORDER BY me.tournament_id,me.match_no,me.event_order,me.id""")
            resolutions=self._goal_milestone_resolutions_conn(conn)
        names={str(r["player_id"]):str(r["name"]) for r in tps};team_by={(str(r["tournament_id"]),str(r["player_id"])):str(r.get("team") or "") for r in tps}
        tournaments=[e for e in events_all if str(e.get("format_key"))!="duel1v1"]
        event_fmt={str(e["id"]):str(e.get("format_key") or "") for e in events_all}
        tournament_no={str(e["id"]):i+1 for i,e in enumerate(tournaments)}
        def actual_score_pair(m):
            bonus=1 if event_fmt.get(str(m.get("tournament_id") or ""),"").startswith("double") and str(m.get("stage") or "")=="FINAL" else 0
            return max(0,int(m.get("home_score") or 0)-bonus),int(m.get("away_score") or 0)
        def actual_goals_in_match(m):
            hs,ass=actual_score_pair(m);return hs+ass
        match_by={(str(m["tournament_id"]),int(m["match_no"])):m for m in matches}
        scorer_by=defaultdict(list)
        for r in scorer_rows:scorer_by[(str(r["tournament_id"]),int(r["match_no"]))].append(r)
        detailed_goals_by=defaultdict(list)
        for r in detailed_goal_rows:detailed_goals_by[(str(r["tournament_id"]),int(r["match_no"]))].append(r)
        detailed_event_rows=self._events_with_derived_second_yellow_reds(detailed_event_rows)
        detailed_events_by=defaultdict(list)
        for r in detailed_event_rows:detailed_events_by[(str(r["tournament_id"]),int(r["match_no"]))].append(r)
        timeline=[];pending=[]
        def add(key,icon,title,when="",tid=None,match_no=None,detail="",kind="other",order=0,extra=None):
            timeline.append({"key":key,"icon":icon,"title":title,"earned_at":str(when or ""),"tournament_id":str(tid) if tid else None,
                             "tournament_no":tournament_no.get(str(tid)) if tid else None,"match_no":int(match_no) if match_no is not None else None,
                             "detail":str(detail or ""),"kind":kind,"order":order,**(extra or {})})
        def mdetail(m):
            score=f"{m.get('home_name')} {int(m.get('home_score') or 0)}:{int(m.get('away_score') or 0)} {m.get('away_name')}"
            if m.get("home_penalties") is not None:score+=f" (k. {m.get('home_penalties')}:{m.get('away_penalties')})"
            return score

        # First-time history moments that do not depend on a threshold series.
        if matches:
            m=matches[0];add("first_match","🌟","Pierwszy oficjalny mecz FIFA Night",self._event_when_match(m),m["tournament_id"],m["match_no"],mdetail(m),"first",1)
        first_champion_event=next((e for e in tournaments if str(e.get("status") or "")=="completed" and e.get("champion_player_id")),None)
        if first_champion_event:
            e=first_champion_event;champ=str(e.get("champion_player_id") or "");add("first_champion","🏆","Pierwszy mistrz FIFA Night",e.get("completed_at") or e.get("created_at"),e["id"],None,names.get(champ,"?"),"first",2)
        first_pen=next((m for m in matches if m.get("home_penalties") is not None and m.get("away_penalties") is not None),None)
        if first_pen:add("first_penalties","🥅","Pierwsze karne",self._event_when_match(first_pen),first_pen["tournament_id"],first_pen["match_no"],mdetail(first_pen),"first",3)
        first_cs=next((m for m in matches if 0 in actual_score_pair(m)),None)
        if first_cs:
            holders=[];fhs,fas=actual_score_pair(first_cs)
            if fas==0:holders.append(str(first_cs.get("home_name") or "?"))
            if fhs==0:holders.append(str(first_cs.get("away_name") or "?"))
            add("first_clean_sheet","🧱","Pierwsze czyste konto",self._event_when_match(first_cs),first_cs["tournament_id"],first_cs["match_no"],f"{', '.join(holders)} • {mdetail(first_cs)}","first",4)
        first_ten=next((m for m in matches if actual_goals_in_match(m)>=10),None)
        if first_ten:add("first_10_goals_match","🔥","Pierwszy mecz z 10+ golami",self._event_when_match(first_ten),first_ten["tournament_id"],first_ten["match_no"],mdetail(first_ten),"first",5)
        first_mass=next((m for m in matches if abs(actual_score_pair(m)[0]-actual_score_pair(m)[1])>=5),None)
        if first_mass:add("first_big_win","💥","Pierwsze zwycięstwo różnicą 5+",self._event_when_match(first_mass),first_mass["tournament_id"],first_mass["match_no"],mdetail(first_mass),"first",6)
        first_de=next((e for e in tournaments if str(e.get("format_key") or "").startswith("double")),None)
        if first_de:
            champ=str(first_de.get("champion_player_id") or "")
            de_detail=(f"Mistrz: {names.get(champ,'?')}" if champ else "Turniej zakończony jako niedokończony")
            add("first_de","⚔️","Pierwszy Double Elimination",first_de.get("completed_at") or first_de.get("created_at"),first_de["id"],None,de_detail,"first",7)

        # First champion of newer tournament families. Double Elimination already
        # has the historical `first_de` milestone above, so only Swiss and KO need
        # dedicated champion milestones here. Count only completed official events
        # with a real champion; an abandoned event must never qualify.
        def first_format_champion(predicate):
            return next((
                e for e in tournaments
                if str(e.get("status") or "") == "completed"
                and e.get("champion_player_id")
                and predicate(str(e.get("format_key") or ""))
            ), None)

        format_champions=(
            ("first_swiss_champion","🔀","Pierwszy mistrz Swiss",lambda f:f.startswith("swiss"),11),
            ("first_ko_champion","🥊","Pierwszy mistrz KO",lambda f:f.startswith("knockout"),12),
        )
        for key,icon,title,predicate,order in format_champions:
            e=first_format_champion(predicate)
            if not e:
                continue
            champ=str(e.get("champion_player_id") or "")
            add(key,icon,title,e.get("completed_at") or e.get("created_at"),e["id"],None,f"Mistrz: {names.get(champ,'?')}","first",order)

        first_duel=next((e for e in events_all if str(e.get("format_key"))=="duel1v1"),None)
        if first_duel:
            dm=next((m for m in matches if str(m.get("tournament_id"))==str(first_duel["id"])),None)
            add("first_duel","🥊","Pierwszy oficjalny 1 vs 1",first_duel.get("completed_at") or first_duel.get("created_at"),first_duel["id"],dm.get("match_no") if dm else None,mdetail(dm) if dm else "","first",8)
        first_wc=None
        for e in tournaments:
            tid=str(e["id"]);champ=str(e.get("champion_player_id") or "");team=" ".join(str(team_by.get((tid,champ),"") or "").strip().split())
            if champ and self._is_wildcard_team(team,normalize_game_version(e.get("game_version"))):first_wc=(e,champ,team);break
        if first_wc:
            e,champ,team=first_wc;add("first_wc_champion","🎲","Pierwszy mistrz Wild Cardem",e.get("completed_at") or e.get("created_at"),e["id"],None,f"{names.get(champ,'?')} • {team}","first",9)

        # Match number milestones.
        for idx,m in enumerate(matches,1):
            if idx==50 or (idx>=100 and idx%100==0):add(f"match_{idx}","💎",f"{idx}. mecz FIFA Night",self._event_when_match(m),m["tournament_id"],m["match_no"],mdetail(m),"match",idx)

        # Global goals. New scanned matches can resolve the exact jubilee goal
        # automatically from chronological match_events; older matches keep the
        # existing manual-resolution fallback.
        cumulative=0
        max_goal_total=sum(actual_goals_in_match(m) for m in matches)
        goal_thresholds=(1,50,*tuple(range(100,((max_goal_total//100)+1)*100+1,100)))
        for m in matches:
            match_goal_count=actual_goals_in_match(m)
            before=cumulative;cumulative+=match_goal_count
            crossed=[x for x in goal_thresholds if before<x<=cumulative]
            if not crossed:continue
            detailed=detailed_goals_by.get((str(m["tournament_id"]),int(m["match_no"])),[])
            detailed_complete=(len(detailed)==match_goal_count)
            for th in crossed:
                key="first_goal" if th==1 else f"goal_{th}";title="Pierwszy gol FIFA Night" if th==1 else f"{th}. gol FIFA Night"
                auto_event=None
                if detailed_complete:
                    pos=int(th-before)-1
                    if 0<=pos<len(detailed):auto_event=detailed[pos]
                resolution=resolutions.get(key) or {}
                scorer=str(resolution.get("scorer_name") or "");owner=str(resolution.get("player_name") or "")
                auto_resolution={}
                if auto_event:
                    et=str(auto_event.get("event_type") or "")
                    credited_pid=str(auto_event.get("credited_player_id") or "")
                    credited_name=names.get(credited_pid,"")
                    footballer=str(auto_event.get("footballer_name") or "").strip()
                    minute_label=str(auto_event.get("minute_label") or "").strip()
                    minute_suffix=f" ({minute_label}')" if minute_label else ""
                    if et=="own_goal":
                        scorer=""
                        own_by=footballer or "?"
                        event_detail=f"samobój: {own_by}{f' • gol dla {credited_name}' if credited_name else ''}{minute_suffix}"
                        auto_resolution={"auto":True,"event_type":"own_goal","own_goal_by":own_by,"player_id":credited_pid,"player_name":credited_name}
                    else:
                        scorer=footballer
                        owner=credited_name
                        pen=" (karny)" if et=="penalty_goal" else ""
                        event_detail=f"strzelec: {scorer}{pen}{f' dla {owner}' if owner else ''}{minute_suffix}"
                        auto_resolution={"auto":True,"event_type":et,"scorer_name":scorer,"player_id":credited_pid,"player_name":owner}
                    detail=mdetail(m)+f" • {event_detail}"
                else:
                    scorer_txt=(f"{scorer} dla {owner}" if scorer and owner else scorer)
                    detail=mdetail(m)+(f" • strzelec: {scorer_txt}" if scorer else " • strzelec do wskazania")
                candidates=[]
                for sr in scorer_by.get((str(m["tournament_id"]),int(m["match_no"])),[]):
                    side=str(sr.get("side") or "");pid=str(m.get("home_player_id") if side=="home" else m.get("away_player_id") or "")
                    pname=str(m.get("home_name") if side=="home" else m.get("away_name") or "?")
                    team=str(m.get("home_team") if side=="home" else m.get("away_team") or "")
                    candidates.append({"scorer_name":str(sr.get("scorer_name") or ""),"goals":int(sr.get("goals") or 0),"player_id":pid,"player_name":pname,"team":team})
                effective_resolution=auto_resolution or resolution
                extra={"threshold":th,"scorer_resolution":effective_resolution,"scorer_candidates":candidates,"auto_resolved":bool(auto_event)}
                add(key,"⚽",title,self._event_when_match(m),m["tournament_id"],m["match_no"],detail,"goal",th,extra)
                if not auto_event and not scorer:
                    pending.append({"key":key,"title":title,"threshold":th,"match":m,"detail":mdetail(m),"candidates":candidates})

        # Tournament number milestones.
        for idx,e in enumerate(tournaments,1):
            if idx in (10,25,50,100):
                champ=str(e.get("champion_player_id") or "")
                detail=(f"Mistrz: {names.get(champ,'?')}" if champ else "Turniej zakończony jako niedokończony")
                add(f"tournament_{idx}","🏆",f"{idx}. FIFA Night",e.get("completed_at") or e.get("created_at"),e["id"],None,detail,"tournament",idx)

        # Global match wins (not player win badges). Draws do not advance this counter.
        wins=0
        for m in matches:
            if self._result_for_player(m,str(m.get("home_player_id") or ""))=="D":continue
            wins+=1
            if wins==50 or (wins>=100 and wins%100==0):
                winner=str(m.get("winner_player_id") or (m.get("home_player_id") if int(m.get("home_score") or 0)>int(m.get("away_score") or 0) else m.get("away_player_id")) or "")
                add(f"win_{wins}","🥇",f"{wins}. zwycięstwo w historii FIFA Night",self._event_when_match(m),m["tournament_id"],m["match_no"],f"{names.get(winner,m.get('home_name') if winner==m.get('home_player_id') else m.get('away_name'))} • {mdetail(m)}","win",wins)

        # Penalty shootouts.
        pen_count=0
        for m in matches:
            if m.get("home_penalties") is None or m.get("away_penalties") is None:continue
            pen_count+=1
            if pen_count in (10,25,50):add(f"penalties_{pen_count}","🥅",f"{pen_count}. seria rzutów karnych",self._event_when_match(m),m["tournament_id"],m["match_no"],mdetail(m),"penalties",pen_count)

        # Clean sheets. A 0:0 creates two clean sheets in the same match.
        cs_count=0
        for m in matches:
            holders=[];mhs,mas=actual_score_pair(m)
            if mas==0:holders.append((str(m.get("home_player_id") or ""),str(m.get("home_name") or "?")))
            if mhs==0:holders.append((str(m.get("away_player_id") or ""),str(m.get("away_name") or "?")))
            for pid,pname in holders:
                cs_count+=1
                if cs_count%25==0:add(f"clean_sheet_{cs_count}","🧱",f"{cs_count}. czyste konto w historii",self._event_when_match(m),m["tournament_id"],m["match_no"],f"{pname} • {mdetail(m)}","clean_sheet",cs_count)

        # Hat-tricks from entered scorer rows.
        hat_events=[]
        for sr in scorer_rows:
            if int(sr.get("goals") or 0)<3:continue
            m=match_by.get((str(sr["tournament_id"]),int(sr["match_no"])))
            if not m:continue
            side=str(sr.get("side") or "");pname=str(m.get("home_name") if side=="home" else m.get("away_name") or "?")
            hat_events.append((self._event_when_match(m),str(sr["tournament_id"]),int(sr["match_no"]),str(sr.get("scorer_name") or "?"),pname,m))
        hat_events.sort(key=lambda x:(x[0],x[1],x[2],x[3].casefold()))
        if hat_events:
            when,tid,no,scorer,pname,m=hat_events[0];add("first_hattrick","🎩","Pierwszy hat-trick",when,tid,no,f"{scorer} dla {pname} • {mdetail(m)}","first",10)
        for idx,item in enumerate(hat_events,1):
            if idx%25==0:
                when,tid,no,scorer,pname,m=item;add(f"hattrick_{idx}","🎩",f"{idx}. hat-trick w historii",when,tid,no,f"{scorer} dla {pname} • {mdetail(m)}","hattrick",idx)

        # New-era global event milestones. These counters begin when detailed EA FC
        # event tracking was introduced, so titles explicitly say "zarejestrowany".
        # Penalty shoot-outs are not stored in match_events and therefore never count here.
        event_specs={
            "penalties_awarded":{
                "thresholds":(25,50,100,200),"icon":"🎯","kind":"match_penalty",
                "title":lambda n:f"{n}. zarejestrowany rzut karny w meczu",
                "match":lambda e: str(e.get("event_type") or "") in {"penalty_goal","penalty_miss"},
            },
            "own_goals":{
                "thresholds":(1,10,25,50,100),"icon":"↩️","kind":"own_goal",
                "title":lambda n:"Pierwszy zarejestrowany samobój" if n==1 else f"{n}. zarejestrowany samobój",
                "match":lambda e: str(e.get("event_type") or "")=="own_goal" and not int(e.get("synthetic_de") or 0),
            },
            "yellow_cards":{
                "thresholds":(25,50,100,250),"icon":"🟨","kind":"yellow_card",
                "title":lambda n:f"{n}. zarejestrowana żółta kartka",
                "match":lambda e: str(e.get("event_type") or "")=="yellow_card",
            },
            "red_cards":{
                "thresholds":(1,5,10,25,50),"icon":"🟥","kind":"red_card",
                "title":lambda n:"Pierwsza zarejestrowana czerwona kartka" if n==1 else f"{n}. zarejestrowana czerwona kartka",
                "match":lambda e: str(e.get("event_type") or "")=="red_card",
            },
            "extra_time_goals":{
                "thresholds":(1,25,50,100,200),"icon":"➕","kind":"extra_time_goal",
                "title":lambda n:"Pierwszy zarejestrowany gol w dogrywce" if n==1 else f"{n}. zarejestrowany gol w dogrywce",
                "match":lambda e: str(e.get("event_type") or "") in {"normal_goal","penalty_goal","own_goal"}
                                  and not int(e.get("synthetic_de") or 0) and int(e.get("minute") or 0)>90,
            },
        }
        event_counts={k:0 for k in event_specs}
        for m in matches:
            key=(str(m["tournament_id"]),int(m["match_no"]))
            for e in detailed_events_by.get(key,[]):
                et=str(e.get("event_type") or "")
                footballer=str(e.get("footballer_name") or "").strip()
                minute_label=str(e.get("minute_label") or "").strip()
                minute_suffix=f" ({minute_label}')" if minute_label else ""
                actor_pid=str(e.get("actor_player_id") or "")
                credited_pid=str(e.get("credited_player_id") or "")
                actor_name=names.get(actor_pid,"")
                credited_name=names.get(credited_pid,"")
                for stat_key,spec in event_specs.items():
                    if not spec["match"](e):continue
                    event_counts[stat_key]+=1
                    n=event_counts[stat_key]
                    if n not in spec["thresholds"]:continue
                    if et=="own_goal":
                        who=footballer or "?"
                        ev_detail=f"samobój: {who}{f' • gol dla {credited_name}' if credited_name else ''}{minute_suffix}"
                    elif et=="penalty_miss":
                        ev_detail=f"niewykorzystany karny: {footballer or '?'}{f' • {actor_name}' if actor_name else ''}{minute_suffix}"
                    elif et=="penalty_goal":
                        ev_detail=f"karny: {footballer or '?'}{f' • {credited_name or actor_name}' if (credited_name or actor_name) else ''}{minute_suffix}"
                    elif et in {"yellow_card","red_card"}:
                        ev_detail=f"{footballer or '?'}{f' • {actor_name}' if actor_name else ''}{minute_suffix}"
                    else:
                        ev_detail=f"{footballer or '?'}{f' • {credited_name}' if credited_name else ''}{minute_suffix}"
                    add(f"{stat_key}_{n}",spec["icon"],spec["title"](n),self._event_when_match(m),m["tournament_id"],m["match_no"],
                        f"{mdetail(m)} • {ev_detail}",spec["kind"],n)

        timeline.sort(key=lambda x:(x.get("earned_at") or "",x.get("order") or 0,x.get("title") or ""))

        def next_target(current, thresholds):
            return next((x for x in thresholds if current<x),None)
        def next_50_then_100(current):
            if current<50:return 50
            if current<100:return 100
            return ((current//100)+1)*100
        def next_25(current):
            return ((current//25)+1)*25
        total_goals=sum(actual_goals_in_match(m) for m in matches)
        total_wins=sum(1 for m in matches if self._result_for_player(m,str(m.get("home_player_id") or ""))!="D")
        total_pens=sum(1 for m in matches if m.get("home_penalties") is not None and m.get("away_penalties") is not None)
        total_cs=sum((1 if actual_score_pair(m)[1]==0 else 0)+(1 if actual_score_pair(m)[0]==0 else 0) for m in matches)
        total_hats=len(hat_events)
        counters=[
            ("Mecze",len(matches),next_50_then_100(len(matches))),
            ("Gole",total_goals,next_50_then_100(total_goals)),
            ("FIFA Night",len(tournaments),next_target(len(tournaments),(10,25,50,100))),
            ("Zwycięstwa",total_wins,next_50_then_100(total_wins)),
            ("Serie karnych",total_pens,next_target(total_pens,(10,25,50,100))),
            ("Czyste konta",total_cs,next_25(total_cs)),
            ("Hat-tricki",total_hats,next_25(total_hats)),
            ("Karne w meczu",event_counts["penalties_awarded"],next_target(event_counts["penalties_awarded"],(25,50,100,200))),
            ("Samobóje",event_counts["own_goals"],next_target(event_counts["own_goals"],(1,10,25,50,100))),
            ("Żółte kartki",event_counts["yellow_cards"],next_target(event_counts["yellow_cards"],(25,50,100,250))),
            ("Czerwone kartki",event_counts["red_cards"],next_target(event_counts["red_cards"],(1,5,10,25,50))),
            ("Gole w dogrywce",event_counts["extra_time_goals"],next_target(event_counts["extra_time_goals"],(1,25,50,100,200))),
        ]
        next_rows=[{"name":n,"current":cur,"target":target,"left":max(0,target-cur) if target else 0} for n,cur,target in counters if target]
        return {"timeline":timeline,"pending_goal_scorers":pending,"next":next_rows,"totals":{
            "matches":len(matches),"goals":total_goals,"tournaments":len(tournaments),"wins":total_wins,
            "penalties":total_pens,"clean_sheets":total_cs,"hattricks":total_hats,
            **event_counts,
        }}

    def milestones_in_tournament(self, tid: str) -> list[dict]:
        return [x for x in self.global_milestones().get("timeline",[]) if str(x.get("tournament_id") or "")==str(tid)]

    def upcoming_global_match_milestone(self) -> dict | None:
        """Milestone badge for the next official match, including matches already played in an active event."""
        with self.connect() as conn:
            row=self._fetchone(conn,"""SELECT COUNT(*) AS n FROM matches m JOIN tournaments t ON t.id=m.tournament_id
                WHERE t.is_test=0 AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'""")
        no=int((row or {}).get("n") or 0)+1
        if no==50 or (no>=100 and no%100==0):return {"number":no,"title":f"{no}. OFICJALNY MECZ FIFA NIGHT"}
        return None

    def live_global_milestone_alerts(self, tid: str | None = None) -> list[dict]:
        """Near-term global milestone alerts for the live controller/TV.

        Includes official matches already played in the currently active tournament.
        Test tournaments are ignored and the technical +1 in a Double Elimination
        final is excluded from the global goal counter.
        """
        with self.connect() as conn:
            matches=self._fetchall(conn,"""
                SELECT m.home_score,m.away_score,m.stage,fm.format_key,t.completed_at,t.created_at,m.played_at
                FROM matches m
                JOIN tournaments t ON t.id=m.tournament_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=m.tournament_id
                WHERE t.is_test=0 AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'
                ORDER BY COALESCE(m.played_at,t.completed_at,t.created_at),m.tournament_id,m.match_no
            """)
            tournament_rows=self._fetchall(conn,"""
                SELECT t.id,t.status,t.created_at,fm.format_key
                FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.is_test=0 AND fm.format_key<>'duel1v1'
                ORDER BY t.created_at,t.id
            """)
        def actual_goals(m):
            hs=int(m.get("home_score") or 0);ass=int(m.get("away_score") or 0)
            if str(m.get("format_key") or "").startswith("double") and str(m.get("stage") or "")=="FINAL":
                hs=max(0,hs-1)
            return hs+ass
        total_matches=len(matches)
        total_goals=sum(actual_goals(m) for m in matches)

        def next_50_then_100(cur:int) -> int:
            if cur<50:return 50
            if cur<100:return 100
            return ((cur//100)+1)*100

        alerts=[]
        mt=next_50_then_100(total_matches);mleft=mt-total_matches
        if 1<=mleft<=2:
            alerts.append({
                "kind":"match","target":mt,"left":mleft,
                "title":f"{mt}. oficjalny mecz FIFA Night",
                "message":f"Ten mecz będzie {mt}. oficjalnym meczem FIFA Night." if mleft==1 else f"Następny mecz po obecnym będzie {mt}. oficjalnym meczem FIFA Night.",
                "icon":"💎",
            })
        gt=next_50_then_100(total_goals);gleft=gt-total_goals
        if 1<=gleft<=5:
            alerts.append({
                "kind":"goal","target":gt,"left":gleft,
                "title":f"{gt}. gol FIFA Night",
                "message":f"Następny gol będzie {gt}. golem w historii FIFA Night." if gleft==1 else f"Do {gt}. gola w historii FIFA Night zostało {gleft}.",
                "icon":"⚽",
            })

        if tid:
            tids=[str(r.get("id") or "") for r in tournament_rows]
            if str(tid) in tids:
                no=tids.index(str(tid))+1
                if no in (10,25,50,100):
                    alerts.insert(0,{
                        "kind":"tournament","target":no,"left":0,
                        "title":f"{no}. FIFA Night",
                        "message":f"To jest jubileuszowy {no}. turniej FIFA Night.",
                        "icon":"🏆",
                    })
        return alerts

    def _award_selections_conn(self, conn, year: int) -> dict:
        token=self._award_scope_token_conn(conn,year)
        key=f"flex_award_selections_{token}"
        raw=self._setting_get_conn(conn,key)
        if raw is None:
            self._migrate_legacy_awards_scope_conn(conn,year,"selections",key)
            raw=self._setting_get_conn(conn,key)
        try:return json.loads(raw) if raw else {}
        except Exception:return {}

    def award_selections(self, year: int) -> dict:
        with self.connect() as conn:
            return self._award_selections_conn(conn,year)

    def save_award_selection_pool(self, year: int, season_no: int, choices: dict, expected: dict) -> int:
        """Apply one organizer pool atomically; do not touch any other categories.

        None means an explicit empty/reset choice. Unchanged choices retain their
        timestamps. Reject a stale season or changed selections rather than
        overwriting another organizer's choices.
        """
        if int(year) != datetime.now(timezone.utc).year:
            raise ValueError("Zmienił się rok. Odśwież Awards przed zapisem.")
        if not choices or set(choices) != set(expected) or not any(
            set(choices).issubset(keys) for _, _, keys in AWARD_PRIORITY_GROUPS
        ):
            raise ValueError("Nieprawidłowa pula laureatów.")
        for choice in choices.values():
            if choice is not None and (not isinstance(choice,dict) or not str(choice.get("id") or "").strip() or not str(choice.get("name") or "").strip()):
                raise ValueError("Nieprawidłowy kandydat.")
        with self.connect() as conn:
            if self.is_postgres:
                self._current_awards_season_conn(conn)
                self._fetchone(conn,"SELECT value FROM app_settings WHERE key=? FOR UPDATE",(AWARDS_SEASON_NO_KEY,))
            else:
                conn.execute("BEGIN IMMEDIATE")
            current=self._current_awards_season_conn(conn)
            if int(current["season_no"])!=int(season_no):
                raise ValueError("Sezon został zmieniony. Odśwież Awards.")
            key=f"flex_award_selections_season_{season_no}"
            self._migrate_legacy_awards_scope_conn(conn,year,"selections",key)
            raw=self._setting_get_conn(conn,key)
            data=json.loads(raw) if raw else {}
            if not isinstance(data,dict):
                raise ValueError("Nieprawidłowe dane laureatów. Nie zapisano zmian.")
            if any(data.get(k)!=expected[k] for k in choices):
                raise ValueError("Wybór laureatów zmienił się na innym urządzeniu. Odśwież Awards.")
            changed=0
            stamp=now_iso()
            for k,choice in choices.items():
                old=data.get(k) or {}
                if choice is None:
                    if k in data:
                        del data[k];changed+=1
                elif str(old.get("id") or "")!=str(choice["id"]) or str(old.get("name") or "")!=str(choice["name"]):
                    data[k]={"id":str(choice["id"]),"name":str(choice["name"]),"selected_at":stamp}
                    changed+=1
            if changed:
                self._setting_set_conn(conn,key,json.dumps(data,ensure_ascii=False))
            return changed

    def set_award_selection(self, year: int, category_key: str, candidate_id: str, candidate_name: str) -> None:
        data=self.award_selections(year)
        data[str(category_key)]={"id":str(candidate_id),"name":str(candidate_name),"selected_at":now_iso()}
        with self.connect() as conn:
            token=self._award_scope_token_conn(conn,year)
            self._setting_set_conn(conn,f"flex_award_selections_{token}",json.dumps(data,ensure_ascii=False))

    def clear_award_selection(self, year: int, category_key: str) -> bool:
        """Remove only one organizer-selected Award winner in the active scope."""
        data=self.award_selections(year)
        key=str(category_key)
        existed=key in data
        if existed:
            data.pop(key,None)
            with self.connect() as conn:
                token=self._award_scope_token_conn(conn,year)
                self._setting_set_conn(conn,f"flex_award_selections_{token}",json.dumps(data,ensure_ascii=False))
        return existed

    def clear_all_award_selections_for_test(self, year: int) -> int:
        """TEST MODE only: clear all current-season laureate choices and Gala state."""
        if not GALA_TEST_MODE:
            raise ValueError("Reset wszystkich laureatów jest dostępny tylko w trybie testowym gali.")
        data=self.award_selections(year)
        count=len(data)
        with self.connect() as conn:
            token=self._award_scope_token_conn(conn,year)
            self._setting_set_conn(conn,f"flex_award_selections_{token}","{}")
        self.reset_awards_gala(year)
        return count

    def _gala_state_key(self, year: int) -> str:
        return f"flex_awards_gala_{self._award_scope_token(year)}"

    def awards_gala_nav_visible(self, year: int) -> bool:
        """Cheap navigation gate; the full readiness validation still happens at START."""
        if GALA_TEST_MODE:
            return True
        selections=self.award_selections(year)
        return all(bool((selections.get(key) or {}).get("id")) for key in GALA_AWARD_ORDER)

    def _gala_load_state(self, year: int) -> dict:
        with self.connect() as conn:
            token=self._award_scope_token_conn(conn,year)
            key=f"flex_awards_gala_{token}"
            raw=self._setting_get_conn(conn,key)
            if raw is None:
                self._migrate_legacy_awards_scope_conn(conn,year,"gala",key)
                raw=self._setting_get_conn(conn,key)
        try:
            data=json.loads(raw) if raw else {}
            return data if isinstance(data,dict) else {}
        except Exception:
            return {}

    def _gala_save_state(self, year: int, state: dict) -> None:
        with self.connect() as conn:
            token=self._award_scope_token_conn(conn,year)
            self._setting_set_conn(conn,f"flex_awards_gala_{token}",json.dumps(state,ensure_ascii=False))

    def _gala_base(self, year: int, *, cached: bool = False) -> dict:
        data=self.cached_annual_awards(int(year)) if cached else self.annual_awards(int(year))
        categories={str(c.get("key") or ""):c for c in (data.get("categories") or []) if c.get("award") is not False}
        selections=data.get("selections") or {}
        available=[key for key in GALA_AWARD_ORDER if key in categories and (categories[key].get("candidates") or [])]
        unavailable=[key for key in GALA_AWARD_ORDER if key not in available]
        invalid=[];missing=[];valid_selected=[]
        for key in available:
            sid=str((selections.get(key) or {}).get("id") or "")
            valid_ids={str(x.get("id") or "") for x in ((categories.get(key) or {}).get("candidates") or [])}
            if not sid:missing.append(key)
            elif sid not in valid_ids:invalid.append(key);missing.append(key)
            else:valid_selected.append(key)
        ready=(not unavailable and not missing and len(available)==len(GALA_AWARD_ORDER))
        selected_count=len(valid_selected)
        details=lambda keys:[{"key":key,"label":GALA_AWARD_LABELS.get(key,key)} for key in keys]
        return {
            "awards":data,"categories":categories,"selections":selections,"available_keys":available,
            "unavailable_keys":unavailable,"unavailable":details(unavailable),
            "missing_selections":missing,"missing_selection_details":details(missing),
            "invalid_selections":invalid,"invalid_selection_details":details(invalid),
            "ready":ready,"selected_count":selected_count,"required_count":len(GALA_AWARD_ORDER),
            "available":bool(GALA_TEST_MODE or ready),"test_mode":bool(GALA_TEST_MODE),
        }

    def _gala_nominee_order(self, base: dict, order: list[str] | None = None) -> dict:
        selections=base.get("selections") or {}; orders={}
        rng=random.SystemRandom()
        for key in (order or GALA_AWARD_ORDER):
            cat=(base.get("categories") or {}).get(key) or {}
            candidates=list(cat.get("candidates") or [])
            top3=candidates[:3]
            selected_id=str((selections.get(key) or {}).get("id") or "")
            if selected_id and all(str(x.get("id") or "")!=selected_id for x in top3):
                picked=next((x for x in candidates if str(x.get("id") or "")==selected_id),None)
                if picked:
                    top3=(top3[:2]+[picked]) if len(top3)>=3 else (top3+[picked])
            ids=[str(x.get("id") or "") for x in top3 if str(x.get("id") or "")]
            rng.shuffle(ids);orders[key]=ids
        return orders

    def _gala_winner_ids(self, base: dict, order: list[str]) -> dict:
        out={}
        selections=base.get("selections") or {}
        categories=base.get("categories") or {}
        for key in order:
            candidates=list((categories.get(key) or {}).get("candidates") or [])
            candidate_ids={str(x.get("id") or "") for x in candidates}
            selected_id=str((selections.get(key) or {}).get("id") or "")
            if selected_id and selected_id in candidate_ids:
                out[key]=selected_id
                continue
            # Test mode may run before organizer selections are complete (or after an
            # old selection became stale). Freeze the current statistical leader at
            # START so refreshes/edits cannot change a winner mid-rehearsal.
            if GALA_TEST_MODE and candidates and candidates[0].get("id") is not None:
                out[key]=str(candidates[0].get("id"))
        return out

    def _gala_snapshot(self, base: dict, order: list[str], nominee_order: dict, winner_ids: dict) -> dict:
        """Freeze the public Gala payload once at START.

        Live TV/status polling must never recalculate annual Awards; that was slow enough
        to consume most of the intro timer before the television received the new state.
        """
        out={}
        categories=base.get("categories") or {}
        for key in order:
            cat=categories.get(key) or {}
            candidates=list(cat.get("candidates") or [])
            by_id={str(x.get("id") or ""):x for x in candidates}
            ids=list((nominee_order or {}).get(key) or [])
            nominees=[dict(by_id[x]) for x in ids if x in by_id][:3]
            if not nominees:nominees=[dict(x) for x in candidates[:3]]
            wid=str((winner_ids or {}).get(key) or "")
            winner=dict(by_id[wid]) if wid in by_id else None
            out[key]={
                "key":key,"title":cat.get("title") or GALA_AWARD_LABELS.get(key,key),
                "engraving":cat.get("engraving"),"nominees":nominees,"winner":winner,
                "winner_is_test_fallback":bool(winner and not str(((base.get("selections") or {}).get(key) or {}).get("id") or "")),
            }
        return out

    def start_awards_wrapped(self, year: int, season_no: int) -> dict:
        from night_wrapped import build_wrapped
        season=self.current_awards_season()
        if int(year)!=datetime.now(timezone.utc).year or int(season_no)!=season['season_no']:
            raise ValueError("Wrapped jest dostępne tylko dla bieżącego sezonu.")
        state=self._gala_load_state(year)
        if state.get("status","idle")!="idle":
            raise ValueError("Wrapped można uruchomić przed rozpoczęciem gali.")
        if not self._gala_base(year)['available']:
            raise ValueError("Najpierw odblokuj galę.")
        reel=build_wrapped(self,season)
        reel['id']=str(uuid.uuid4())
        # Save only if the active season and the observed idle Gala are still current.
        with self.connect() as conn:
            token=self._award_scope_token_conn(conn,year)
            key=f"flex_awards_gala_{token}"
            raw=self._setting_get_conn(conn,key)
            if token!=f"season_{season_no}" or (json.loads(raw) if raw else {})!=state:
                raise ValueError("Stan gali uległ zmianie. Odśwież pilota.")
            value=json.dumps(dict(status='idle',year=int(year),current_index=-1,wrapped=reel),ensure_ascii=False)
            saved=conn.execute(self._sql("""INSERT INTO app_settings(key,value) VALUES (?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE app_settings.value=?"""),(key,value,raw))
            if saved.rowcount!=1:
                raise ValueError("Stan gali uległ zmianie. Odśwież pilota.")
        return self.awards_gala_status(year)

    def start_awards_gala(self, year: int) -> dict:
        base=self._gala_base(year)
        if not base.get("available"):
            raise ValueError("Gala będzie dostępna po wybraniu laureatów wszystkich 18 kategorii.")
        # In rehearsal mode skip categories that genuinely have no candidates yet.
        # In production readiness guarantees the full 18-category order.
        order=list(GALA_AWARD_ORDER if base.get("ready") else base["available_keys"])
        if not order:
            raise ValueError("Brak kandydatów do uruchomienia gali.")
        now=now_iso()
        nominee_order=self._gala_nominee_order(base,order)
        winner_ids=self._gala_winner_ids(base,order)
        meta={k:base.get(k) for k in ("available","ready","test_mode","selected_count","required_count","missing_selections","missing_selection_details","invalid_selections","invalid_selection_details","unavailable_keys","unavailable")}
        state={
            "year":int(year),"status":"running","current_index":0,"category_started_at":None,
            "order":order,"nominee_order":nominee_order,"winner_ids":winner_ids,
            "categories_snapshot":self._gala_snapshot(base,order,nominee_order,winner_ids),
            "base_meta":meta,"created_at":now,"updated_at":now,
        }
        self._gala_save_state(year,state)
        return self.awards_gala_status(year)

    def advance_awards_gala(self, year: int) -> dict:
        state=self._gala_load_state(year)
        if not state or state.get("status") in (None,"idle","finished"):
            return self.start_awards_gala(year)
        if state.get("status")=="finale":
            state["status"]="finished";state["completed_at"]=now_iso();state["updated_at"]=now_iso();self._gala_save_state(year,state)
            return self.awards_gala_status(year)
        live=self.awards_gala_status(year)
        if live.get("display_phase")!="winner_hold":
            raise ValueError("Prezentacja kategorii jeszcze trwa. Następna kategoria odblokuje się po revealu laureata.")
        order=list(state.get("order") or GALA_AWARD_ORDER)
        idx=int(state.get("current_index") or 0)
        if idx>=len(order)-1:
            state["status"]="finale";state["finale_started_at"]=now_iso()
        else:
            state["current_index"]=idx+1;state["category_started_at"]=None
        state["updated_at"]=now_iso();self._gala_save_state(year,state)
        return self.awards_gala_status(year)

    def replay_awards_gala_category(self, year: int) -> dict:
        state=self._gala_load_state(year)
        if not state or state.get("status")!="running":
            raise ValueError("Gala nie jest aktualnie w kategorii do powtórzenia.")
        live=self.awards_gala_status(year)
        if live.get("display_phase")!="winner_hold":
            raise ValueError("Kategorię można powtórzyć dopiero po zakończeniu jej revealu.")
        state["category_started_at"]=None;state["updated_at"]=now_iso();self._gala_save_state(year,state)
        return self.awards_gala_status(year)

    def mark_awards_gala_tv_ready(self, year: int, expected_index: int | None = None) -> dict:
        """Start the category clock only after the TV has actually rendered it.

        NEXT/START/REPLAY put the next category in an armed state with no running
        timer.  The Streamlit TV iframe acknowledges that it can display the new
        category, then this method starts the intro clock.  This prevents slow
        network/render time from eating the opening quote.
        """
        state=self._gala_load_state(year)
        if not state or state.get("status")!="running":
            return self.awards_gala_status(year)
        idx=int(state.get("current_index") if state.get("current_index") is not None else -1)
        if expected_index is not None and int(expected_index)!=idx:
            return self.awards_gala_status(year)
        if not state.get("category_started_at"):
            now=now_iso();state["category_started_at"]=now;state["tv_ready_at"]=now;state["updated_at"]=now
            self._gala_save_state(year,state)
        return self.awards_gala_status(year)

    def reset_awards_gala(self, year: int) -> dict:
        state={"year":int(year),"status":"idle","current_index":-1,"order":[],"nominee_order":{},"winner_ids":{},"updated_at":now_iso()}
        self._gala_save_state(year,state)
        return self.awards_gala_status(year)

    @staticmethod
    def _gala_candidate_presentation(key: str, cand: dict | None) -> dict:
        """Public gala copy for one nominee/winner.

        TOP3 deliberately hides the strongest deciding metric in most categories.
        The winner card can reveal all ranking inputs. This payload is shared by TV
        now and can be reused by the phone controller later.
        """
        c=dict(cand or {}); key=str(key or "")
        name=str(c.get("name") or "—")
        teaser=[]; winner=[]; special={}
        def pct(v):
            try:return f"{float(v):.1f}%".replace(".0%","%")
            except Exception:return "—"
        def num(v,d=2):
            try:
                x=float(v); out=f"{x:.{d}f}"
                return out.replace(".",",")
            except Exception:return "—"
        def signed(v,d=0):
            try:
                x=float(v); out=f"{x:+.{d}f}"
                return out.replace(".",",")
            except Exception:return "—"
        def money(v):return f"{num(v,2)} zł"

        if key=="superscorer":
            teaser=[f"{int(c.get('scoring_matches') or 0)} meczów z golem",f"{int(c.get('fifa_night_players') or 0)} graczy FIFA Night • {int(c.get('hattricks') or 0)} hat-tricki"]
            winner=[f"{int(c.get('goals') or c.get('score') or 0)} goli",f"{int(c.get('scoring_matches') or 0)} meczów z golem",f"{int(c.get('fifa_night_players') or 0)} graczy FIFA Night • {int(c.get('hattricks') or 0)} hat-tricki"]
            special={"type":"goal_progress","values":list(c.get("goal_progress") or [])}
        elif key=="team_best":
            teaser=[f"{int(c.get('matches') or 0)} meczów",f"{int(c.get('finals') or 0)} finał(y)"]
            winner=[f"{int(c.get('wins') or 0)} W • {int(c.get('draws') or 0)} R • {int(c.get('losses') or 0)} P • {pct(c.get('win_pct'))} W",
                    f"bramki {int(c.get('gf') or 0)}:{int(c.get('ga') or 0)} • bilans {signed(c.get('gd'),0)}",
                    f"{int(c.get('titles') or 0)} tytuły • {int(c.get('matches') or 0)} meczów"]
        elif key=="finance":
            teaser=[f"{money(c.get('won_pln'))} wygranych"]
            winner=[f"wygrane {money(c.get('won_pln'))}",f"wpłaty {money(c.get('paid_pln'))}",f"bilans {signed(c.get('balance_pln'),2)} zł"]
            special={"type":"finance_equation","won":c.get("won_pln"),"paid":c.get("paid_pln"),"balance":c.get("balance_pln")}
        elif key=="debut":
            teaser=[f"{pct(c.get('win_pct'))} W",f"{int(c.get('w') or 0)} : {int(c.get('d') or 0)} : {int(c.get('l') or 0)}   W • R • P"]
            winner=[f"pierwsze {int(c.get('matches') or 0)} meczów • {int(c.get('w') or 0)} W / {int(c.get('d') or 0)} R / {int(c.get('l') or 0)} P",
                    f"{pct(c.get('win_pct'))} W • {num(c.get('points_per_match'),2)} pkt/mecz",
                    f"bramki {int(c.get('gf') or 0)}:{int(c.get('ga') or 0)} • bilans {signed(c.get('gd'),0)}",
                    f"{int(c.get('finals') or 0)} finały • {int(c.get('titles') or 0)} tytuły"]
        elif key=="progress":
            teaser=[f"{int(c.get('matches') or 0)} meczów • {pct(c.get('win_pct'))} W"]
            winner=[f"punkty/mecz  {num(c.get('early_points_per_match'),2)} → {num(c.get('late_points_per_match'),2)}",
                    f"bilans bramek/mecz  {signed(c.get('early_gd_per_match'),2)} → {signed(c.get('late_gd_per_match'),2)}"]
            special={"type":"before_after","points_before":c.get("early_points_per_match"),"points_after":c.get("late_points_per_match"),
                     "gd_before":c.get("early_gd_per_match"),"gd_after":c.get("late_gd_per_match")}
        elif key=="outsider":
            teaser=[f"{int(c.get('starts') or 0)} turniejów • {int(c.get('finals') or 0)} finały",f"bilans bramek {signed(c.get('gd'),0)}"]
            winner=[f"{pct(c.get('win_pct'))} W • GD/mecz {signed(c.get('gd_per_match'),2)}",
                    f"finały {int(c.get('finals') or 0)}/{int(c.get('starts') or 0)} • {pct(c.get('final_pct'))}",
                    f"maks. 1 tytuł • zdobyte: {int(c.get('titles') or 0)}"]
        elif key=="rivalry":
            detail=[]
            if int(c.get("finals") or 0):detail.append(f"{int(c.get('finals') or 0)} finał(y)")
            if int(c.get("semifinals") or 0):detail.append(f"{int(c.get('semifinals') or 0)} półfinał(y)")
            teaser=[f"{int(c.get('matches') or 0)} bezpośrednich spotkań",(" • ".join(detail) if detail else "turniejowe H2H")]
            names=list(c.get("participant_names") or [])
            a=names[0] if len(names)>0 else "?"; b=names[1] if len(names)>1 else "?"
            winner=[f"{a} {int(c.get('wins_a') or 0)} : {int(c.get('wins_b') or 0)} {b}",
                    f"bramki {int(c.get('goals_a') or 0)}:{int(c.get('goals_b') or 0)} • {int(c.get('matches') or 0)} meczów"]
            if detail:winner.append(" • ".join(detail))
            if int(c.get("penalty_matches") or 0):winner.append(f"{int(c.get('penalty_matches') or 0)} mecz(e) po karnych")
            decider=str(c.get("winner_decider") or "").strip()
            if decider and decider!="zwycięstwa H2H":winner.append(f"rozstrzygnięcie: {decider}")
            special={"type":"rivalry_vs","winner_name":c.get("winner_name"),"loser_name":c.get("loser_name"),"decider":c.get("winner_decider")}
        elif key=="fair_play":
            teaser=[f"{int(c.get('matches') or 0)} meczów liczonych",(f"{int(c.get('fouls_total'))} fauli" if c.get("fouls_total") is not None else "faule: brak Summary")]
            winner=[f"{num(c.get('discipline_per_match'),2)} pkt dyscypliny/mecz",f"🟨 {int(c.get('yellow') or 0)} • 🟥 {int(c.get('red') or 0)}"]
            if c.get("fouls_total") is not None:winner.append(f"{int(c.get('fouls_total'))} fauli w {int(c.get('fouls_matches') or 0)} meczach Summary")
        elif key=="universal":
            teaser=[f"{int(c.get('teams_count') or 0)} różnych drużyn"]
            winner=[f"{int(c.get('successful_teams') or 0)}/{int(c.get('teams_count') or 0)} drużyn z finałem • {pct(c.get('successful_team_pct'))}",
                    f"różnorodność: {int(c.get('teams_count') or 0)} drużyn • W% {pct(c.get('win_pct'))}"]
        elif key=="comeback_king":
            _cw=int(c.get('comeback_wins') or 0); _cd=int(c.get('comeback_draws') or 0); _cp=float(c.get('comeback_points') or 0)
            _cm=_cw+_cd
            _cp_txt=(str(int(_cp)) if _cp.is_integer() else str(_cp).replace('.',','))
            _best=(f"{c.get('best_comeback_from')} → {c.get('best_comeback_final')}" if c.get("best_comeback_from") and c.get("best_comeback_final") else "—")
            # Gala TOP3 deliberately hides points; reveal them only for the laureate.
            teaser=[f"{_cm} meczów z comebackiem",f"max: {_best}"]
            winner=[f"{num(c.get('comeback_points_per_match'),2)} pkt comebacku / mecz",f"{_cp_txt} pkt łącznie • {_cm} meczów z comebackiem",f"największy comeback: {_best}"]
        elif key=="late_king":
            teaser=[f"{int(c.get('matches') or 0)} meczów z pełnymi Events"]
            winner=[f"{num(c.get('late_goals_per_match'),2)} gola 85+ / mecz",f"{int(c.get('late_goals') or 0)} goli łącznie • {int(c.get('goals_90plus') or 0)} oznaczonych jako 90'"]
            special={"type":"late_clock","latest":None}
        elif key=="spectacle":
            teaser=[f"{int(c.get('matches') or 0)} meczów",f"{num(c.get('avg_goals'),2)} gola/mecz w jego spotkaniach"]
            winner=[f"{num(c.get('avg_goals'),2)} gola/mecz w jego spotkaniach",f"{int(c.get('spectacular_matches') or 0)}/{int(c.get('matches') or 0)} bardzo widowiskowych",
                    f"{int(c.get('penalty_matches') or 0)} mecze z karnymi"]
            if c.get("summary_total_xg_per_match") is not None:winner.append(f"łączne xG {num(c.get('summary_total_xg_per_match'),2)}/mecz")
            if c.get("summary_total_shots_per_match") is not None:winner.append(f"strzały {num(c.get('summary_total_shots_per_match'),1)}/mecz")
        elif key=="match_year":
            hn=str(c.get("home_name") or "?"); an=str(c.get("away_name") or "?")
            name=f"{hn} ⚔️ {an}"
            teaser=[str(c.get("stage_label") or "mecz")]
            if float(c.get("cash_pot_pln") or 0)>0:teaser.append(f"pula {money(c.get('cash_pot_pln'))}")
            result=f"{hn} {int(c.get('home_score') or 0)} : {int(c.get('away_score') or 0)} {an}"
            if c.get("home_penalties") is not None and c.get("away_penalties") is not None:result+=f"  (k. {c.get('home_penalties')}:{c.get('away_penalties')})"
            winner=[result,str(c.get("stage_label") or "mecz")]
            if float(c.get("cash_pot_pln") or 0)>0:winner.append(f"pula {money(c.get('cash_pot_pln'))}")
            if c.get("drama_text"):winner.append(" • ".join(str(x) for x in c.get("drama_text") or []))
            if c.get("summary_total_xg") is not None:winner.append(f"łączne xG {num(c.get('summary_total_xg'),2)}")
            if c.get("summary_total_shots") is not None:winner.append(f"{int(c.get('summary_total_shots') or 0)} strzałów")
            special={"type":"match_vs","winner_name":c.get("winner_name"),"loser_name":c.get("loser_name")}
        elif key=="clutch":
            teaser=[f"{int(c.get('clutch_matches') or 0)} meczów o życie"]
            winner=[f"{int(c.get('clutch_wins') or 0)}/{int(c.get('clutch_matches') or 0)} wygranych clutch • skuteczność {pct(c.get('clutch_pct'))}"]
            by=c.get("clutch_by_stage") or {}
            finals=sum(int((by.get(k) or {}).get("m") or 0) for k in ("FINAL","RESET_FINAL")); fw=sum(int((by.get(k) or {}).get("w") or 0) for k in ("FINAL","RESET_FINAL"))
            semis=int((by.get("SF") or {}).get("m") or 0); sw=int((by.get("SF") or {}).get("w") or 0)
            other=sum(int(v.get("m") or 0) for k,v in by.items() if k not in ("FINAL","RESET_FINAL","SF")); ow=sum(int(v.get("w") or 0) for k,v in by.items() if k not in ("FINAL","RESET_FINAL","SF"))
            parts=[]
            if finals:parts.append(f"finały {fw}/{finals}")
            if semis:parts.append(f"półfinały {sw}/{semis}")
            if other:parts.append(f"pozostałe {ow}/{other}")
            if parts:winner.append(" • ".join(parts))
        elif key=="player_scorers":
            teaser=[f"{int(c.get('matches') or 0)} meczów • {int(c.get('hattricks') or 0)} hat-tricki"]
            winner=[f"{int(c.get('goals') or c.get('score') or 0)} goli",f"{int(c.get('matches') or 0)} meczów • {int(c.get('hattricks') or 0)} hat-tricki"]
        elif key=="defense":
            teaser=[f"{int(c.get('matches') or 0)} meczów • {int(c.get('clean_sheets') or 0)} czystych kont"]
            winner=[f"{num(c.get('ga_per_match'),2)} gola straconego/mecz",f"{pct(c.get('clean_sheet_pct'))} czystych kont • {int(c.get('clean_sheets') or 0)}/{int(c.get('matches') or 0)}"]
            if c.get("xga_per_match") is not None:winner.append(f"xGA {num(c.get('xga_per_match'),2)}/mecz")
        elif key=="offensive":
            teaser=[f"{int(c.get('matches') or 0)} meczów • {int(c.get('big_wins') or 0)} wysokich zwycięstw 3+"]
            winner=[f"{num(c.get('goals_per_match'),2)} gola/mecz",f"{pct(c.get('big_win_pct'))} meczów wygranych 3+ • największa wygrana +{int(c.get('max_margin') or 0)}"]
            if c.get("xg_per_match") is not None:winner.append(f"xG {num(c.get('xg_per_match'),2)}/mecz")
            if c.get("shots_per_match") is not None:winner.append(f"strzały {num(c.get('shots_per_match'),1)}/mecz")
        elif key=="player_year":
            teaser=[f"{int(c.get('starts') or 0)} turniejów • {int(c.get('matches') or 0)} meczów • {int(c.get('finals') or 0)} finałów",
                    f"{int(c.get('wins') or 0)} W • {int(c.get('draws') or 0)} R • {int(c.get('losses') or 0)} P • {pct(c.get('win_pct'))} W",
                    f"bramki {int(c.get('gf') or 0)}:{int(c.get('ga') or 0)} • clutch {int(c.get('clutch_wins') or 0)}/{int(c.get('clutch_matches') or 0)}"]
            winner=[f"{int(c.get('starts') or 0)} turniejów • {int(c.get('matches') or 0)} meczów • {pct(c.get('win_pct'))} W",
                    f"{int(c.get('wins') or 0)} W • {int(c.get('draws') or 0)} R • {int(c.get('losses') or 0)} P",
                    f"bramki {int(c.get('gf') or 0)}:{int(c.get('ga') or 0)} • bilans {signed(c.get('gd'),0)}",
                    f"clutch {int(c.get('clutch_wins') or 0)}/{int(c.get('clutch_matches') or 0)} • {pct(c.get('clutch_pct'))}"]
            if c.get("summary_xgd_per_match") is not None:winner.append(f"xGD {signed(c.get('summary_xgd_per_match'),2)}/mecz")
            special={"type":"player_year","hero_metric":f"{int(c.get('titles') or 0)} TYTUŁY Z {int(c.get('finals') or 0)} FINAŁÓW"}
        else:
            teaser=[str(c.get("reason") or "")]
            winner=list(teaser)
        return {"display_name":name,"teaser_lines":[x for x in teaser if x],"winner_lines":[x for x in winner if x],"special":special}

    def awards_gala_status(self, year: int) -> dict:
        state=self._gala_load_state(year)
        if not state:
            state={"year":int(year),"status":"idle","current_index":-1,"order":[],"nominee_order":{},"winner_ids":{}}
        status=str(state.get("status") or "idle")
        snapshot=state.get("categories_snapshot") or {}
        # Once a Gala starts, all public data is frozen. Status polling is then a
        # lightweight state read instead of a full annual_awards() rebuild.
        base=(state.get("base_meta") or {}) if status in ("running","finale","finished") and snapshot else self._gala_base(year,cached=True)
        idx=int(state.get("current_index") if state.get("current_index") is not None else -1)
        saved_order=list(state.get("order") or [])
        # Backward compatibility for Gala states created by an earlier checkpoint.
        runtime_order=saved_order or (list(GALA_AWARD_ORDER) if status in ("running","finale","finished") else list(GALA_AWARD_ORDER))
        current_key=runtime_order[idx] if status=="running" and 0<=idx<len(runtime_order) else None
        current=None;display_phase=status;elapsed=0.0;reveal_count=0
        winner_ids=state.get("winner_ids") or {}
        if current_key:
            snap=(snapshot.get(current_key) or {}) if snapshot else {}
            if snap:
                cat=snap;nominees=[dict(x) for x in (snap.get("nominees") or [])];winner=dict(snap.get("winner")) if snap.get("winner") else None;fallback=bool(snap.get("winner_is_test_fallback"))
            else:
                # Backward compatibility with Gala states created before snapshots.
                cat=(base.get("categories") or {}).get(current_key) or {}
                candidates=list(cat.get("candidates") or [])
                by_id={str(x.get("id") or ""):x for x in candidates}
                order=list((state.get("nominee_order") or {}).get(current_key) or [])
                nominees=[by_id[x] for x in order if x in by_id][:3]
                if not nominees:nominees=candidates[:3]
                frozen_id=str(winner_ids.get(current_key) or "")
                selected=base.get("selections",{}).get(current_key) or {}
                selected_id=frozen_id or str(selected.get("id") or "")
                winner=by_id.get(selected_id)
                fallback=bool(winner and frozen_id and not str((selected or {}).get("id") or ""))
                if winner is None and GALA_TEST_MODE and candidates:
                    winner=candidates[0];fallback=True
            started_raw=state.get("category_started_at")
            if not started_raw:
                elapsed=0.0
            else:
                try:
                    started=datetime.fromisoformat(str(started_raw).replace("Z","+00:00"))
                    now=datetime.now(timezone.utc);elapsed=max(0.0,(now-started).total_seconds())
                except Exception:
                    elapsed=0.0
            intro=float(GALA_TIMING["intro_seconds"]);nom=float(GALA_TIMING["nominees_seconds"]);sus=float(GALA_TIMING["suspense_seconds"]);anim=float(GALA_TIMING["winner_animation_seconds"]);interval=float(GALA_TIMING["nominee_interval_seconds"])
            if not started_raw:display_phase="intro_pending"
            elif elapsed<intro:display_phase="intro"
            elif elapsed<intro+nom:
                display_phase="nominees";reveal_count=min(len(nominees),1+int((elapsed-intro)//interval))
            elif elapsed<intro+nom+sus:
                display_phase="suspense";reveal_count=len(nominees)
            elif elapsed<intro+nom+sus+anim:
                display_phase="winner_animation";reveal_count=len(nominees)
            else:
                display_phase="winner_hold";reveal_count=len(nominees)
            _nominees=[]
            for _n in nominees:
                _x=dict(_n);_x["gala"]=self._gala_candidate_presentation(current_key,_n);_nominees.append(_x)
            _winner=dict(winner) if winner else None
            if _winner is not None:_winner["gala"]=self._gala_candidate_presentation(current_key,_winner)
            current={
                "key":current_key,"title":cat.get("title") or GALA_AWARD_LABELS.get(current_key,current_key),"engraving":cat.get("engraving"),
                "opening_text":GALA_OPENING_TEXTS.get(current_key,""),
                "second_opening_text":GALA_PLAYER_YEAR_SECOND_LINE if current_key=="player_year" else None,
                "nominees":_nominees,"winner":_winner,"winner_is_test_fallback":fallback,
            }
        winner_summary=[]
        if status in ("finale","finished"):
            if snapshot:
                for key in runtime_order:
                    cat=snapshot.get(key) or {};w=cat.get("winner")
                    if w:winner_summary.append({"key":key,"title":cat.get("title") or GALA_AWARD_LABELS.get(key,key),"name":str(w.get("name") or "—")})
            else:
                categories=base.get("categories") or {}; selections=base.get("selections") or {}
                for key in runtime_order:
                    cat=categories.get(key) or {}; candidates=list(cat.get("candidates") or [])
                    by_id={str(x.get("id") or ""):x for x in candidates}
                    wid=str(winner_ids.get(key) or (selections.get(key) or {}).get("id") or "")
                    w=by_id.get(wid)
                    if w:winner_summary.append({"key":key,"title":cat.get("title") or GALA_AWARD_LABELS.get(key,key),"name":str(w.get("name") or "—")})
        total=len(runtime_order) if status in ("running","finale","finished") and runtime_order else len(GALA_AWARD_ORDER)
        return {
            "year":int(year),"status":status,"available":base.get("available"),"ready":base.get("ready"),
            "test_mode":base.get("test_mode"),"selected_count":base.get("selected_count"),"required_count":base.get("required_count"),
            "missing_selections":base.get("missing_selections"),"missing_selection_details":base.get("missing_selection_details"),
            "invalid_selections":base.get("invalid_selections"),"invalid_selection_details":base.get("invalid_selection_details"),
            "unavailable_keys":base.get("unavailable_keys"),"unavailable":base.get("unavailable"),
            "order":runtime_order,"required_order":list(GALA_AWARD_ORDER),
            "current_index":idx,"total_categories":total,"current_category":current,
            "display_phase":display_phase,"phase_elapsed_seconds":round(elapsed,3),
            "nominees_revealed":reveal_count,"timing":dict(GALA_TIMING),
            "waiting_for_tv":status=="running" and display_phase=="intro_pending",
            "wrapped":state.get("wrapped") if status=="idle" else None,
            "winner_summary":winner_summary,
            "can_replay":status=="running" and display_phase=="winner_hold",
            "can_advance":status=="finale" or (status=="running" and display_phase=="winner_hold"),
            "next_label":("ZAKOŃCZ GALĘ" if status=="running" and idx==total-1 else ("ZAMKNIJ GALĘ" if status=="finale" else "NASTĘPNA KATEGORIA")),
        }

    def cached_annual_awards(self, year: int) -> dict:
        """Revision-checked read for display only; authoritative actions use annual_awards."""
        return read_awards(self, year)

    def annual_awards(self, year: int) -> dict:
        """Live statistical TOP5 for the annual Awards screen.

        Already-played matches from the current active official tournament are included
        immediately. Tournament titles/final placements are still credited only after the
        tournament reaches ``completed``; no polling or background job is introduced.

        Tournament-style individual awards deliberately ignore 1v1 matches. Duels are
        used only by shared H2H/rivalry/team context and the dedicated King 1v1 award.
        """
        import math, statistics
        year=int(year); like=f"{year}-%"
        season_scope=self.current_awards_season() if year==datetime.now(timezone.utc).year else None
        with self.connect() as conn:
            if season_scope:
                events=self._fetchall(conn,"""SELECT t.id,t.status,t.champion_player_id,t.completed_at,t.created_at,t.game_version,fm.format_key
                    FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                    WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0
                      AND COALESCE(t.completed_at,t.created_at) >= ?
                    ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""",(str(season_scope.get("started_at") or ""),))
            else:
                events=self._fetchall(conn,"""SELECT t.id,t.status,t.champion_player_id,t.completed_at,t.created_at,t.game_version,fm.format_key
                    FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                    WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0 AND COALESCE(t.completed_at,t.created_at) LIKE ?
                    ORDER BY COALESCE(t.completed_at,t.created_at),t.created_at,t.id""",(like,))
            if not events:
                return {"year":year,"season":season_scope,"categories":[],"overview":{"tournaments":0,"duels":0,"matches":0,"goals":0,"players":0},"selections":self._award_selections_conn(conn,year),"nomination_summary":[]}
            tids=[str(x["id"]) for x in events]; q=','.join('?' for _ in tids)
            matches=self._fetchall(conn,f"""SELECT m.*,t.completed_at,t.created_at,hp.name home_name,ap.name away_name,
                CASE WHEN m.stage='DUEL_LEG2' THEN atp.team ELSE htp.team END AS home_team, CASE WHEN m.stage='DUEL_LEG2' THEN htp.team ELSE atp.team END AS away_team
                FROM matches m JOIN tournaments t ON t.id=m.tournament_id
                LEFT JOIN players hp ON hp.id=m.home_player_id LEFT JOIN players ap ON ap.id=m.away_player_id
                LEFT JOIN tournament_players htp ON htp.tournament_id=m.tournament_id AND htp.player_id=m.home_player_id
                LEFT JOIN tournament_players atp ON atp.tournament_id=m.tournament_id AND atp.player_id=m.away_player_id
                WHERE m.tournament_id IN ({q}) AND m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit'
                ORDER BY COALESCE(m.played_at,t.completed_at,t.created_at),m.tournament_id,m.match_no""",tuple(tids))
            tps=self._fetchall(conn,f"""SELECT tp.tournament_id,tp.player_id,tp.team,p.name
                FROM tournament_players tp JOIN players p ON p.id=tp.player_id WHERE tp.tournament_id IN ({q})""",tuple(tids))
            scorer_rows=self._fetchall(conn,f"""SELECT ms.tournament_id,ms.match_no,ms.side,ms.scorer_name,ms.goals
                FROM match_scorers ms WHERE ms.tournament_id IN ({q})""",tuple(tids))
            # R49: avoid 1-3 Neon round trips for each distinct historical scorer.
            # Seed matching still takes precedence; preserve the exact alias/roster
            # rules and the fallback to legacy team_scorers used by the live resolver.
            alias_by_key={}
            roster_by_team=defaultdict(list)
            legacy_by_team=defaultdict(list)
            if scorer_rows:
                for r in self._fetchall(conn,"SELECT game_version,normalized_team,normalized_alias,canonical_name FROM footballer_aliases"):
                    alias_by_key[(r["game_version"],r["normalized_team"],r["normalized_alias"])]=r
                for r in self._fetchall(conn,"SELECT game_version,normalized_team,scorer_name FROM footballer_rosters ORDER BY seed_rank,scorer_name"):
                    roster_by_team[(r["game_version"],r["normalized_team"])].append(r)
                for r in self._fetchall(conn,"SELECT normalized_team,scorer_name FROM team_scorers ORDER BY seed_rank,scorer_name"):
                    legacy_by_team[r["normalized_team"]].append(r)
            detailed_event_rows=self._fetchall(conn,f"""SELECT me.tournament_id,me.match_no,me.event_order,me.event_type,
                me.actor_player_id,me.credited_player_id,me.synthetic_de,me.minute,me.stoppage,me.minute_label
                FROM match_events me WHERE me.tournament_id IN ({q})
                ORDER BY me.tournament_id,me.match_no,me.event_order,me.id""",tuple(tids))
            summary_rows=self._fetchall(conn,f"""SELECT ms.tournament_id,ms.match_no,ms.game_version,ms.parser_version,ms.stats_json,ms.confidence_json
                FROM match_summary_stats ms JOIN matches mm ON mm.tournament_id=ms.tournament_id AND mm.match_no=ms.match_no
                WHERE ms.tournament_id IN ({q}) AND mm.home_score IS NOT NULL AND COALESCE(mm.match_status,'played')<>'forfeit'
                ORDER BY ms.tournament_id,ms.match_no""",tuple(tids))
            first_dates=self._fetchall(conn,"""SELECT tp.player_id,MIN(COALESCE(t.completed_at,t.created_at)) AS first_date
                FROM tournament_players tp JOIN tournaments t ON t.id=tp.tournament_id
                JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0 AND fm.format_key<>'duel1v1'
                GROUP BY tp.player_id""")
            finance_ledger,finance_names,_jp=self._finance_ledger_conn(conn)
            # Final Three has no standalone FINAL; use the actual table including
            # the recorded tie-break. Only completed editions award top-two success.
            final3_success = {
                str(e["id"]): {str(r["player_id"]) for r in self._final3_table_conn(conn, str(e["id"]))[:2]}
                for e in events if e.get("format_key") == "groups9_barrage_final3" and e.get("status") == "completed"
            }

        event_by={str(e["id"]):e for e in events}; tournament_ids={tid for tid,e in event_by.items() if str(e.get("format_key"))!='duel1v1'}
        completed_tournament_ids={tid for tid,e in event_by.items() if tid in tournament_ids and str(e.get("status") or "")=="completed"}

        def _awards_real_score(m: dict) -> tuple[int,int]:
            """Return goals actually scored on the pitch for Awards/statistics.

            Double Elimination Grand Finals store the Winners Bracket advantage as
            a technical +1 for the home player. That point decides the bracket but
            is not a real goal and must not boost goals, margins or spectacle/MOTY.
            """
            hs=int(m.get("home_score") or 0); ass=int(m.get("away_score") or 0)
            tid=str(m.get("tournament_id") or "")
            fmt=str((event_by.get(tid) or {}).get("format_key") or "")
            if fmt.startswith("double") and str(m.get("stage") or "")=="FINAL":
                hs=max(0,hs-1)
            return hs,ass
        finance_by_tid={str(e.get("id")):e for e in finance_ledger}
        duel_ids=set(tids)-tournament_ids
        name_by={str(r["player_id"]):str(r["name"]) for r in tps}
        team_by={(str(r["tournament_id"]),str(r["player_id"])):str(r.get("team") or "") for r in tps}
        participant_tournaments=defaultdict(set)
        for r in tps:
            if str(r["tournament_id"]) in tournament_ids: participant_tournaments[str(r["player_id"])].add(str(r["tournament_id"]))
        ps=defaultdict(lambda:{"m":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"clean_sheets":0,"titles":0,"finals":0,"clutch_m":0,"clutch_w":0,
                               "pen":0,"pen_w":0,"big_wins":0,"max_margin":0,"one_goal_wins":0,"narrow_losses":0,"nerve_matches":0,
                               "teams":defaultdict(lambda:{"m":0,"w":0,"gf":0,"ga":0}),"wc_m":0,"wc_w":0,"wc_gf":0,"wc_ga":0,
                               "wc_titles":0,"wc_finals":0,"spectacle_scores":[],"spectacle_goals":0,"spectacle_pens":0,
                               "clutch_by_stage":defaultdict(lambda:{"m":0,"w":0}),
                               "result_points":[],"t_results":defaultdict(lambda:{"m":0,"pts":0,"gf":0,"ga":0}),"scorer_goals":0})
        # Clutch = mecz, po którym porażka realnie kończy turniej / szansę na tytuł.
        # Winners Bracket i WB Final nie są clutch: przegrany nadal gra w Loser Bracket.
        clutch_stages={"QF","BARRAGE","SF","LB","LB_FINAL","FINAL","RESET_FINAL"}
        pair=defaultdict(lambda:{
            "n":0,"aw":0,"bw":0,"d":0,"goals_a":0,"goals_b":0,
            "important_matches":0,"importance_points":0,"finals":0,"semifinals":0,"knockouts":0,
            "stage_wins_a":defaultdict(int),"stage_wins_b":defaultdict(int),
            "penalty_matches":0,"fairplay_a":0,"fairplay_b":0,"drama_raw":0.0,"names":None
        })
        teamagg=defaultdict(lambda:{"display":None,"m":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"titles":0})
        team_final_tournaments=defaultdict(set)
        match_candidates=[]
        match_map={(str(m["tournament_id"]),int(m["match_no"])):m for m in matches}
        # Parsed EA FC Summary snapshots. They are optional and only rows joined to
        # a real, non-forfeit result above can influence Awards. Missing historical
        # Summary never counts as a zero.
        summary_by_match={}
        for _sr in summary_rows:
            try:_stats=json.loads(_sr.get("stats_json") or "{}")
            except Exception:_stats={}
            try:_conf=json.loads(_sr.get("confidence_json") or "{}")
            except Exception:_conf={}
            if not isinstance(_stats,dict):_stats={}
            summary_by_match[(str(_sr.get("tournament_id") or ""),int(_sr.get("match_no") or 0))]={"stats":_stats,"confidence":_conf}
        summary_ps=defaultdict(lambda:{
            "summary_matches":0,
            "xg_for":0.0,"xg_against":0.0,"goals_for_xg":0.0,"xg_n":0,
            "shots_for":0.0,"shots_against":0.0,"shots_n":0,
            "sot_for":0.0,"sot_against":0.0,"sot_n":0,
            "possession":0.0,"possession_n":0,
            "fouls":0.0,"fouls_n":0,
            "steal_points":0.0,"steal_wins":0,
            "spectacle_bonus_sum":0.0,"spectacle_n":0,
        })
        summary_match_features={}
        # Szczegółowy przebieg jest dostępny tylko dla nowszych meczów zapisanych
        # z osią wydarzeń. Starszych spotkań nie zgadujemy i nie karzemy za brak danych.
        moty_events_by_match=defaultdict(list)
        for _e in detailed_event_rows:
            moty_events_by_match[(str(_e.get("tournament_id") or ""),int(_e.get("match_no") or 0))].append(_e)
        stages_by_player_tournament=defaultdict(set)
        debut_seq=defaultdict(list)
        has_reset_by_tid={
            tid:any(str(m.get("stage") or "")=="RESET_FINAL" for m in matches if str(m.get("tournament_id"))==tid)
            for tid in tournament_ids
        }

        for e in events:
            tid=str(e["id"]); champ=str(e.get("champion_player_id") or "")
            if tid in tournament_ids and champ:
                ps[champ]["titles"]+=1
                cteam=" ".join(str(team_by.get((tid,champ),"") or "").split())
                version=normalize_game_version((event_by.get(tid) or {}).get("game_version"))
                if self._is_wildcard_team(cteam,version):
                    ps[champ]["wc_titles"]+=1
        for tid in completed_tournament_ids:
            finals=[m for m in matches if str(m["tournament_id"])==tid and m.get("stage") in ("FINAL","RESET_FINAL")]
            if finals:
                f=finals[-1]
                for pid in (f.get("home_player_id"),f.get("away_player_id")):
                    if pid:
                        pid=str(pid); ps[pid]["finals"]+=1
                        fteam=" ".join(str(team_by.get((tid,pid),"") or "").split())
                        version=normalize_game_version((event_by.get(tid) or {}).get("game_version"))
                        if self._is_wildcard_team(fteam,version):
                            ps[pid]["wc_finals"]+=1
                        # Drużyna Sezonu teaser may show finals, but not titles. Count
                        # at most one final appearance per club per tournament.
                        if fteam and not (version=="FC26" and self._is_helper_team(fteam)):
                            team_final_tournaments[self._norm_team_name(fteam)].add(tid)

        for m in matches:
            tid=str(m["tournament_id"]);h=str(m.get("home_player_id") or "");a=str(m.get("away_player_id") or "")
            if not h or not a:continue
            raw_hs,raw_ass=int(m["home_score"]),int(m["away_score"]); hs,ass=_awards_real_score(m); stage=str(m.get("stage") or "")
            rh=self._result_for_player(m,h);ra=self._result_for_player(m,a)
            # Rywalizacja Sezonu deliberately ignores standalone 1 VS 1. It is a
            # season-long tournament rivalry, while duels keep their own ranking.
            rec=None
            if tid in tournament_ids:
                k=tuple(sorted((h,a)));rec=pair[k];rec["n"]+=1;rec["names"]=(name_by.get(k[0],m.get("home_name") or "?"),name_by.get(k[1],m.get("away_name") or "?"))
                rk=self._result_for_player(m,k[0])
                if rk=="W":rec["aw"]+=1
                elif rk=="L":rec["bw"]+=1
                else:rec["d"]+=1
                if h==k[0]:rec["goals_a"]+=hs;rec["goals_b"]+=ass
                else:rec["goals_a"]+=ass;rec["goals_b"]+=hs
                importance_weight=4 if stage in ("FINAL","RESET_FINAL") else (3 if stage in ("SF","WB_FINAL","LB_FINAL") else (2 if stage in ("QF","BARRAGE","WB","LB") else 0))
                if importance_weight:
                    rec["important_matches"]+=1;rec["importance_points"]+=importance_weight
                if stage in ("FINAL","RESET_FINAL"):rec["finals"]+=1
                elif stage in ("SF","WB_FINAL","LB_FINAL"):rec["semifinals"]+=1
                elif stage in ("QF","BARRAGE","WB","LB"):rec["knockouts"]+=1
                if rk=="W":rec["stage_wins_a"][importance_weight]+=1
                elif rk=="L":rec["stage_wins_b"][importance_weight]+=1
                if m.get("home_penalties") is not None and m.get("away_penalties") is not None:rec["penalty_matches"]+=1
                # Direct-H2H cards are the final sporting tie-break inside a selected rivalry.
                for _pe in moty_events_by_match.get((tid,int(m.get("match_no") or 0)),[]):
                    _et=str(_pe.get("event_type") or "");_actor=str(_pe.get("actor_player_id") or "")
                    _fp=1 if _et=="yellow_card" else (3 if _et=="red_card" else 0)
                    if not _fp:continue
                    if _actor==k[0]:rec["fairplay_a"]+=_fp
                    elif _actor==k[1]:rec["fairplay_b"]+=_fp
            # Team awards/rating use the on-pitch score.  The technical +1 in a DE
            # Grand Final decides the player's match but does not give the CLUB a win.
            home_team_result=self._team_result_from_score(hs,ass,True)
            away_team_result=self._team_result_from_score(hs,ass,False)
            _team_version=normalize_game_version((event_by.get(tid) or {}).get("game_version"))
            for pid,team,gf,ga,r in ((h,m.get("home_team"),hs,ass,home_team_result),(a,m.get("away_team"),ass,hs,away_team_result)):
                team=" ".join(str(team or "").split())
                if team:
                    if _team_version=="FC26" and self._is_helper_team(team):
                        continue
                    nt=self._norm_team_name(team);tr=teamagg[nt];tr["display"]=tr["display"] or team;tr["m"]+=1;tr["gf"]+=gf;tr["ga"]+=ga;tr[{"W":"w","D":"d","L":"l"}[r]]+=1
            if tid not in tournament_ids:continue
            stages_by_player_tournament[(tid,h)].add(stage); stages_by_player_tournament[(tid,a)].add(stage)

            # Optional Summary layer. Only trusted HOME/AWAY-mapped snapshots are
            # aggregated; missing values are ignored rather than treated as zero.
            _sm=summary_by_match.get((tid,int(m.get("match_no") or 0)))
            if _sm and bool((_sm.get("stats") or {}).get("usable_for_awards")):
                _sstats=_sm.get("stats") or {}; _home=_sstats.get("home") or {}; _away=_sstats.get("away") or {}
                def _num(_v):
                    try:
                        if _v is None or isinstance(_v,bool):return None
                        return float(_v)
                    except Exception:return None
                _feature={};_any=False
                for _pid,_mine,_opp,_gf,_result in ((h,_home,_away,hs,rh),(a,_away,_home,ass,ra)):
                    _sp=summary_ps[_pid]
                    _xgf=_num(_mine.get("expected_goals"));_xga=_num(_opp.get("expected_goals"))
                    if _xgf is not None and _xga is not None:
                        _sp["xg_for"]+=_xgf;_sp["xg_against"]+=_xga;_sp["goals_for_xg"]+=float(_gf);_sp["xg_n"]+=1;_any=True
                        # Złodziej Meczów: wygrana mimo niższego xG. Małe różnice
                        # <0.25 traktujemy jako statystyczny szum, większe kradzieże
                        # dostają 1/2/3 pkt zgodnie z ustalonym progiem.
                        if _result=="W":
                            _deficit=float(_xga)-float(_xgf)
                            _steal=3 if _deficit>=1.0 else (2 if _deficit>=.50 else (1 if _deficit>=.25 else 0))
                            if _steal:
                                _sp["steal_points"]+=_steal;_sp["steal_wins"]+=1
                    _shf=_num(_mine.get("shots"));_sha=_num(_opp.get("shots"))
                    if _shf is not None and _sha is not None:
                        _sp["shots_for"]+=_shf;_sp["shots_against"]+=_sha;_sp["shots_n"]+=1;_any=True
                    _sof=_num(_mine.get("shots_on_target"));_soa=_num(_opp.get("shots_on_target"))
                    if _sof is not None and _soa is not None:
                        _sp["sot_for"]+=_sof;_sp["sot_against"]+=_soa;_sp["sot_n"]+=1;_any=True
                    _pos=_num(_mine.get("possession"))
                    if _pos is not None:
                        _sp["possession"]+=_pos;_sp["possession_n"]+=1;_any=True
                    _fouls=_num(_mine.get("fouls"))
                    if _fouls is not None:
                        _sp["fouls"]+=_fouls;_sp["fouls_n"]+=1;_any=True
                if _any:
                    summary_ps[h]["summary_matches"]+=1;summary_ps[a]["summary_matches"]+=1
                _hxg=_num(_home.get("expected_goals"));_axg=_num(_away.get("expected_goals"))
                if _hxg is not None and _axg is not None:_feature["total_xg"]=_hxg+_axg
                _hsh=_num(_home.get("shots"));_ash=_num(_away.get("shots"))
                if _hsh is not None and _ash is not None:_feature["total_shots"]=_hsh+_ash
                _hso=_num(_home.get("shots_on_target"));_aso=_num(_away.get("shots_on_target"))
                if _hso is not None and _aso is not None:_feature["total_sot"]=_hso+_aso
                if _feature:
                    summary_match_features[(tid,int(m.get("match_no") or 0))]=_feature
                    _xgv=min(max(float(_feature.get("total_xg") or 0.0),0.0)/6.0,1.0) if "total_xg" in _feature else 0.0
                    _shv=min(max(float(_feature.get("total_shots") or 0.0),0.0)/30.0,1.0) if "total_shots" in _feature else 0.0
                    _sbonus=_xgv*.05+_shv*.03
                    for _pid in (h,a):
                        summary_ps[_pid]["spectacle_bonus_sum"]+=_sbonus
                        summary_ps[_pid]["spectacle_n"]+=1

            for pid,team,gf,ga,r in ((h,m.get("home_team"),hs,ass,rh),(a,m.get("away_team"),ass,hs,ra)):
                v=ps[pid];v["m"]+=1;v["gf"]+=gf;v["ga"]+=ga;v["clean_sheets"]+=int(ga==0);v[{"W":"w","D":"d","L":"l"}[r]]+=1
                pts=3 if r=="W" else (1 if r=="D" else 0);v["result_points"].append((pts,gf-ga))
                debut_seq[pid].append({"tid":tid,"stage":stage,"result":r,"pts":pts,"gf":gf,"ga":ga})
                tr=v["t_results"][tid];tr["m"]+=1;tr["pts"]+=pts;tr["gf"]+=gf;tr["ga"]+=ga
                team=" ".join(str(team or "").split())
                version=normalize_game_version((event_by.get(tid) or {}).get("game_version"))
                if team:
                    # Real is only a helper in FC26 and must stay outside team-based Awards.
                    # In FC27 it is a normal wheel club and counts exactly like every other club.
                    if not (version=="FC26" and self._is_helper_team(team)):
                        nt=self._norm_team_name(team);tv=v["teams"][nt];tv["m"]+=1;tv["gf"]+=gf;tv["ga"]+=ga;tv["w"]+=int(r=="W")
                    if self._is_wildcard_team(team,version):v["wc_m"]+=1;v["wc_w"]+=int(r=="W");v["wc_gf"]+=gf;v["wc_ga"]+=ga
                if stage in clutch_stages:
                    v["clutch_m"]+=1;v["clutch_w"]+=int(r=="W")
                    _cs=v["clutch_by_stage"][stage];_cs["m"]+=1;_cs["w"]+=int(r=="W")
                if r=="W":
                    margin=gf-ga;v["max_margin"]=max(v["max_margin"],margin);v["big_wins"]+=int(margin>=3);v["one_goal_wins"]+=int(margin==1)
                if r=="L":v["narrow_losses"]+=int((ga-gf)==1 or m.get("home_penalties") is not None)
                _has_pens=m.get("home_penalties") is not None and m.get("away_penalties") is not None
                if abs(gf-ga)==1 or _has_pens:v["nerve_matches"]+=1
                if _has_pens:v["pen"]+=1;v["pen_w"]+=int(m.get("winner_player_id")==pid)
            # Mecz Sezonu: wynik końcowy jest ważniejszy niż sama etykieta fazy.
            # W rankingu dominują (1) bliskość meczu i (2) realna stawka / ryzyko odpadnięcia.
            # Ranga fazy i liczba goli są tylko czynnikami pomocniczymi. Wartość score jest
            # wyłącznie techniczna do sortowania i nigdy nie jest pokazywana w UI.
            margin=abs(hs-ass)
            has_pens=m.get("home_penalties") is not None and m.get("away_penalties") is not None
            if has_pens:
                closeness=1.00; closeness_text="rozstrzygnięty po karnych"
            elif margin==0:
                closeness=1.00; closeness_text="remis"
            elif margin==1:
                closeness=1.00; closeness_text="różnica 1 gola"
            elif margin==2:
                # Dwa gole różnicy to już wyraźnie mniej emocji niż mecz na styku.
                # Sama wysoka stawka nie może wypchnąć zwykłego 2:0 nad 4:4 czy karne.
                closeness=.55; closeness_text="różnica 2 goli"
            elif margin==3:
                # Od tego miejsca oba wyniki są już wyraźne. Nie robimy ogromnej
                # przepaści między np. 4:1 i 7:3 — przy podobnej stawce bardziej
                # bramkowy 7:3 może być ciekawszym kandydatem do Meczu Sezonu.
                closeness=.25; closeness_text="różnica 3 goli"
            elif margin==4:
                closeness=.20; closeness_text="różnica 4 goli"
            else:
                closeness=.08; closeness_text=f"różnica {margin} goli"

            # Stakes answer the practical question: co oznaczała porażka w tym meczu?
            if stage in ("FINAL","RESET_FINAL"):
                stakes=1.00; stakes_text="mecz o tytuł"
            elif stage=="LB_FINAL":
                stakes=1.00; stakes_text="przegrany odpadał"
            elif stage in ("SF","QF","BARRAGE","LB"):
                stakes=.90; stakes_text="przegrany odpadał"
            elif stage=="WB_FINAL":
                stakes=.55; stakes_text="wysoka stawka, bez eliminacji"
            elif stage=="WB":
                stakes=.35; stakes_text="ważny mecz drabinki"
            else:
                stakes=.15; stakes_text="faza ligowa / grupowa"

            rank_value={
                "FINAL":1.00,"RESET_FINAL":1.00,"LB_FINAL":.86,"WB_FINAL":.80,"SF":.80,
                "QF":.60,"BARRAGE":.60,"LB":.46,"WB":.42
            }.get(stage,.20)
            stage_text={
                "FINAL":"finał","RESET_FINAL":"finał resetowy","LB_FINAL":"finał Loser Bracket",
                "WB_FINAL":"finał Winners Bracket","SF":"półfinał","QF":"ćwierćfinał",
                "BARRAGE":"baraż","LB":"Loser Bracket","WB":"Winners Bracket",
                "GROUP":"faza grupowa","L":"liga"
            }.get(stage,stage or "mecz")
            goals_value=min(hs+ass,8)/8.0

            # Mecz Sezonu: zgodnie z balansem ustalonym dla Awards. Nadal nie pokazujemy
            # punktów technicznych w UI — użytkownik widzi wyłącznie wynik i uzasadnienie.
            # Pula turnieju ma tylko lekki wpływ: +0.01 do technicznego score za każde
            # pełne 100 zł wpłat w danym FIFA Night, maksymalnie +0.04. Dzięki temu
            # 120 zł daje +0.012, 210 zł +0.021, 250 zł +0.025. Nie uwzględniamy
            # przeniesionego jackpotu — liczą się wyłącznie bieżące wpłaty uczestników.
            penalties_drama=1.0 if has_pens else 0.0
            finance_event=finance_by_tid.get(tid) or {}
            cash_pot_cents=max(0,int(finance_event.get("contribution_cents") or 0))
            cash_bonus=min(cash_pot_cents/1_000_000.0,.04)

            # Mały bonus Meczu Sezonu za PRAWDZIWY przebieg spotkania. Liczymy go
            # wyłącznie, gdy komplet realnych goli da się odtworzyć z match_events.
            # Dzięki temu np. naprzemienne 4:3 jest trochę wyżej niż 4:0 -> 4:3,
            # ale przebieg nie może przykryć wyniku, stawki ani rangi meczu.
            drama_bonus=0.0; drama_text=[]
            _goal_types={"normal_goal","penalty_goal","own_goal"}
            _mk=(tid,int(m.get("match_no") or 0))
            _goals=[e for e in moty_events_by_match.get(_mk,[])
                    if str(e.get("event_type") or "") in _goal_types
                    and not int(e.get("synthetic_de") or 0)
                    and str(e.get("credited_player_id") or "") in (h,a)]
            if len(_goals)==hs+ass and _goals:
                _goals=sorted(_goals,key=lambda e:(int(e.get("event_order") or 10**9),int(e.get("minute") or 0),int(e.get("stoppage") or 0)))
                _score={h:0,a:0}; _last_non_tied=None; _last_scorer=None
                _equalizers=0; _lead_changes=0; _alternations=0
                for _ge in _goals:
                    _pid=str(_ge.get("credited_player_id") or "")
                    if _last_scorer and _pid!=_last_scorer:_alternations+=1
                    _last_scorer=_pid
                    _score[_pid]+=1
                    if _score[h]==_score[a]:
                        if _score[h]>0:_equalizers+=1
                    else:
                        _leader=h if _score[h]>_score[a] else a
                        if _last_non_tied and _leader!=_last_non_tied:_lead_changes+=1
                        _last_non_tied=_leader
                _alt_ratio=_alternations/max(1,len(_goals)-1)
                drama_bonus=min(.06,_equalizers*.010+_lead_changes*.015+_alt_ratio*.025)
                if _alt_ratio>=.65 and len(_goals)>=4:drama_text.append("wymiana ciosów")
                if _equalizers:drama_text.append(f"{_equalizers} wyrównania")
                if _lead_changes:drama_text.append(f"{_lead_changes} zmiany prowadzenia")

            if rec is not None:
                # Small rivalry-drama layer, capped later at +10 for the whole pair.
                # It can separate otherwise similar rivalries but never dominate H2H volume/balance/stakes.
                _pair_drama=0.0
                if has_pens:_pair_drama+=1.5
                elif margin<=1:_pair_drama+=.75
                elif margin==2:_pair_drama+=.25
                _pair_drama+=min(1.25,drama_bonus/.06*1.25) if drama_bonus>0 else 0.0
                rec["drama_raw"]+=_pair_drama

            # Summary has a deliberately small Match of the Year bonus. A lively
            # statistical match can edge another similar candidate, but cannot
            # overpower score drama, elimination stakes or a final.
            _sf=summary_match_features.get(_mk) or {}
            _sxg=min(max(float(_sf.get("total_xg") or 0.0),0.0)/6.0,1.0) if "total_xg" in _sf else 0.0
            _ssh=min(max(float(_sf.get("total_shots") or 0.0),0.0)/30.0,1.0) if "total_shots" in _sf else 0.0
            summary_bonus=min(.04,_sxg*.024+_ssh*.016)
            match_score=(
                closeness*.35
                + goals_value*.22
                + stakes*.18
                + rank_value*.13
                + penalties_drama*.12
                + cash_bonus
                + drama_bonus
                + summary_bonus
            )

            # Najbardziej Widowiskowy Gracz bazuje na charakterze KAŻDEGO meczu, nie na
            # randze fazy ani wyniku gracza. Dzięki temu nie jest kopią Gracza Sezonu.
            spectacle_match=closeness*.45 + goals_value*.40 + penalties_drama*.15
            for pid in (h,a):
                ps[pid]["spectacle_scores"].append(spectacle_match)
                ps[pid]["spectacle_goals"]+=hs+ass
                ps[pid]["spectacle_pens"]+=int(has_pens)

            reason_parts=[stage_text,closeness_text,stakes_text,f"{hs+ass} goli"]
            reason_parts.extend(drama_text)
            if "total_xg" in _sf:reason_parts.append(f"xG {_sf['total_xg']:.2f}")
            if "total_shots" in _sf:reason_parts.append(f"{int(_sf['total_shots'])} strzałów")
            if raw_hs!=hs or raw_ass!=ass:
                reason_parts.append("techniczne 1:0 pominięte")
            if cash_pot_cents>0:
                cash_pot_pln=cash_pot_cents/100.0
                cash_txt=f"{cash_pot_pln:.0f} zł" if cash_pot_pln.is_integer() else f"{cash_pot_pln:.2f} zł"
                reason_parts.append(f"pula {cash_txt}")
            if has_pens:
                reason_parts.append(f"karne {m.get('home_penalties')}:{m.get('away_penalties')}")
            _winner_pid=str(m.get("winner_player_id") or "")
            _loser_pid=(a if _winner_pid==h else (h if _winner_pid==a else None))
            match_candidates.append({
                "id":f"{tid}:{m['match_no']}",
                "name":f"{m.get('home_name')} {raw_hs}:{raw_ass} {m.get('away_name')}",
                "score":round(match_score,6),
                "reason":" • ".join(reason_parts),
                "participant_ids":[h,a],
                "home_player_id":h,"away_player_id":a,"home_name":m.get("home_name"),"away_name":m.get("away_name"),
                "home_score":int(raw_hs),"away_score":int(raw_ass),"stage":stage,"stage_label":stage_text,
                "stakes_label":stakes_text,"cash_pot_pln":round(cash_pot_cents/100.0,2),
                "home_penalties":m.get("home_penalties"),"away_penalties":m.get("away_penalties"),
                "winner_player_id":_winner_pid or None,"winner_name":name_by.get(_winner_pid) if _winner_pid else None,
                "loser_player_id":_loser_pid,"loser_name":name_by.get(_loser_pid) if _loser_pid else None,
                "real_goals":int(hs+ass),"drama_text":list(drama_text),
                "summary_total_xg":(_sf.get("total_xg") if "total_xg" in _sf else None),
                "summary_total_shots":(_sf.get("total_shots") if "total_shots" in _sf else None),
            })
        # tournament champion clubs
        for e in events:
            tid=str(e["id"]);champ=str(e.get("champion_player_id") or "")
            if tid in tournament_ids and champ:
                team=team_by.get((tid,champ),"");nt=self._norm_team_name(team)
                version=normalize_game_version((event_by.get(tid) or {}).get("game_version"))
                if version=="FC26" and self._is_helper_team(team):
                    continue
                if nt:teamagg[nt]["display"]=teamagg[nt]["display"] or team;teamagg[nt]["titles"]+=1
        # Scorers:
        # - scorer_totals: concrete EA FC footballer across all official matches (Supersnajper)
        # - scorer_by_player: concrete footballer + FIFA Night participant controlling him (Król Strzelców)
        scorer_totals=defaultdict(int)
        scorer_display={}
        scorer_players=defaultdict(set)
        scorer_hattricks=defaultdict(int)
        scorer_goals_by_match=defaultdict(lambda:defaultdict(int))
        scorer_by_player=defaultdict(int)
        scorer_pair_display={}
        scorer_pair_teams=defaultdict(set)
        scorer_pair_team_display=defaultdict(set)
        scorer_pair_hattricks=defaultdict(int)
        canonical_cache={}  # Per calculation only; no stale results across writes.
        for r in scorer_rows:
            m=match_map.get((str(r["tournament_id"]),int(r["match_no"])))
            if not m:continue
            scorer=" ".join(str(r.get("scorer_name") or "").split())
            goals=int(r.get("goals") or 0)
            if not scorer or goals<=0:continue
            side=str(r.get("side") or "")
            side_team=m.get("home_team") if side=="home" else m.get("away_team")
            side_team=" ".join(str(side_team or "").split())
            version=normalize_game_version((event_by.get(str(r["tournament_id"])) or {}).get("game_version"))
            cache_key=(version,side_team,scorer)
            if cache_key not in canonical_cache:
                canonical=self._seed_canonical_scorer_name(side_team,scorer) if side_team else None
                if not canonical and side_team:
                    nt=self._norm_team_name(side_team); nr=self._norm_scorer_name(scorer)
                    remembered=alias_by_key.get((version,nt,nr))
                    if remembered:
                        canonical=str(remembered.get("canonical_name") or scorer)
                    else:
                        rows=roster_by_team.get((version,nt)) or legacy_by_team.get(nt,[])
                        resolved=self._resolve_footballer_candidates(scorer,rows)
                        if resolved.get("status") in {"exact","auto"}:
                            canonical=str(resolved.get("name") or scorer)
                canonical_cache[cache_key]=canonical or scorer
            canonical=canonical_cache[cache_key]
            sn=self._norm_scorer_name(canonical)
            scorer_totals[sn]+=goals
            # Prefer a canonical full roster name over a historical abbreviation.
            old_display=scorer_display.get(sn)
            if old_display is None or ('.' in str(old_display) and '.' not in canonical):
                scorer_display[sn]=canonical
            scorer_goals_by_match[sn][(str(r["tournament_id"]),int(r["match_no"]))]+=goals
            if goals>=3:scorer_hattricks[sn]+=1
            if str(r["tournament_id"]) in tournament_ids:
                pid=m.get("home_player_id") if str(r.get("side"))=="home" else m.get("away_player_id")
                if pid:
                    pid=str(pid)
                    scorer_players[sn].add(pid)
                    pair_key=(pid,sn)
                    scorer_by_player[pair_key]+=goals
                    scorer_pair_display.setdefault(pair_key,canonical)
                    side_team=m.get("home_team") if str(r.get("side"))=="home" else m.get("away_team")
                    side_team=" ".join(str(side_team or "").split())
                    if side_team:
                        scorer_pair_teams[pair_key].add(self._norm_team_name(side_team))
                        scorer_pair_team_display[pair_key].add(side_team)
                    if goals>=3:
                        scorer_pair_hattricks[pair_key]+=1

        # New-era event rankings. These use only detailed match_events from official
        # tournament matches; old matches without a visual event timeline are not
        # treated as zeroes. 1v1 is intentionally excluded from annual FIFA Night
        # Awards/Rankings, consistently with the tournament-based player categories.
        event_rank=defaultdict(lambda:{"penalties_awarded":0,"penalty_goals":0,"penalty_misses":0,"own_goals":0,"first_goals":0,"shootouts":0})
        first_goal_by_match={}
        for e in detailed_event_rows:
            tid=str(e.get("tournament_id") or "")
            if tid not in tournament_ids:
                continue
            et=str(e.get("event_type") or "")
            actor=str(e.get("actor_player_id") or "")
            credited=str(e.get("credited_player_id") or "")
            synthetic=int(e.get("synthetic_de") or 0)
            if actor and et in ("penalty_goal","penalty_miss"):
                event_rank[actor]["penalties_awarded"]+=1
            if credited and et=="penalty_goal" and not synthetic:
                event_rank[credited]["penalty_goals"]+=1
            if actor and et=="penalty_miss":
                event_rank[actor]["penalty_misses"]+=1
            if actor and et=="own_goal" and not synthetic:
                event_rank[actor]["own_goals"]+=1
            if et in ("normal_goal","penalty_goal","own_goal") and credited and not synthetic:
                mk=(tid,int(e.get("match_no") or 0))
                order=int(e.get("event_order") or 10**9)
                prev=first_goal_by_match.get(mk)
                if prev is None or order<prev[0]:
                    first_goal_by_match[mk]=(order,credited)
        for _mk,(_order,pid) in first_goal_by_match.items():
            if pid:
                event_rank[pid]["first_goals"]+=1

        # Penaldo also rewards taking part in a post-draw penalty shoot-out.
        # One completed shoot-out = +1 point for each FIFA Night participant
        # involved in that match, regardless of who won the shoot-out.
        for m in matches:
            tid=str(m.get("tournament_id") or "")
            if tid not in tournament_ids:
                continue
            if m.get("home_penalties") is None or m.get("away_penalties") is None:
                continue
            for pid in (str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")):
                if pid:
                    event_rank[pid]["shootouts"]+=1

        # New Awards based on detailed EA FC timelines. Only matches with a saved
        # event timeline are used, so older matches are never silently treated as
        # zero cards / zero late goals.
        discipline=defaultdict(lambda:{"yellow":0,"red":0,"points":0})
        # EA FC 27 can collapse stoppage-time goals to a plain 90' marker on the
        # Events screen.  Therefore Król Końcówek must not rank players by a
        # supposedly exact 90+X minute that the source screen may not expose.
        late_stats=defaultdict(lambda:{"late_goals":0,"goals_90_marked":0})
        detailed_match_keys=set()
        detailed_events_by_match=defaultdict(list)
        for e in detailed_event_rows:
            tid=str(e.get("tournament_id") or "")
            if tid not in tournament_ids:
                continue
            mk=(tid,int(e.get("match_no") or 0))
            detailed_match_keys.add(mk)
            detailed_events_by_match[mk].append(e)
            et=str(e.get("event_type") or "")
            actor=str(e.get("actor_player_id") or "")
            credited=str(e.get("credited_player_id") or "")
            synthetic=int(e.get("synthetic_de") or 0)
            if actor and et=="yellow_card":
                discipline[actor]["yellow"]+=1;discipline[actor]["points"]+=1
            elif actor and et=="red_card":
                discipline[actor]["red"]+=1;discipline[actor]["points"]+=3
            # Król Końcówek: only goals actually credited to a footballer. Own goals
            # and the technical DE goal do not create a late-goal achievement.
            if credited and et in ("normal_goal","penalty_goal") and not synthetic:
                minute=int(e.get("minute") or 0)
                stoppage=int(e.get("stoppage") or 0)
                if minute>=85:
                    ls=late_stats[credited]
                    ls["late_goals"]+=1
                    # Count only rows displayed as minute 90. Extra-time goals at
                    # 105/120 are not "90+" goals. Exact +X is intentionally ignored.
                    if minute==90: ls["goals_90_marked"]+=1

        # Number of detailed matches per participant, needed for a fair Fair Play
        # denominator. A detailed match counts for both players even when one of
        # them received no card at all.
        detailed_matches_by_player=defaultdict(int)
        for mk in detailed_match_keys:
            m=match_map.get(mk)
            if not m: continue
            for pid in (str(m.get("home_player_id") or ""),str(m.get("away_player_id") or "")):
                if pid: detailed_matches_by_player[pid]+=1

        # Comeback King. Replay every fully reconstructed goal timeline for BOTH
        # participants. A comeback that ends in an on-pitch win gets full points.
        # Recovering to a draw gets half points; if that draw is then won on
        # penalties, the shoot-out winner gets full points while the loser keeps
        # the half-point comeback credit. This makes 0:2 -> 2:2 meaningful without
        # treating it exactly like 0:2 -> 3:2.
        comeback_stats=defaultdict(lambda:{"wins":0,"draw_comebacks":0,"points":0.0,"max_deficit":0,"from_deficits":defaultdict(int),"best_from_score":None,"best_final_score":None,"best_match_id":None})
        goal_types={"normal_goal","penalty_goal","own_goal"}
        def _comeback_base_points(deficit:int)->float:
            # 1,2,4,7,11... for a full comeback; draw credit is exactly 50%.
            return float(1+(deficit*(deficit-1))//2)
        for mk,evs in detailed_events_by_match.items():
            m=match_map.get(mk)
            if not m: continue
            h=str(m.get("home_player_id") or ""); a=str(m.get("away_player_id") or "")
            if not h or not a: continue
            hs,ass=_awards_real_score(m)
            goals=[e for e in evs if str(e.get("event_type") or "") in goal_types
                   and not int(e.get("synthetic_de") or 0) and str(e.get("credited_player_id") or "")]
            # Never infer missing goals from the final score.
            if len(goals)!=(hs+ass): continue
            goals=sorted(goals,key=lambda e:(int(e.get("event_order") or 10**9),int(e.get("minute") or 0),int(e.get("stoppage") or 0)))
            score={h:0,a:0}
            max_deficit={h:0,a:0}; max_deficit_score={h:None,a:None}
            for e in goals:
                pid=str(e.get("credited_player_id") or "")
                if pid in score: score[pid]+=1
                for pid0,other in ((h,a),(a,h)):
                    deficit=score.get(other,0)-score.get(pid0,0)
                    if deficit>max_deficit[pid0]:
                        max_deficit[pid0]=deficit
                        max_deficit_score[pid0]=(score.get(pid0,0),score.get(other,0))
            shootout_winner=str(m.get("winner_player_id") or "") if hs==ass else ""
            for pid0,other in ((h,a),(a,h)):
                deficit=int(max_deficit.get(pid0) or 0)
                if deficit<=0: continue
                on_pitch_win=(hs>ass if pid0==h else ass>hs)
                on_pitch_draw=(hs==ass)
                if not on_pitch_win and not on_pitch_draw:
                    continue
                full=on_pitch_win or (on_pitch_draw and shootout_winner==pid0)
                multiplier=1.0 if full else 0.5
                pts=_comeback_base_points(deficit)*multiplier
                cs=comeback_stats[pid0]
                cs["points"]+=pts
                if full: cs["wins"]+=1
                else: cs["draw_comebacks"]+=1
                cs["from_deficits"][deficit]+=1
                if deficit>int(cs.get("max_deficit") or 0):
                    cs["max_deficit"]=deficit
                    pf=hs if pid0==h else ass;of=ass if pid0==h else hs
                    cs["best_from_score"]=(f"{max_deficit_score[pid0][0]}:{max_deficit_score[pid0][1]}" if max_deficit_score[pid0] else None)
                    cs["best_final_score"]=f"{pf}:{of}"
                    cs["best_match_id"]=f"{mk[0]}:{mk[1]}"

        def pc(pid,v):return round(v["w"]/v["m"]*100,1) if v["m"] else 0.0
        def _summary_strength(pid: str, metric_n: int) -> float:
            """Coverage/sample dampener for optional Summary data.

            Full force requires both broad season coverage and roughly ten parsed
            matches. Old matches without Summary are neutral, never treated as zero.
            """
            total=max(1,int(ps.get(pid,{}).get("m") or 0))
            n=max(0,int(metric_n or 0))
            return min(1.0,n/total)*min(1.0,n/10.0)
        def _summary_avg(pid: str, key: str, nkey: str) -> float | None:
            sp=summary_ps.get(pid) or {};n=int(sp.get(nkey) or 0)
            return (float(sp.get(key) or 0.0)/n) if n>0 else None
        def cand(pid,score,reason,**extra):
            out={"id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(float(score),2),"reason":reason}
            out.update(extra)
            return out
        def top(items,n=5):
            if any("_sort" in x for x in items):
                ranked=sorted(items,key=lambda x:x.get("_sort",()),reverse=True)[:n]
            else:
                ranked=sorted(items,key=lambda x:(float(x.get("score") or 0),str(x.get("name") or "")),reverse=True)[:n]
            return [{k:v for k,v in x.items() if k!="_sort"} for x in ranked]
        cats=[]
        def add(key,title,desc,items,award=True,secondary=None):
            cats.append({
                "key":key,
                "title":title,
                "engraving":AWARD_ENGRAVINGS.get(str(key)),
                "description":desc,
                "award":award,
                "candidates":top(items),
                "secondary":secondary,
            })

        # 1 player of year
        items=[]
        for pid,v in ps.items():
            if v["m"]<5:continue
            wp=pc(pid,v);cl=(v["clutch_w"]/v["clutch_m"]*100 if v["clutch_m"] else 0);gdpm=(v["gf"]-v["ga"])/v["m"]
            # Frekwencja sama w sobie nie daje punktów. Tytuły i finały zostają
            # absolutnymi osiągnięciami sezonu, ale nie dokładamy już +1 za każdy start.
            score=v["titles"]*27+v["finals"]*14+wp*.28+cl*.11+gdpm*4
            reason=f"{v['titles']} tytuł(y), {v['finals']} finał(y), W% {wp}, bilans {v['gf']}:{v['ga']}"
            sp=summary_ps.get(pid) or {};xn=int(sp.get("xg_n") or 0)
            if xn>0:
                xgdpm=(float(sp.get("xg_for") or 0)-float(sp.get("xg_against") or 0))/xn
                strength=_summary_strength(pid,xn)
                score+=max(-1.5,min(1.5,xgdpm))*2.0*strength
                reason+=f" • xGD/mecz {xgdpm:+.2f} (Summary {xn}/{v['m']})"
            items.append(cand(pid,score,reason,
                matches=int(v["m"]),wins=int(v["w"]),draws=int(v["d"]),losses=int(v["l"]),
                titles=int(v["titles"]),finals=int(v["finals"]),win_pct=round(wp,1),
                gf=int(v["gf"]),ga=int(v["ga"]),gd=int(v["gf"]-v["ga"]),
                clutch_wins=int(v["clutch_w"]),clutch_matches=int(v["clutch_m"]),clutch_pct=round(cl,1),
                starts=len(participant_tournaments[pid]),
                summary_xgd_per_match=(round(xgdpm,2) if xn>0 else None),summary_matches=int(xn)
            ))
        add("player_year","🏆 Gracz Sezonu","Cały sezon w jednym miejscu: tytuły, finały, W%, bilans/mecz i najważniejsze mecze. Sama liczba startów nie daje punktów; Summary dodaje tylko lekki komponent xGD zależny od pokrycia. Minimum 5 oficjalnych meczów turniejowych.",items)

        items=[]
        for pid,v in ps.items():
            if v["m"]<5:continue
            gpm=v["gf"]/v["m"]
            big_win_rate=v["big_wins"]/v["m"]*100
            # Ofensywa ma mierzyć intensywność, nie sam wolumen sezonu.
            # Łączne gole i surowa liczba wysokich zwycięstw nie dają już punktów.
            base=gpm*22+big_win_rate*.22+min(v["max_margin"],6)*1.5
            score=base;reason=f"{gpm:.2f} gola/mecz • {big_win_rate:.1f}% meczów wygranych 3+ • największa wygrana +{v['max_margin']}"
            sp=summary_ps.get(pid) or {}
            xn=int(sp.get("xg_n") or 0);shn=int(sp.get("shots_n") or 0);son=int(sp.get("sot_n") or 0)
            if xn>0:
                xgpm=float(sp.get("xg_for") or 0)/xn;score+=min(xgpm,4.0)*1.5*_summary_strength(pid,xn);reason+=f" • xG {xgpm:.2f}/m"
            if shn>0:
                shpm=float(sp.get("shots_for") or 0)/shn;score+=min(shpm,20.0)*.12*_summary_strength(pid,shn);reason+=f" • strzały {shpm:.1f}/m"
            # SOT nie jest składnikiem rankingu: z Summary ufamy xG i liczbie strzałów,
            # ale nie wyliczamy celnych strzałów z shot accuracy.
            items.append(cand(pid,score,reason,
                matches=int(v["m"]),goals=int(v["gf"]),goals_per_match=round(gpm,2),
                big_wins=int(v["big_wins"]),big_win_pct=round(big_win_rate,1),max_margin=int(v["max_margin"]),
                xg_per_match=(round(float(sp.get("xg_for") or 0)/xn,2) if xn>0 else None),
                shots_per_match=(round(float(sp.get("shots_for") or 0)/shn,1) if shn>0 else None),
                sot_per_match=(round(float(sp.get("sot_for") or 0)/son,1) if son>0 else None)
            ))
        add("offensive","🔥 Ofensywny Gracz Sezonu","Dla tych, którzy nie lubią wygrywać 1:0. Liczymy przede wszystkim gole/mecz i odsetek wysokich zwycięstw; Summary dodaje kontrolowany bonus za xG i strzały/mecz. Minimum 5 oficjalnych meczów turniejowych.",items)

        items=[]
        for pid,v in ps.items():
            if v["m"]<5:continue
            ga_pm=v["ga"]/v["m"];cs_rate=v["clean_sheets"]/v["m"]*100
            # Zero punktów za samą liczbę rozegranych meczów i zero surowego bonusu
            # za każde clean sheet. Liczy się jakość defensywy na mecz.
            score=110-ga_pm*28+cs_rate*.28
            reason=f"{ga_pm:.2f} gola straconego/mecz • {cs_rate:.1f}% czystych kont • {v['m']} meczów"
            sp=summary_ps.get(pid) or {};xn=int(sp.get("xg_n") or 0)
            if xn>0:
                xgapm=float(sp.get("xg_against") or 0)/xn
                score+=max(-1.5,min(1.5,2.0-xgapm))*4.0*_summary_strength(pid,xn)
                reason+=f" • xGA {xgapm:.2f}/m (Summary {xn}/{v['m']})"
            items.append(cand(pid,score,reason,
                matches=int(v["m"]),ga=int(v["ga"]),ga_per_match=round(ga_pm,2),
                clean_sheets=int(v["clean_sheets"]),clean_sheet_pct=round(cs_rate,1),
                xga_per_match=(round(float(sp.get("xg_against") or 0)/xn,2) if xn>0 else None),summary_matches=int(xn)
            ))
        add("defense","🧱 Beton Sezonu","Tu liczy się jakość defensywy na mecz: gole stracone/mecz i procent czystych kont. Summary dodaje kontrolowany komponent xGA; sama liczba rozegranych meczów nie daje punktów. Minimum 5 oficjalnych meczów turniejowych.",items)
        items=[]
        for pid,v in ps.items():
            if v["clutch_m"]<5:continue
            clutch_pct=v["clutch_w"]/v["clutch_m"]*100
            # Korekta Beta(3,3): małe próbki są delikatnie ściągane do 50%,
            # dzięki czemu 5/5 nie dostaje automatycznej przewagi nad bardzo mocnym 12/14.
            adjusted=(v["clutch_w"]+3)/(v["clutch_m"]+6)*100
            items.append(cand(pid,adjusted,f"{v['clutch_w']}/{v['clutch_m']} clutch • skuteczność {clutch_pct:.1f}%",
                    clutch_wins=int(v["clutch_w"]),clutch_matches=int(v["clutch_m"]),clutch_pct=round(clutch_pct,1),
                    clutch_adjusted_pct=round(adjusted,1),finals=int(v["finals"]),titles=int(v["titles"]),
                    clutch_by_stage={k:{"m":int(x["m"]),"w":int(x["w"])} for k,x in v["clutch_by_stage"].items()}))
        add("clutch","🎯 Clutch Player Sezonu","Najważniejsza jest skuteczność w meczach bez marginesu błędu. Ranking uwzględnia też wielkość próbki, żeby kilka pojedynczych zwycięstw nie dawało automatycznej przewagi. Winners Bracket daje jeszcze drugie życie, więc tu nie wchodzi. Minimum 5 meczów clutch.",items)
        items=[cand(
            pid,
            (v["wc_w"]/v["wc_m"]*100)+((v["wc_gf"]-v["wc_ga"])/v["wc_m"])*5+v["wc_titles"]*18+v["wc_finals"]*7,
            f"WC: {v['wc_w']}/{v['wc_m']} W • bilans {v['wc_gf']}:{v['wc_ga']} • {v['wc_finals']} finał(y) WC • {v['wc_titles']} tytuł(y) WC"
        ) for pid,v in ps.items() if v["wc_m"]>=3]
        add("wildcards","🎲 Król Wild Cardów","Nie każdy Wild Card jest ryzykiem. U niektórych zamienia się w specjalność.",items,award=False)
        items=[]
        for pid,v in ps.items():
            seq=v["result_points"]
            if len(seq)<5:continue
            mid=len(seq)//2;early=seq[:mid];late=seq[mid:]
            epts=sum(x[0] for x in early)/len(early);lpts=sum(x[0] for x in late)/len(late);egd=sum(x[1] for x in early)/len(early);lgd=sum(x[1] for x in late)/len(late)
            items.append(cand(pid,(lpts-epts)*30+(lgd-egd)*10,f"punkty/mecz {epts:.2f} → {lpts:.2f} • bilans bramek/mecz {egd:+.2f} → {lgd:+.2f}",
                matches=int(v["m"]),win_pct=pc(pid,v),early_points_per_match=round(epts,2),late_points_per_match=round(lpts,2),
                early_gd_per_match=round(egd,2),late_gd_per_match=round(lgd,2)))
        add("progress","📈 Największy Progres","Kto zaczął sezon jednym graczem, a kończy go jak zupełnie inny zawodnik? Minimum 5 oficjalnych meczów turniejowych.",items)
        items=[]
        for pid,v in ps.items():
            vals=v["spectacle_scores"]
            if len(vals)<5:continue
            avg=sum(vals)/len(vals)
            spectacular=sum(1 for x in vals if x>=.75)
            spectacular_rate=spectacular/len(vals)
            score=avg*80+spectacular_rate*20
            avg_goals=v["spectacle_goals"]/len(vals)
            reason=f"{avg_goals:.2f} gola/mecz w jego spotkaniach • {spectacular}/{len(vals)} bardzo widowiskowych • {v['spectacle_pens']} mecz(e) z karnymi"
            sp=summary_ps.get(pid) or {};sn=int(sp.get("spectacle_n") or 0)
            if sn>0:
                sbavg=float(sp.get("spectacle_bonus_sum") or 0.0)/sn
                score+=sbavg*80*_summary_strength(pid,sn)
                xgn=int(sp.get("xg_n") or 0);shn=int(sp.get("shots_n") or 0)
                extras=[]
                if xgn>0:extras.append(f"łączne xG {(float(sp.get('xg_for') or 0)+float(sp.get('xg_against') or 0))/xgn:.2f}/m")
                if shn>0:extras.append(f"strzały {(float(sp.get('shots_for') or 0)+float(sp.get('shots_against') or 0))/shn:.1f}/m")
                if extras:reason+=" • "+" • ".join(extras)+f" (Summary {sn}/{len(vals)})"
            items.append(cand(pid,score,reason,
                matches=len(vals),avg_goals=round(avg_goals,2),spectacular_matches=int(spectacular),
                penalty_matches=int(v["spectacle_pens"]),summary_matches=int(sn),
                summary_total_xg_per_match=(round((float(sp.get("xg_for") or 0)+float(sp.get("xg_against") or 0))/int(sp.get("xg_n") or 1),2) if int(sp.get("xg_n") or 0)>0 else None),
                summary_total_shots_per_match=(round((float(sp.get("shots_for") or 0)+float(sp.get("shots_against") or 0))/int(sp.get("shots_n") or 1),1) if int(sp.get("shots_n") or 0)>0 else None)
            ))
        add("spectacle","🎆 Najbardziej Widowiskowy Gracz","Jeśli gra, zwykle coś się dzieje. Gole, końcówki i karne pozostają rdzeniem; Summary delikatnie premiuje wysokie xG i liczbę strzałów. Minimum 5 meczów.",items)
        items=[]
        for pid,v in ps.items():
            vals=[tr["pts"]/tr["m"] for tr in v["t_results"].values() if tr["m"]]
            if len(vals)<3:continue
            avg=sum(vals)/len(vals);sd=statistics.pstdev(vals) if len(vals)>1 else 0
            items.append(cand(pid,avg*25-sd*14+len(vals),f"{len(vals)} turniejów • średnio {avg:.2f} pkt/mecz • odchylenie {sd:.2f}"))
        add("regular","🎯 Najbardziej Regularny","Forma bez większych wahań. Zwykle wiadomo, czego można się po nim spodziewać.",items,award=False)

        # Detailed-event Awards. These are official Award categories, unlike the
        # informational rankings below.
        items=[]
        for pid,v in discipline.items():
            if v["points"]<=0: continue
            items.append(cand(pid,v["points"],f"{v['points']} pkt dyscypliny • 🟨 {v['yellow']} • 🟥 {v['red']} (żółta = 1, czerwona = 3)"))
        add("sharpest","🪓 Najostrzejszy Gracz","Najwięcej ognia, walki i sytuacji, po których sędzia sięga do kieszeni.",items,award=False)

        items=[]
        for pid,v in late_stats.items():
            if v["late_goals"]<=0: continue
            # Denominator = mecze z zapisanym detailed Events, bo tylko w nich potrafimy
            # uczciwie wykryć gola 85+. Mały bonus za wolumen jest ograniczony do 8 goli.
            late_matches=int(detailed_matches_by_player.get(pid) or 0)
            if late_matches<=0: continue
            late_per_match=float(v["late_goals"])/late_matches
            score=(late_per_match*10)+min(int(v["late_goals"]),8)*.25
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),
                "score":round(score,4),
                "_sort":(round(score,4),round(late_per_match,4),int(v["late_goals"]),int(v["goals_90_marked"])),
                "reason":f"{late_per_match:.2f} gola 85+ / mecz • {v['late_goals']} łącznie • {v['goals_90_marked']} oznaczonych jako 90'",
                "matches":late_matches,"late_goals":int(v["late_goals"]),"late_goals_per_match":round(late_per_match,2),
                "goals_90plus":int(v["goals_90_marked"]),"latest_goal":None
            })
        add("late_king","⏰ Król Końcówek","Liczymy przede wszystkim średnią goli od 85. minuty na mecz ze szczegółowymi Events; łączna liczba takich goli daje tylko mały, ograniczony bonus.",items)

        items=[]
        for pid,v in comeback_stats.items():
            if float(v["points"])<=0: continue
            breakdown=", ".join(f"-{d}: {n}×" for d,n in sorted(v["from_deficits"].items(),reverse=True))
            best_transition=(f"{v.get('best_from_score')} → {v.get('best_final_score')}" if v.get("best_from_score") and v.get("best_final_score") else "—")
            points=float(v["points"]); points_txt=(str(int(points)) if points.is_integer() else str(points).replace('.',','))
            comeback_matches=int(v["wins"])+int(v["draw_comebacks"])
            all_matches=int(ps.get(pid,{}).get("m") or 0)
            if all_matches<=0: continue
            points_per_match=points/all_matches
            score=(points_per_match*10)+int(v["max_deficit"])*2.0
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(score,4),
                "_sort":(round(score,4),round(points_per_match,4),int(v["max_deficit"]),points),
                "reason":f"{points_per_match:.2f} pkt comebacku / mecz • {points_txt} pkt łącznie • max: {best_transition}",
                "comeback_wins":int(v["wins"]),"comeback_draws":int(v["draw_comebacks"]),"comeback_points":points,
                "comeback_points_per_match":round(points_per_match,2),"comeback_matches":comeback_matches,
                "best_comeback_from":v.get("best_from_score"),"best_comeback_final":v.get("best_final_score"),
                "best_comeback_match_id":v.get("best_match_id"),
                "comeback_breakdown":{str(k):int(n) for k,n in v["from_deficits"].items()},
                "matches":int(ps.get(pid,{}).get("m") or 0),
            })
        add("comeback_king","🔄 Comeback King","Liczymy średnią punktów comebacku na oficjalny mecz; największy odrobiony deficyt daje dodatkowy bonus jakościowy.",items)

        items=[]
        for pid,matches_n in detailed_matches_by_player.items():
            if matches_n<5: continue
            d=discipline[pid]; ppm=d["points"]/matches_n
            sp=summary_ps.get(pid) or {};fn=int(sp.get("fouls_n") or 0);foul_pm=(float(sp.get("fouls") or 0)/fn if fn>0 else None)
            fair_metric=ppm
            reason=f"{d['points']} pkt dyscypliny w {matches_n} meczach • {ppm:.2f} pkt/mecz • 🟨 {d['yellow']} • 🟥 {d['red']}"
            if foul_pm is not None:
                # Fouls are deliberately much weaker than actual cards.
                fair_metric+=min(foul_pm,8.0)*.03*_summary_strength(pid,fn)
                reason+=f" • {foul_pm:.2f} faulu/mecz (Summary {fn}/{matches_n})"
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),
                "score":round(100-fair_metric*20,4),"_sort":(-fair_metric,int(matches_n),-int(d["points"])),
                "reason":reason,"matches":int(matches_n),"discipline_points":int(d["points"]),
                "discipline_per_match":round(ppm,2),"yellow":int(d["yellow"]),"red":int(d["red"]),
                "fouls_total":(int(round(float(sp.get("fouls") or 0))) if fn>0 else None),"fouls_matches":int(fn),
                "fouls_per_match":(round(foul_pm,2) if foul_pm is not None else None)
            })
        add("fair_play","😇 Fair Play","Kartki są najważniejsze; Summary dodaje mały komponent fauli, jeśli jest dostępny. Minimum 5 meczów ze szczegółowym przebiegiem.",items)

        # Additional informational classifications. First-goal data comes from
        # detailed Events; Summary-based rankings use only trusted mapped snapshots
        # and require at least five relevant observations. Missing old Summary data is
        # neutral and never treated as zero.
        items=[cand(pid,v["first_goals"],f"{v['first_goals']} razy strzelił pierwszy gol meczu")
               for pid,v in event_rank.items() if v["first_goals"]>0]
        add("first_goals","🥇 Najwięcej pierwszych goli","Najczęściej zaczyna strzelanie i ustawia mecz od pierwszego trafienia.",items,award=False)

        items=[]
        for pid,sp in summary_ps.items():
            n=int(sp.get("xg_n") or 0)
            if n<5:continue
            delta=(float(sp.get("goals_for_xg") or 0.0)-float(sp.get("xg_for") or 0.0))/n
            if delta<=0:continue
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(delta,4),
                "_sort":(round(delta,6),n),
                "reason":f"{delta:+.2f} gola ponad xG / mecz",
                "goals_minus_xg_per_match":round(delta,2),
            })
        add("clinical","🎯 Kliniczny","Potrafi wycisnąć maksimum z sytuacji i zdobywać gole tam, gdzie inni potrzebują kilku prób.",items,award=False)

        items=[]
        for pid,sp in summary_ps.items():
            n=int(sp.get("possession_n") or 0)
            if n<5:continue
            avg=float(sp.get("possession") or 0.0)/n
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(avg,4),
                "_sort":(round(avg,6),n),
                "reason":f"{avg:.1f}% średniego posiadania",
                "possession_pct":round(avg,1),
            })
        add("possession_king","👑 Król Posiadania","Najlepiej czuje się z piłką przy nodze i potrafi narzucać własne tempo spotkania.",items,award=False)

        items=[]
        for pid,sp in summary_ps.items():
            n=int(sp.get("xg_n") or 0)
            if n<5:continue
            xgd=(float(sp.get("xg_for") or 0.0)-float(sp.get("xg_against") or 0.0))/n
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(xgd,4),
                "_sort":(round(xgd,6),n),
                "reason":f"{xgd:+.2f} xGD / mecz",
                "xgd_per_match":round(xgd,2),
            })
        add("dominator","📈 Dominator","Najczęściej przejmuje kontrolę nad meczem i potrafi wyraźnie zepchnąć rywala do defensywy.",items,award=False)

        items=[]
        for pid,sp in summary_ps.items():
            n=int(sp.get("xg_n") or 0);points=float(sp.get("steal_points") or 0.0);wins=int(sp.get("steal_wins") or 0)
            if n<5 or points<=0:continue
            ppm=points/n
            points_txt=str(int(points)) if points.is_integer() else f"{points:.1f}"
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(ppm,4),
                "_sort":(round(ppm,6),points,wins),
                "reason":f"{ppm:.2f} pkt kradzieży / mecz • {points_txt} pkt • {wins} kradzież(e)",
                "steal_points_per_match":round(ppm,2),"steal_points":points,"stolen_wins":wins,
            })
        add("match_thief","🦹 Złodziej Meczów","Specjalista od wygrywania spotkań, które z przebiegu gry wcale nie musiały należeć do niego.",items,award=False)

        first_by={str(x["player_id"]):str(x.get("first_date") or "") for x in first_dates}
        # Debiut Sezonu ma własną tożsamość: oceniamy wyłącznie początek kariery FIFA Night,
        # zamiast całorocznych wyników. Pokazujemy dwa niezależne rankingi (pierwsze 5 i 10
        # oficjalnych meczów turniejowych). Ranking pierwszych 10 jest główną podstawą nagrody;
        # pierwsze 5 daje kontekst, jak mocny był sam start.
        def debut_window(pid,n):
            seq=list(debut_seq.get(pid,[]))[:n]
            if len(seq)<n:return None
            w=sum(1 for x in seq if x["result"]=="W");d=sum(1 for x in seq if x["result"]=="D");l=n-w-d
            pts=sum(int(x["pts"]) for x in seq);gf=sum(int(x["gf"]) for x in seq);ga=sum(int(x["ga"]) for x in seq)
            wp=w/n*100;ppm=pts/n;gdpm=(gf-ga)/n
            semi_tids={x["tid"] for x in seq if x["stage"] in ("SF","WB_FINAL","LB_FINAL")}
            final_tids={x["tid"] for x in seq if x["stage"] in ("FINAL","RESET_FINAL")}
            title_tids=set()
            for x in seq:
                tid=x["tid"]
                if str(event_by.get(tid,{}).get("champion_player_id") or "")!=str(pid):continue
                closes_title=(x["stage"]=="RESET_FINAL") or (x["stage"]=="FINAL" and not has_reset_by_tid.get(tid,False))
                if closes_title and x["result"]=="W":title_tids.add(tid)
            # Wyniki dominują, osiągnięcia fazowe są dodatkiem. Dzięki temu Debiut Sezonu
            # nie staje się miniaturową kopią Gracza Sezonu opartą głównie na trofeach.
            score=wp*.35+ppm*15+gdpm*6+len(semi_tids)*3+len(final_tids)*7+len(title_tids)*12
            return {
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(float(score),2),
                "reason":f"{w}/{n} W • W% {wp:.1f} • {ppm:.2f} pkt/mecz • bilans {gf}:{ga} • {len(final_tids)} finał(y) • {len(title_tids)} tytuł(y)",
                "matches":n,"w":w,"d":d,"l":l,"win_pct":round(wp,1),"points_per_match":round(ppm,2),
                "gf":gf,"ga":ga,"gd":gf-ga,"deep_runs":len(semi_tids),"finals":len(final_tids),"titles":len(title_tids),
            }

        debut5=[];debut10=[]
        for pid in ps:
            first_date=str(first_by.get(pid,"") or "")
            if season_scope:
                if not first_date or first_date < str(season_scope.get("started_at") or ""):continue
            elif not first_date.startswith(str(year)):
                continue
            r5=debut_window(pid,5);r10=debut_window(pid,10)
            if r5:debut5.append(r5)
            if r10:debut10.append(r10)
        if debut5 or debut10:
            primary=debut10 if debut10 else debut5
            add(
                "debut","🚀 Debiut Sezonu",
                "Pierwsze mecze pamięta się najlepiej. Patrzymy osobno na start po 5 i 10 oficjalnych spotkaniach.",
                primary
            )
            cats[-1]["debut_first5"]=top(debut5)
            cats[-1]["debut_first10"]=top(debut10)
            cats[-1]["debut_primary_window"]=10 if debut10 else 5
        items=[]
        for pid,v in ps.items():
            if v["m"]<5 or v["titles"]>1:continue
            wp=pc(pid,v);gdpm=(v["gf"]-v["ga"])/v["m"]
            starts=len(participant_tournaments[pid]);final_rate=(v["finals"]/starts*100 if starts else 0.0)
            score=wp*.55+gdpm*12+final_rate*.25+v["titles"]*5
            items.append(cand(pid,score,f"maks. 1 tytuł • W% {wp} • GD/mecz {gdpm:+.2f} • finały {v['finals']}/{starts}",
                    matches=int(v["m"]),wins=int(v["w"]),win_pct=wp,gf=int(v["gf"]),ga=int(v["ga"]),gd=int(v["gf"]-v["ga"]),gd_per_match=round(gdpm,2),
                    starts=int(starts),finals=int(v["finals"]),final_pct=round(final_rate,1),titles=int(v["titles"])))
        add("outsider","🏅 Najlepszy spoza dominatorów","Dla graczy z maksymalnie jednym tytułem. Liczą się W%, bilans bramek/mecz i odsetek turniejów zakończonych finałem, a nie surowa liczba zwycięstw. Minimum 5 oficjalnych meczów turniejowych.",items)
        successful_teams=defaultdict(set)
        for (tid,pid),stages in stages_by_player_tournament.items():
            fmt=str(event_by.get(tid,{}).get("format_key") or "")
            team=" ".join(str(team_by.get((tid,pid),"") or "").split())
            if not team:continue
            version=normalize_game_version((event_by.get(tid) or {}).get("game_version"))
            if version=="FC26" and self._is_helper_team(team):
                continue
            if fmt == "groups9_barrage_final3":
                success = pid in final3_success.get(tid, set())
            else:
                # SF, barrage, WB/LB finals do not qualify. Only the main final.
                success = bool(stages & {"FINAL", "RESET_FINAL"})
            # A completed title also qualifies (including a final settled by walkover),
            # but a team without any official played match cannot enter the numerator.
            if tid in completed_tournament_ids and str(event_by[tid].get("champion_player_id") or "") == pid:
                success = True
            if success:
                successful_teams[pid].add(self._norm_team_name(team))
        items=[]
        for pid,v in ps.items():
            good=len(successful_teams.get(pid,set()).intersection(v["teams"]))
            starts=len(participant_tournaments[pid])
            if v["m"]>=5 and len(v["teams"])>=2:
                teams_count=len(v["teams"]);success_rate=good/teams_count*100
                score=success_rate*.55+min(teams_count,6)*5+pc(pid,v)*.15
                items.append(cand(
                    pid,score,
                    f"różne drużyny: {teams_count} • z finałem: {good}/{teams_count} ({success_rate:.1f}%) • W% {pc(pid,v)}",
                    teams_count=teams_count,successful_teams=int(good),successful_team_pct=round(success_rate,1),starts=int(starts),win_pct=pc(pid,v),matches=int(v["m"])
                ))
        add(
            "universal",
            "🔄 Najbardziej Uniwersalny Gracz",
            "Główny finał lub tytuł (Final Three: miejsca 1–2). 55% odsetek drużyn z sukcesem, 30% różnorodność (maks. 6 drużyn), 15% wygrane. Minimum 5 oficjalnych meczów turniejowych i 2 różne drużyny.",
            items
        )
        items=[]
        for (pid,sn),goals in scorer_by_player.items():
            pair_key=(pid,sn)
            scorer=scorer_pair_display.get(pair_key,sn)
            player=name_by.get(pid,"?")
            pair_teams=scorer_pair_teams.get(pair_key,set())
            team_matches=sum(int(ps[pid]["teams"].get(nt,{}).get("m",0)) for nt in pair_teams)
            if not team_matches:
                team_matches=ps[pid]["m"]
            hattricks=scorer_pair_hattricks.get(pair_key,0)
            team_names=sorted(scorer_pair_team_display.get(pair_key,set()))
            team_txt=(team_names[0] if len(team_names)==1 else (" / ".join(team_names) if team_names else "drużyną strzelca"))
            if goals<5:
                continue
            items.append({
                "id":f"{pid}|{sn}","name":f"{scorer} — {player}","score":goals,
                "_sort":(goals,-team_matches,hattricks,str(scorer).casefold()),
                "reason":f"{goals} goli • {team_matches} meczów {team_txt} • {hattricks} hat-trick(i) • gracz: {player}",
                "goals":int(goals),"matches":int(team_matches),"hattricks":int(hattricks),
                "footballer":scorer,"fifa_night_player":player
            })
        add("player_scorers","👟 Król Strzelców FIFA Night","Kto znalazł swojego napastnika idealnego? Liczymy gole konkretnego piłkarza zdobyte dla konkretnego gracza FIFA Night. Minimum 5 goli.",items)
        # finance for events completed this year
        finance=defaultdict(lambda:{"paid":0,"won":0})
        year_ids=set(tids)
        for e in finance_ledger:
            if str(e.get("id")) not in year_ids:continue
            stake=int(e.get("stake_cents") or 0)
            for pid in e.get("cash_player_ids") or []:finance[str(pid)]["paid"]+=stake
            if e.get("prize_winner_player_id"):finance[str(e["prize_winner_player_id"])]["won"]+=int(e.get("prize_cents") or 0)
        fin_items=[]
        for pid,v in finance.items():
            bal=v["won"]-v["paid"];fin_items.append(cand(pid,bal/100,f"bilans {(bal/100):+.2f} zł • wygrane {v['won']/100:.2f} zł • wpłaty {v['paid']/100:.2f} zł",
                balance_pln=round(bal/100,2),won_pln=round(v["won"]/100,2),paid_pln=round(v["paid"]/100,2)))
        sponsor=min(fin_items,key=lambda x:x["score"],default=None)
        add("finance","🦈 Rekin Finansowy","Kto najlepiej wyszedł na FIFA Night w złotówkach? Na drugim końcu czeka honorowy Sponsor wieczorów.",fin_items,secondary=sponsor)
        # duel king
        dv=defaultdict(lambda:{"m":0,"w":0,"gf":0,"ga":0})
        for tid in duel_ids:
            event=event_by[tid];legs=[m for m in matches if str(m['tournament_id'])==tid]
            if event.get('status')!='completed' or not legs:continue
            for pid in (legs[0]['home_player_id'],legs[0]['away_player_id']):
                v=dv[pid];v['m']+=1;v['w']+=int(event.get('champion_player_id')==pid)
                for m in legs:
                    h=m['home_player_id']==pid;v['gf']+=int(m['home_score'] if h else m['away_score']);v['ga']+=int(m['away_score'] if h else m['home_score'])
        items=[cand(pid,v["w"]/v["m"]*100+v["w"]*3+(v["gf"]-v["ga"])/v["m"]*2,f"{v['w']}/{v['m']} W • bilans {v['gf']}:{v['ga']}") for pid,v in dv.items() if v["m"]>=5]
        add("duel","⚔️ Król 1 vs 1","Bez grup i drabinki — czysta rywalizacja jeden na jednego.",items,award=False)
        # non-individual categories
        rivalry=[]
        for (a,b),v in pair.items():
            if v["n"]<3:continue
            balance=1-abs(v["aw"]-v["bw"])/max(1,v["n"])
            rivalry_drama=min(10.0,float(v.get("drama_raw") or 0.0))
            # Sama częstotliwość H2H pomaga tylko do 6 spotkań; dalej o jakości
            # rywalizacji decydują wyrównanie, stawka i dramaturgia.
            volume_bonus=min(int(v["n"]),6)*3
            score=volume_bonus+balance*30+v["importance_points"]*2+rivalry_drama
            na,nb=v["names"] or (name_by.get(a,"?"),name_by.get(b,"?"))

            # Winner inside the selected rivalry: H2H wins -> aggregate goal balance
            # -> more valuable direct wins -> direct-H2H fair play -> official draw.
            winner=None;loser=None;decider="remis"
            if int(v["aw"])!=int(v["bw"]):
                winner=a if int(v["aw"])>int(v["bw"]) else b;decider="zwycięstwa H2H"
            elif int(v["goals_a"])!=int(v["goals_b"]):
                winner=a if int(v["goals_a"])>int(v["goals_b"]) else b;decider="bilans bramek H2H"
            else:
                ta=tuple(int(v["stage_wins_a"].get(w,0)) for w in (4,3,2,0))
                tb=tuple(int(v["stage_wins_b"].get(w,0)) for w in (4,3,2,0))
                if ta!=tb:
                    winner=a if ta>tb else b;decider="ważniejsze bezpośrednie mecze"
                elif int(v.get("fairplay_a") or 0)!=int(v.get("fairplay_b") or 0):
                    winner=a if int(v.get("fairplay_a") or 0)<int(v.get("fairplay_b") or 0) else b;decider="fair play H2H"
            if winner:loser=b if winner==a else a

            detail=[]
            if int(v.get("finals") or 0):detail.append(f"{int(v['finals'])} finał(y)")
            if int(v.get("semifinals") or 0):detail.append(f"{int(v['semifinals'])} półfinał(y)")
            if int(v.get("knockouts") or 0):detail.append(f"{int(v['knockouts'])} inne ważne")
            if int(v.get("penalty_matches") or 0):detail.append(f"{int(v['penalty_matches'])} po karnych")
            reason=f"{v['n']} meczów • {na} {v['aw']}:{v['bw']} {nb} • bramki {v['goals_a']}:{v['goals_b']}"
            if detail:reason+=" • "+" • ".join(detail)
            reason+=f" • zwycięzca rywalizacji: {name_by.get(winner,'remis') if winner else 'remis'}"
            rivalry.append({
                "id":f"{a}|{b}","name":f"{na} vs {nb}","score":round(score,2),"reason":reason,
                "participant_ids":[a,b],"participant_names":[na,nb],"matches":int(v["n"]),
                "wins_a":int(v["aw"]),"wins_b":int(v["bw"]),"draws":int(v["d"]),
                "goals_a":int(v["goals_a"]),"goals_b":int(v["goals_b"]),
                "finals":int(v.get("finals") or 0),"semifinals":int(v.get("semifinals") or 0),
                "important_matches":int(v.get("important_matches") or 0),"penalty_matches":int(v.get("penalty_matches") or 0),
                "drama_bonus":round(rivalry_drama,2),"volume_bonus":int(volume_bonus),"winner_player_id":winner,"loser_player_id":loser,
                "winner_name":name_by.get(winner) if winner else None,"loser_name":name_by.get(loser) if loser else None,
                "winner_decider":decider,"fairplay_a":int(v.get("fairplay_a") or 0),"fairplay_b":int(v.get("fairplay_b") or 0),
            })
        add("rivalry","⚔️ Rywalizacja Sezonu","Tylko turniejowe H2H: bonus za częstotliwość zatrzymuje się po 6 meczach; dalej liczą się głównie wyrównanie, ważne mecze i dramaturgia. Minimum 3 bezpośrednie mecze w sezonie.",rivalry)
        teamitems=[]
        for nt,v in teamagg.items():
            if v["m"]<5:continue
            raw=(v["w"]*3+v["d"])/(v["m"]*3);shrink=v["m"]/(v["m"]+6);gdpm=(v["gf"]-v["ga"])/v["m"]
            rating=50+(raw*100-50)*shrink*.8+max(-10,min(10,gdpm*3))*shrink+v["titles"]*3
            teamitems.append({"id":nt,"name":v["display"] or nt,"score":round(rating,2),"reason":f"rating {rating:.1f} • {v['w']}/{v['m']} W • {v['titles']} tytuł(y) • {v['gf']}:{v['ga']}",
                              "matches":int(v["m"]),"wins":int(v["w"]),"draws":int(v["d"]),"losses":int(v["l"]),
                              "win_pct":round(v["w"]/v["m"]*100,1),"gf":int(v["gf"]),"ga":int(v["ga"]),"gd":int(v["gf"]-v["ga"]),"titles":int(v["titles"]),
                              "finals":len(team_final_tournaments.get(nt,set())),"rating":round(rating,1)})
        worst=[{**x,"score":100-float(x["score"])} for x in teamitems]
        worst_team=top(worst,1)[0] if worst else None
        add("team_best","🏟️ Drużyna Sezonu","Który klub najlepiej służył graczom FIFA Night — i który zdecydowanie mniej? Wyniki mówią swoje. Minimum 5 oficjalnych meczów danej drużyny.",teamitems,secondary=worst_team)
        _match_order={(str(m["tournament_id"]),int(m["match_no"])):i for i,m in enumerate(matches)}
        scorer_items=[]
        for sn,goals in scorer_totals.items():
            if goals<5:continue
            cumulative=0;progress=[0]
            for mk,g in sorted((scorer_goals_by_match.get(sn) or {}).items(),key=lambda kv:_match_order.get(kv[0],10**9)):
                cumulative+=int(g or 0);progress.append(cumulative)
            scorer_items.append({
                "id":sn,"name":scorer_display.get(sn,sn),"score":goals,
                "reason":f"{goals} wpisanych goli • {len(scorer_players.get(sn,set()))} graczy FIFA Night • {int(scorer_hattricks.get(sn,0))} hat-trick(i)",
                "goals":int(goals),"fifa_night_players":len(scorer_players.get(sn,set())),
                "scoring_matches":len(scorer_goals_by_match.get(sn) or {}),
                "hattricks":int(scorer_hattricks.get(sn,0)),"goal_progress":progress,
            })
        add("superscorer","⚡ Supersnajper Sezonu","Jedno nazwisko, mnóstwo bramek. Liczymy wszystkie wpisane gole piłkarza w oficjalnych meczach.",scorer_items)
        add("match_year","🎬 Mecz Sezonu","Taki mecz, o którym jeszcze długo ktoś będzie mówił: „pamiętasz to…?”.",match_candidates)
        items=[]
        for pid,v in ps.items():
            matches_n=int(v.get("m") or 0);close_n=int(v.get("nerve_matches") or 0)
            if matches_n<5 or close_n<=0:continue
            pct=close_n/matches_n*100
            items.append({
                "id":str(pid),"name":name_by.get(str(pid),"?"),"score":round(pct,4),
                "_sort":(round(pct,6),close_n),
                "reason":f"{pct:.1f}% meczów na styku • {close_n}/{matches_n}",
                "close_matches":close_n,"matches":matches_n,"close_match_pct":round(pct,1),
            })
        add("nerve_king","🎢 Król Nerwówek","Jego mecze lubią trzymać w napięciu aż do ostatniego gwizdka.",items,award=False)

        # Summary of nominations for every Award that nominates a FIFA Night
        # participant, regardless of whether a physical statuette exists. Each
        # category counts at most once per participant. Pair awards (Rywalizacja
        # Sezonu and Mecz Sezonu) credit both participants; Król Strzelców credits the
        # FIFA Night participant for whom the real footballer scored.
        nomination_sets=defaultdict(lambda:{"top2":set(),"top3":set(),"top5":set(),"first":set()})
        nomination_title_by_key={}
        for cat in cats:
            if not cat.get("award"):continue
            key=str(cat.get("key") or "")
            if key not in PLAYER_NOMINATION_KEYS:
                continue
            nomination_title_by_key[key]=str(cat.get("title") or key)
            candidates=cat.get("candidates") or []
            for pos,x in enumerate(candidates[:5],1):
                pids=award_nomination_player_ids(key,x)
                for pid in dict.fromkeys(pids):
                    if not pid or pid not in name_by:continue
                    nomination_sets[pid]["top5"].add(key)
                    if pos<=3:nomination_sets[pid]["top3"].add(key)
                    if pos<=2:nomination_sets[pid]["top2"].add(key)
                    if pos==1:nomination_sets[pid]["first"].add(key)
        nomination_summary=[]
        for pid,v in nomination_sets.items():
            categories_top2=[
                nomination_title_by_key.get(key,key)
                for key in AWARD_DISPLAY_ORDER
                if key in v["top2"] and key in PLAYER_NOMINATION_KEYS
            ]
            nomination_summary.append({
                "player_id":pid,
                "name":name_by.get(pid,"?"),
                "top2":len(v["top2"]),
                "top3":len(v["top3"]),
                "top5":len(v["top5"]),
                "first":len(v["first"]),
                "categories_top2":categories_top2,
            })
        nomination_summary.sort(key=lambda x:(x["top3"],x["top5"],x["first"],x["name"]),reverse=True)

        overview={"tournaments":len(tournament_ids),"duels":len(duel_ids),"matches":len(matches),"goals":sum(sum(_awards_real_score(m)) for m in matches),
                  "players":len({str(r["player_id"]) for r in tps}),"titles":len(completed_tournament_ids),"top_player":(cats[0]["candidates"][0]["name"] if cats and cats[0]["candidates"] else None),
                  "top_team":(next((c for c in cats if c["key"]=="team_best"),{}).get("candidates") or [{}])[0].get("name") if teamitems else None}
        award_order={key:i for i,key in enumerate(AWARD_DISPLAY_ORDER)}
        with self.connect() as conn:all_official=self._official_matches_conn(conn)
        for key,title,desc,candidates in competition_rows(all_official,self.belt_state(all_official),self._result_for_player,set(tids)):
            add(key,title,desc,candidates,award=False)
        classification_order={key:i for i,key in enumerate(CLASSIFICATION_DISPLAY_ORDER)}
        cats.sort(
            key=lambda c:(
                0 if c.get("award") else 1,
                (award_order if c.get("award") else classification_order).get(str(c.get("key") or ""), 999),
                str(c.get("title") or ""),
            )
        )
        return {"year":year,"season":season_scope,"categories":cats,"overview":overview,"selections":self.award_selections(year),"nomination_summary":nomination_summary}

    def all_time_stats(self) -> list[dict]:
        """Shared official stats, including already-played matches in an active event.

        Duels count as matches, never as tournament titles/finals. Titles/finals remain
        final-state achievements and are only awarded from completed tournaments.
        """
        with self.connect() as conn:
            events=self._fetchall(conn,"""SELECT t.id,t.status,t.champion_player_id,fm.format_key
                FROM tournaments t JOIN flex_tournament_meta fm ON fm.tournament_id=t.id
                WHERE t.status IN ('active','completed','abandoned') AND t.is_test=0""")
            if not events: return []
            all_ids={str(r["id"]) for r in events}
            tournament_ids={str(r["id"]) for r in events if str(r.get("format_key") or "")!='duel1v1'}
            completed_tournament_ids={str(r["id"]) for r in events if str(r.get("format_key") or "")!='duel1v1' and str(r.get("status") or "")=="completed"}
            players={r["id"]:r["name"] for r in self._fetchall(conn,"SELECT id,name FROM players")}
            tps=self._fetchall(conn,"SELECT tournament_id,player_id FROM tournament_players")
            matches=self._fetchall(conn,"""SELECT m.*,fm.format_key
                FROM matches m LEFT JOIN flex_tournament_meta fm ON fm.tournament_id=m.tournament_id
                WHERE m.home_score IS NOT NULL AND COALESCE(m.match_status,'played')<>'forfeit' ORDER BY m.tournament_id,m.match_no""")
        finals=[m for m in matches if m["stage"]=="FINAL" and str(m["tournament_id"]) in completed_tournament_ids]
        stats=defaultdict(lambda:{"tournaments":0,"titles":0,"finals":0,"w":0,"d":0,"l":0,"gf":0,"ga":0,"pen_wins":0,"duels":0,"duel_wins":0})
        for tp in tps:
            tid=str(tp["tournament_id"]); pid=tp["player_id"]
            if tid in tournament_ids: stats[pid]["tournaments"]+=1
            if tid in all_ids and tid not in tournament_ids: stats[pid]["duels"]+=1
        for t in events:
            if str(t["id"]) in completed_tournament_ids and t.get("champion_player_id"): stats[t["champion_player_id"]]["titles"]+=1
        for m in finals:
            if m.get("home_player_id"): stats[m["home_player_id"]]["finals"]+=1
            if m.get("away_player_id"): stats[m["away_player_id"]]["finals"]+=1
        for m in matches:
            tid=str(m["tournament_id"])
            if tid not in all_ids: continue
            h,a=m["home_player_id"],m["away_player_id"]
            if not h or not a: continue
            stat_hs,stat_ass=self._stats_score_pair(m)
            raw_hs,raw_ass=int(m["home_score"]),int(m["away_score"])
            stats[h]["gf"]+=stat_hs; stats[h]["ga"]+=stat_ass; stats[a]["gf"]+=stat_ass; stats[a]["ga"]+=stat_hs
            # Player W/D/L keeps the official match outcome.  In a DE Grand Final
            # the technical +1 therefore still turns an on-pitch draw into W/L.
            if raw_hs>raw_ass: stats[h]["w"]+=1; stats[a]["l"]+=1
            elif raw_ass>raw_hs: stats[a]["w"]+=1; stats[h]["l"]+=1
            else:
                stats[h]["d"]+=1; stats[a]["d"]+=1
                if m.get("winner_player_id") and m.get("stage")!="DUEL_LEG2": stats[m["winner_player_id"]]["pen_wins"]+=1
            if m.get("stage")=="DUEL_LEG2" and m.get("home_penalties") is not None and m.get("away_penalties") is not None:
                if m["home_penalties"]!=m["away_penalties"]:stats[h if m["home_penalties"]>m["away_penalties"] else a]["pen_wins"]+=1
            # Duel victories are counted once per completed event.
        for t in events:
            if str(t["id"]) not in tournament_ids and t.get("status")=="completed" and t.get("champion_player_id"):
                stats[t["champion_player_id"]]["duel_wins"]+=1
        out=[]
        for pid,v in stats.items():
            played=v["w"]+v["d"]+v["l"]
            if not played: continue
            out.append({"player_id":pid,"name":players.get(pid,"?"),**v,"gd":v["gf"]-v["ga"],"matches":played,"win_pct":round(v["w"]/played*100,1) if played else 0.0})
        out.sort(key=lambda x:(x["titles"],x["w"],x["gd"],x["gf"]),reverse=True); return out

