from __future__ import annotations
from night_live import live_analysis
from event_validation import _normalize_events_for_save, _resolution_requires_manual_review

import asyncio
import base64
import io
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, Query
from PIL import Image, ImageOps
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from database import Database, MatchAlreadyDecidedError
from summary_validation import clean_summary
from logic import (
    FORMAT_LABELS, FORMAT_MATCH_COUNTS, FIXED_TEAMS, BASE_TEAMS, SIX_TEAMS, SEVEN_TEAMS, EIGHT_TEAMS,
    WILDCARD_TEAM_SUGGESTIONS, GAME_VERSIONS, TEAM_MODES, REAL_HELPER_TEAM, normalize_game_version, normalize_team_mode, effective_team_mode,
    fixed_teams_for_version, wildcard_suggestions_for_version, real_helper_available, allowed_teams,
)
from export_utils import generate_summary_png, generate_settlement_png, generate_awards_png, generate_year_summary_png

API_VERSION = "1.1.3"
TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60

STAGE_LABELS = {
    "DUEL": "1 VS 1",
    "DUEL_LEG1": "PIERWSZY MECZ", "DUEL_LEG2": "REWANŻ",
    "GROUP": "GRUPA",
    "LEAGUE": "LIGA",
    "WB": "DRABINKA WYGRANYCH",
    "WB_FINAL": "FINAŁ WINNERS",
    "LB": "DRABINKA PRZEGRANYCH",
    "LB_FINAL": "FINAŁ LOSERS",
    "QF": "ĆWIERĆFINAŁ",
    "BARRAGE": "BARAŻ",
    "SF": "PÓŁFINAŁ",
    "FINAL": "FINAŁ",
    "RESET_FINAL": "RESET FINAL",
}

app = FastAPI(title="FIFA Night Mobile API", version=API_VERSION)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

db = Database()


@app.on_event("startup")
def startup() -> None:
    db.init_schema()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _admin_password() -> str:
    return str(os.getenv("ADMIN_PASSWORD") or "")


def _token_secret() -> str:
    return str(os.getenv("MOBILE_TOKEN_SECRET") or _admin_password())


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def issue_controller_token() -> tuple[str, int]:
    secret = _token_secret()
    if not secret:
        raise HTTPException(503, "Sterowanie nie jest skonfigurowane na serwerze.")
    now = int(time.time())
    payload = {
        "scope": "controller",
        "iat": now,
        "exp": now + TOKEN_TTL_SECONDS,
        "nonce": secrets.token_hex(8),
    }
    encoded = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = _b64encode(hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest())
    return f"{encoded}.{signature}", int(payload["exp"])


def verify_controller_token(token: str) -> dict[str, Any]:
    secret = _token_secret()
    if not secret or "." not in token:
        raise HTTPException(401, "Brak dostępu do sterowania.")
    encoded, signature = token.split(".", 1)
    expected = _b64encode(hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Sesja sterowania jest nieprawidłowa.")
    try:
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(401, "Sesja sterowania jest nieprawidłowa.") from exc
    if payload.get("scope") != "controller" or int(payload.get("exp") or 0) <= int(time.time()):
        raise HTTPException(401, "Sesja sterowania wygasła.")
    return payload


def require_controller(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "To urządzenie jest w trybie podglądu.")
    return verify_controller_token(authorization.split(" ", 1)[1].strip())


def _controller_claims_or_none(authorization: str | None) -> dict[str, Any] | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        return verify_controller_token(authorization.split(" ", 1)[1].strip())
    except HTTPException:
        return None


def _require_controller_header(authorization: str | None) -> dict[str, Any]:
    claims=_controller_claims_or_none(authorization)
    if not claims:
        raise HTTPException(401, "Ta operacja wymaga sterowania na urządzeniu.")
    return claims


def _current_tournament_or_409(tid: str | None = None) -> dict[str, Any]:
    tournament=db.current_tournament()
    if not tournament:
        raise HTTPException(409, "Brak aktywnego FIFA Night.")
    if tid is not None and str(tournament.get("id")) != str(tid):
        raise HTTPException(409, "To nie jest aktualnie aktywny FIFA Night.")
    return tournament


def _require_game_control(tid: str, authorization: str | None = None) -> dict[str, Any]:
    tournament=_current_tournament_or_409(tid)
    fmt=str(tournament.get("format_key") or "")
    # Testowe turnieje oraz każde 1 VS 1 można prowadzić bez przejęcia sterowania.
    if bool(int(tournament.get("is_test") or 0)) or fmt=="duel1v1":
        return {"public": True}
    return _require_controller_header(authorization)


def _ensure_can_start(is_test: bool, authorization: str | None) -> None:
    current=db.current_tournament()
    if current and str(current.get("status") or "") == "active":
        raise HTTPException(409, "Najpierw zakończ albo zresetuj bieżący FIFA Night.")
    if current and str(current.get("status") or "") in {"completed","abandoned"}:
        db.start_new()
    if not is_test:
        _require_controller_header(authorization)


class ControllerLogin(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class ScorerItem(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    goals: int = Field(ge=1, le=20)


class ScorerSide(BaseModel):
    team: str = Field(default="", max_length=120)
    items: list[ScorerItem] = Field(default_factory=list, max_length=8)


class ScorersPayload(BaseModel):
    home: ScorerSide | None = None
    away: ScorerSide | None = None


class ResultPayload(BaseModel):
    home_score: int = Field(ge=0, le=99)
    away_score: int = Field(ge=0, le=99)
    home_penalties: int | None = Field(default=None, ge=0, le=30)
    away_penalties: int | None = Field(default=None, ge=0, le=30)
    scorers: ScorersPayload | None = None
    events: list[dict[str, Any]] | None = None
    summary_preview: dict[str, Any] | None = None


class ForfeitPayload(BaseModel):
    forfeiting_player_id: str = Field(min_length=1)


class CreateTournamentPayload(BaseModel):
    player_names: list[str]
    player_count: int = Field(ge=3, le=10)
    format_key: str
    game_version: str = "FC27"
    is_test: bool = True
    stake_per_player: float = Field(default=0.0, ge=0, le=100000)
    cash_flags: list[bool] = Field(default_factory=list)


class CreateDuelPayload(BaseModel):
    two_leg: bool = False
    player_names: list[str]
    team_names: list[str]
    game_version: str = "FC27"
    stake_per_player: float = Field(default=0.0, ge=0, le=100000)
    cash_flags: list[bool] = Field(default_factory=lambda:[True,True])


class TestModePayload(BaseModel):
    is_test: bool


class TeamModePayload(BaseModel):
    team_mode: str


class Fc27RealBanPayload(BaseModel):
    enabled: bool


class DraftPickPayload(BaseModel):
    player_id: str
    slot: str
    wildcard_name: str = ""


class WildcardPayload(BaseModel):
    player_id: str
    team_name: str


class RealHelperPayload(BaseModel):
    player_id: str


class AddScorerPayload(BaseModel):
    side: str
    name: str = Field(min_length=1, max_length=120)


class SettlementRequest(BaseModel):
    tournament_ids: list[str]


class SettledPayload(BaseModel):
    tournament_ids: list[str]
    settled: bool = True


def stage_label(match: dict[str, Any]) -> str:
    stage = str(match.get("stage") or "")
    if stage == "GROUP":
        return f"GRUPA {match.get('group_name') or ''}".strip()
    return STAGE_LABELS.get(stage, stage)


def clean_match(match: dict[str, Any]) -> dict[str, Any]:
    return {
        "match_no": int(match.get("match_no") or 0),
        "display_match_no": int(match.get("display_match_no") or match.get("match_no") or 0),
        "stage": match.get("stage"),
        "stage_label": stage_label(match),
        "aggregate_offset":match.get("aggregate_offset"),
        "first_leg_home_score":match.get("first_leg_home_score"),
        "first_leg_away_score":match.get("first_leg_away_score"),
        "group_name": match.get("group_name"),
        "home_player_id": match.get("home_player_id"),
        "away_player_id": match.get("away_player_id"),
        "home_name": match.get("home_name"),
        "away_name": match.get("away_name"),
        "home_team": match.get("home_team"),
        "away_team": match.get("away_team"),
        "home_source": match.get("home_source"),
        "away_source": match.get("away_source"),
        "home_source_display": match.get("home_source_display"),
        "away_source_display": match.get("away_source_display"),
        "home_score": match.get("home_score"),
        "away_score": match.get("away_score"),
        "home_penalties": match.get("home_penalties"),
        "away_penalties": match.get("away_penalties"),
        "winner_player_id": match.get("winner_player_id"),
        "played_at": match.get("played_at"),
        "match_status": str(match.get("match_status") or "pending"),
        "ready": bool(match.get("home_player_id") and match.get("away_player_id") and match.get("home_score") is None and str(match.get("match_status") or "pending") != "skipped"),
    }



@app.get("/api/v1/health")
async def health() -> dict[str, Any]:
    # Liveness is DB-free; do not queue it behind blocking database reads.
    return {
        "ok": True,
        "api_version": API_VERSION,
        "revision": "R49",
        "database": "postgres" if db.is_postgres else "sqlite",
        "controller_configured": bool(_admin_password() and _token_secret()),
        "server_time": utc_now(),
    }


VISION_ALLOWED_TYPES = {"image/jpeg", "image/png", "image/webp"}
VISION_MAX_IMAGE_BYTES = 12 * 1024 * 1024


def _google_vision_api_key() -> str:
    return str(os.getenv("GOOGLE_VISION_API_KEY") or "").strip()


def _openai_api_key() -> str:
    return str(os.getenv("OPENAI_API_KEY") or "").strip()


def _gemini_api_key() -> str:
    return str(os.getenv("GEMINI_API_KEY") or "").strip()


AI_EVENT_SCAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "left_label": {"type": ["string", "null"]},
        "right_label": {"type": ["string", "null"]},
        "score_left": {"type": ["integer", "null"], "minimum": 0, "maximum": 99},
        "score_right": {"type": ["integer", "null"], "minimum": 0, "maximum": 99},
        "match_clock": {"type": ["string", "null"]},
        "score_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "image_indices": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                    "minute": {"type": ["integer", "null"], "minimum": 0, "maximum": 130},
                    "stoppage": {"type": ["integer", "null"], "minimum": 0, "maximum": 30},
                    "minute_label": {"type": ["string", "null"]},
                    "side": {"type": "string", "enum": ["left", "right", "unknown"]},
                    "event_type": {
                        "type": "string",
                        "enum": [
                            "normal_goal", "penalty_goal", "own_goal",
                            "yellow_card", "red_card", "injury", "substitution",
                            "penalty_miss", "other", "unknown"
                        ],
                    },
                    "player": {"type": ["string", "null"]},
                    "own_goal_by": {"type": ["string", "null"]},
                    "related_player": {"type": ["string", "null"]},
                    "credited_side": {"type": "string", "enum": ["left", "right", "unknown"]},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": [
                    "image_indices", "minute", "stoppage", "minute_label", "side",
                    "event_type", "player", "own_goal_by", "related_player", "credited_side", "confidence"
                ],
            },
        },
        "event_list_complete": {"type": "boolean"},
        "needs_more_images": {"type": "boolean"},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "left_label", "right_label", "score_left", "score_right", "match_clock",
        "score_confidence", "events", "event_list_complete", "needs_more_images", "notes"
    ],
}


AI_EVENT_SCAN_PROMPT = """You are a visual extraction engine for EA Sports FC post-match EVENT screens.
All supplied images belong to the SAME match. There may be any number of screenshots and adjacent screenshots may overlap.

Extract only facts that are actually visible. Do not invent missing goals or events from the final score.
Read the score and the two labels at the top when visible. Use left/right exactly as shown on screen.

CRITICAL: classify events from the VISUAL ICON, not from OCR text, player names, score arithmetic, or assumptions.
EA FC icon rules confirmed for FIFA Night from real EA FC event screens:
- plain WHITE football/ball icon = normal_goal
- GOAL/NET icon with a small CHECK/TICK badge at the bottom = penalty_goal (a scored penalty during normal/extra time)
- GOAL/NET icon with an X badge at the bottom = penalty_miss (a missed penalty during normal/extra time; it is NOT a goal)
- IMPORTANT FC27 real-screen distinction: a penalty_miss icon can look like a small PALE/WHITE circular goal/net symbol with a tiny X/cross badge next to the player's name. This is NOT an injury icon. If you can see a goal/net/circular football-style outline plus an X badge, classify penalty_miss even when the icon is small or blurred.
- Never classify the goal/net-with-X symbol as injury just because the X resembles a medical cross. Injury requires a distinctly MEDICAL pictogram (bandage/plaster, ambulance/medical symbol), not a goal/net/ball-style circle.
- RED football/ball-style icon = own_goal. It is NOT a missed penalty.
- yellow rectangular card = yellow_card
- DIRECT RED CARD: a visibly RED rectangular card icon is ALWAYS red_card. Do not downgrade it to yellow_card because the player had an earlier yellow, because the red is small/dark, or because OCR is uncertain about the surrounding text. Color + rectangular card shape are the decisive evidence.
- IMPORTANT FC27 second-yellow layout: when the SAME footballer appears twice in one match with two separate YELLOW-card rows (for example 30' and 39'), extract BOTH rows as yellow_card. That is FIFA Night's second_yellow_red case and the backend derives the dismissal from those two yellows. Do NOT convert the second yellow into red_card unless a genuinely RED rectangular card icon is separately visible.
- red rectangular card = red_card (direct dismissal when it is its own visible red-card row)
- player names with green up / red down arrows = substitution, NOT a goal
- for substitution events, set player = the footballer COMING ON (green/up arrow) and related_player = the footballer GOING OFF (red/down arrow). side = that team's visible side; credited_side = unknown. Never swap these roles.
- injury/medical event = injury. FIFA Night treats all injury severities identically. EA FC may show more than one injury symbol, including a bandage/plaster-style medical icon with a plus/cross or an ambulance/medical icon with a plus/cross. If either medical injury icon is visibly present, classify it as injury. If the symbol is ambiguous, use unknown rather than guessing.
- if an icon cannot be identified reliably, use unknown
- tie-breaker for a blurry icon: if the only ambiguity is penalty_miss vs injury, choose penalty_miss ONLY when the symbol has the EA FC goal/net/ball-style circular structure with an X badge; choose injury ONLY when a clearly medical bandage/ambulance-style pictogram is visible; otherwise use unknown.

REAL FC27 EXAMPLE CONFIRMED BY FIFA NIGHT:
- An event row showing E. Haaland on the RIGHT at about 90' with the small pale goal/net-with-X icon is penalty_miss for E. Haaland, NOT injury. This visual pattern should be treated as the canonical missed-penalty example.

VERY IMPORTANT OWN-GOAL LAYOUT RULE:
EA FC displays an own-goal event on the SAME physical side/team as the footballer who committed the own goal. The match goal, however, belongs to the OPPOSING team. Do not infer own-goal credit from the side where the event row is drawn.

Goal/event field rules:
- normal_goal: player = scorer; side = scorer's visible side; credited_side = same side; own_goal_by = null
- penalty_goal: player = scorer; side = scorer's visible side; credited_side = same side; own_goal_by = null
- penalty_miss: player = the penalty taker shown next to the goal/net-with-X icon; side = that player's visible side; credited_side = unknown; own_goal_by = null
- own_goal: player MUST be null; own_goal_by = the footballer whose name is shown with the RED own-goal icon; side = that footballer's visible side; credited_side = the OPPOSITE side
- own goals count toward the match score but must never be credited as a scorer goal
- penalty misses never count toward the match score or scorer totals

For injury: player = the visibly injured footballer; side = that footballer's visible side; credited_side = unknown.
For substitution: player = player COMING ON; related_player = player GOING OFF; side = that team's visible side; credited_side = unknown.
A red card or injury is only an extracted event. FIFA Night's backend decides any next-match absence rule.

Different events can occur in the same minute on opposite sides.
Return each visible event once. If the same event appears on overlapping screenshots, merge it and include all matching image_indices.
Preserve player names as displayed. Do not guess full names.
Preserve stoppage time exactly when visible: 45+2 must be minute=45, stoppage=2, minute_label="45+2"; 90+6 must be minute=90, stoppage=6, minute_label="90+6". Never truncate 90+6 to 90.

The complete list of ALL events (cards/substitutions) is less important than the complete list of GOALS.
If the screenshots omit some cards or substitutions but all goals can still be accounted for, do not invent those missing events.
Set event_list_complete only for the whole event timeline. The server will independently validate goal completeness against the score.
A final score never authorizes you to invent a missing goal.
"""



# Context-aware schema used by the real match scanner.  It adds a mapping from the
# physical left/right EA FC layout to FIFA Night's internal bracket slots.  The
# internal slots are NOT assumed from the screen position; the model must identify
# them from the assigned club/team names supplied by the server.
MATCH_EVENT_SCAN_SCHEMA: dict[str, Any] = json.loads(json.dumps(AI_EVENT_SCAN_SCHEMA))
MATCH_EVENT_SCAN_SCHEMA["properties"].update({
    "left_participant_slot": {"type": "string", "enum": ["home", "away", "unknown"]},
    "right_participant_slot": {"type": "string", "enum": ["home", "away", "unknown"]},
    "mapping_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    "shootout_left": {"type": ["integer", "null"], "minimum": 0, "maximum": 30},
    "shootout_right": {"type": ["integer", "null"], "minimum": 0, "maximum": 30},
})
MATCH_EVENT_SCAN_SCHEMA["required"] += [
    "left_participant_slot", "right_participant_slot", "mapping_confidence",
    "shootout_left", "shootout_right",
]


SUMMARY_PARSER_VERSION = "summary-v3-auto-validation"

AI_SCREEN_CLASSIFY_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "screens": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "image_index": {"type": "integer", "minimum": 1},
                    "screen_type": {"type": "string", "enum": ["events", "summary", "other_stats", "unknown"]},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["image_index", "screen_type", "confidence"],
            },
        },
        "summary": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "present": {"type": "boolean"},
                "source_image_indices": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                "left_label": {"type": ["string", "null"]},
                "right_label": {"type": ["string", "null"]},
                "left_participant_slot": {"type": "string", "enum": ["home", "away", "unknown"]},
                "right_participant_slot": {"type": "string", "enum": ["home", "away", "unknown"]},
                "mapping_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "summary_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "expected_goals_left": {"type": ["number", "null"]},
                "expected_goals_right": {"type": ["number", "null"]},
                "possession_left": {"type": ["number", "null"]},
                "possession_right": {"type": ["number", "null"]},
                "shots_left": {"type": ["integer", "null"], "minimum": 0},
                "shots_right": {"type": ["integer", "null"], "minimum": 0},
                "shots_on_target_left": {"type": ["integer", "null"], "minimum": 0},
                "shots_on_target_right": {"type": ["integer", "null"], "minimum": 0},
                "passes_left": {"type": ["integer", "null"], "minimum": 0},
                "passes_right": {"type": ["integer", "null"], "minimum": 0},
                "pass_accuracy_left": {"type": ["number", "null"]},
                "pass_accuracy_right": {"type": ["number", "null"]},
                "tackles_left": {"type": ["integer", "null"], "minimum": 0},
                "tackles_right": {"type": ["integer", "null"], "minimum": 0},
                "tackles_won_left": {"type": ["integer", "null"], "minimum": 0},
                "tackles_won_right": {"type": ["integer", "null"], "minimum": 0},
                "interceptions_left": {"type": ["integer", "null"], "minimum": 0},
                "interceptions_right": {"type": ["integer", "null"], "minimum": 0},
                "saves_left": {"type": ["integer", "null"], "minimum": 0},
                "saves_right": {"type": ["integer", "null"], "minimum": 0},
                "fouls_left": {"type": ["integer", "null"], "minimum": 0},
                "fouls_right": {"type": ["integer", "null"], "minimum": 0},
                "offsides_left": {"type": ["integer", "null"], "minimum": 0},
                "offsides_right": {"type": ["integer", "null"], "minimum": 0},
                "corners_left": {"type": ["integer", "null"], "minimum": 0},
                "corners_right": {"type": ["integer", "null"], "minimum": 0},
                "raw_metrics": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "label": {"type": "string"},
                            "left_value": {"type": ["string", "null"]},
                            "right_value": {"type": ["string", "null"]},
                        },
                        "required": ["label", "left_value", "right_value"],
                    },
                },
                "notes": {"type": "array", "items": {"type": "string"}},
            },
            "required": [
                "present", "source_image_indices", "left_label", "right_label",
                "left_participant_slot", "right_participant_slot", "mapping_confidence", "summary_confidence",
                "expected_goals_left", "expected_goals_right", "possession_left", "possession_right",
                "shots_left", "shots_right", "shots_on_target_left", "shots_on_target_right",
                "passes_left", "passes_right", "pass_accuracy_left", "pass_accuracy_right",
                "tackles_left", "tackles_right", "tackles_won_left", "tackles_won_right",
                "interceptions_left", "interceptions_right", "saves_left", "saves_right",
                "fouls_left", "fouls_right", "offsides_left", "offsides_right", "corners_left", "corners_right",
                "raw_metrics", "notes"
            ],
        },
    },
    "required": ["screens", "summary"],
}


def _summary_classifier_prompt(context: dict[str, Any]) -> str:
    participants=context.get("participants") or []
    home=next((p for p in participants if p.get("slot")=="home"),{})
    away=next((p for p in participants if p.get("slot")=="away"),{})
    return f"""You classify EA Sports FC post-match screenshots and extract the Summary tab when present.
All images belong to ONE FIFA Night match. The game version from the app is {context.get('game_version','unknown')}.

AUTHORITATIVE FIFA NIGHT CONTEXT:
- HOME bracket slot: player {home.get('player_name','')}; assigned club/team {home.get('team','')}.
- AWAY bracket slot: player {away.get('player_name','')}; assigned club/team {away.get('team','')}.

For every image return one classification:
- events = the Events timeline tab is selected / visible
- summary = the Summary tab is selected / visible
- other_stats = another post-match tab such as Possession, Shooting, Passing or Defending is selected
- unknown = none can be established reliably

SUMMARY RULES:
- Extract statistics ONLY from images where the Summary tab itself is selected. Do not copy values from Passing/Shooting/Defending tabs into Summary.
- FC27 REAL SUMMARY LAYOUT: the central table can contain rows such as Possession / Posiadanie piłki, Ball Recovery Time / Czas odzyskania piłki, Shots / Strzały, Expected Goals / Oczekiwane bramki, Passes / Podania, Tackles / Odbiory, Tackles Won / Udane odbiory, Interceptions / Przechwyty, Saves / Obrony, Fouls / Popełnione faule, Offsides / Spalone, Corners / Rzuty rożne, Free Kicks / Rzuty wolne, Penalties / Rzuty karne and Yellow Cards / Żółte kartki. Side circles may show Dribble Success, Shot Accuracy and Pass Accuracy.
- Layout may differ between FC26 and FC27. Extract only facts actually visible. Never infer a missing value.
- Use the visible club/team labels or badges and the authoritative assigned teams above to map physical LEFT/RIGHT to internal HOME/AWAY. Never assume LEFT=HOME.
- Standardized fields are optional in reality: return null when not clearly visible. Percent values should be returned as numbers without the percent sign.
- expected_goals means xG / Expected Goals / Oczekiwane bramki.
- shots_on_target must be null unless Summary visibly gives an explicit NUMBER of shots on target. Never derive it from Shot Accuracy / Celność strzałów (for example, 57% of 7 shots).
- pass_accuracy may be read from the side Pass Accuracy / Dokładność podań percentage when clearly visible. Do not turn Dribble Success or Shot Accuracy into another standardized field; preserve them in raw_metrics.
- fouls should be extracted when visible because FIFA Night uses them as a small Fair Play component. Cards are still authoritative from Events, so Summary yellow/red-card rows should be preserved in raw_metrics but must not create match events.
- raw_metrics should preserve every clearly visible Summary row and side-circle metric as label + left/right display strings, even when no standardized field exists (including recovery time, free kicks, penalties and card totals).
- If more than one Summary screenshot is supplied, merge only consistent visible values; if they conflict, prefer the clearest image and mention the conflict in notes. One complete FC27 Summary screen is normally sufficient.
- Before returning, check both possession values are individually between 0 and 100 and total 99–101 (rounding allowed). Reinspect the digits and team labels if inconsistent.
- All count metrics and xG are nonnegative: a stray dash/minus from the display is not a negative measurement. Re-read the visible digits, decimal separators and rows carefully. Resolve plausible OCR ambiguities from the image and its layout; do not invent missing numbers or assume teams.
- If after checking a particular value is still unreadable, return null for that value rather than blocking the rest of the Summary.
- If there is no Summary image, set summary.present=false and all standardized fields to null/empty.
"""


def _summary_to_storage(summary: dict[str, Any], context: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    left_slot=str(summary.get("left_participant_slot") or "unknown")
    right_slot=str(summary.get("right_participant_slot") or "unknown")
    mapping_ok=left_slot in {"home","away"} and right_slot in {"home","away"} and left_slot!=right_slot
    fields=[
        "expected_goals","possession","shots","shots_on_target","passes","pass_accuracy",
        "tackles","tackles_won","interceptions","saves","fouls","offsides","corners"
    ]
    home_stats={};away_stats={}
    if mapping_ok:
        for field in fields:
            lv=summary.get(f"{field}_left");rv=summary.get(f"{field}_right")
            if left_slot=="home": home_stats[field]=lv;away_stats[field]=rv
            else: home_stats[field]=rv;away_stats[field]=lv
    else:
        home_stats={field:None for field in fields};away_stats={field:None for field in fields}
    stats={
        "home":home_stats,"away":away_stats,
        "usable_for_awards":bool(mapping_ok),
        "source_image_indices":sorted({int(x) for x in (summary.get("source_image_indices") or []) if str(x).isdigit()}),
        "raw":{
            "left_label":summary.get("left_label"),"right_label":summary.get("right_label"),
            "left_participant_slot":left_slot,"right_participant_slot":right_slot,
            "raw_metrics":summary.get("raw_metrics") or [],"notes":summary.get("notes") or [],
        },
    }
    confidence={
        "summary":summary.get("summary_confidence") or "low",
        "mapping":summary.get("mapping_confidence") or "low",
        "mapping_ok":mapping_ok,
    }
    stats,issues=clean_summary(stats)
    confidence['validation_issues']=issues
    if confidence['mapping']=='low':
        stats['usable_for_awards']=False
    return stats,confidence


def _empty_event_scan_result(context: dict[str, Any]) -> dict[str, Any]:
    blank={
        "left_label":None,"right_label":None,"score_left":None,"score_right":None,"match_clock":None,
        "score_confidence":"low","events":[],"event_list_complete":False,"needs_more_images":True,"notes":["Brak zdjęcia zakładki Events w tej paczce."],
        "left_participant_slot":"unknown","right_participant_slot":"unknown","mapping_confidence":"low",
        "shootout_left":None,"shootout_right":None,
    }
    return _map_scan_to_fifa_context(blank,context)


def _match_event_scan_prompt(context: dict[str, Any]) -> str:
    participants = context.get("participants") or []
    home = next((p for p in participants if p.get("slot") == "home"), {})
    away = next((p for p in participants if p.get("slot") == "away"), {})
    de_note = ""
    if context.get("de_wb_bonus"):
        de_note = (
            "\nDOUBLE ELIMINATION GRAND FINAL CONTEXT:\n"
            f"- The Winners Bracket advantage belongs to FIFA Night player {context.get('de_wb_advantage_player_id')} "
            f"with assigned club/team {context.get('de_wb_advantage_team')}.\n"
            "- FIFA Night deliberately creates ONE own goal near the beginning of this match to implement the +1 Winners Bracket advantage.\n"
            "- Extract that event normally as own_goal. Do NOT invent it if it is not visible. The server, not you, will mark the first matching own goal as synthetic.\n"
        )
    return AI_EVENT_SCAN_PROMPT + f"""

AUTHORITATIVE FIFA NIGHT MATCH CONTEXT:
- Internal HOME bracket slot: FIFA Night player "{home.get('player_name','')}"; assigned club/team "{home.get('team','')}".
- Internal AWAY bracket slot: FIFA Night player "{away.get('player_name','')}"; assigned club/team "{away.get('team','')}".
- Tournament stage: {context.get('stage','')}; format: {context.get('format_key','')}.

IMPORTANT TEAM MAPPING RULE:
The physical EA FC screen may place either assigned club on the LEFT or RIGHT.
Identify which FIFA Night participant is on each screen side by the club/team name visible in the EA FC screen and event rows.
Never assume LEFT=HOME or RIGHT=AWAY.
Set left_participant_slot and right_participant_slot to "home" or "away" only when you can match them to the two assigned teams above.
If a team mapping is genuinely unclear, return "unknown" and lower mapping_confidence instead of guessing.

PENALTY SHOOT-OUT:
If a post-match shoot-out result is explicitly visible, return only the final shoot-out tally in shootout_left/shootout_right.
Do NOT add individual shoot-out kicks to events or goals.
CRITICAL EXAMPLE: if the on-pitch match finished 3:3 and the shoot-out finished 7:6, return score_left/score_right = 3/3 and shootout_left/shootout_right = 7/6 (mapped to the visual sides). Never turn that into a normal score such as 10:9 and never count the 13 successful shoot-out kicks as match goals.

IMPORTANT REAL FC27 SHOOT-OUT LAYOUT:
EA FC 27 can show penalty-shoot-out attempts inside the Events list as MANY rows all marked 120'.
The top scoreboard can still show the drawn on-pitch score (for example 1:1), while the 120' rows show
penalty icons with a CHECK/TICK for scored kicks and an X for missed kicks. In this layout those rows are
POST-MATCH SHOOT-OUT KICKS, not penalty_goal / penalty_miss events from normal or extra time.
Treat them as a shoot-out when the visual evidence forms a sequence of penalty attempts after a drawn
120-minute match, especially when several 120' penalty rows are visible for both sides. Deduplicate rows
that repeat across overlapping screenshots, count successful shoot-out kicks by LEFT/RIGHT side, and put
that tally into shootout_left/shootout_right. Do not include those shoot-out attempts in events, scorer
totals, normal goals, penalty-miss rankings, or Awards.

If the supplied screenshots show only a PARTIAL shoot-out sequence and the final shoot-out tally cannot be
determined reliably, keep shootout_left/shootout_right null and set needs_more_images=true rather than
guessing. A single isolated penalty at 120' is not enough to infer a shoot-out because a real in-match
penalty can occur in extra time.
If no shoot-out tally or complete shoot-out sequence is visible, return null for both.
{de_note}
"""


def _participant_by_slot(context: dict[str, Any], slot: str) -> dict[str, Any] | None:
    return next((p for p in (context.get("participants") or []) if p.get("slot") == slot), None)




def _resolve_scan_footballer_names(result: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Resolve abbreviated EA names against the roster of the already mapped FIFA Night team.

    R24 intentionally works on ``fifa_night.events`` after left/right -> HOME/AWAY mapping.
    The older path inspected the raw visual events, which do not contain actor_team_name and
    therefore could not actually validate a scorer against the assigned club roster.
    """
    version=normalize_game_version(context.get("game_version"))
    mapped=((result.get("fifa_night") or {}).get("events") or [])
    teams={str(p.get("team") or "").strip() for p in context.get("participants") or []}
    resolved_cache={}
    def lookup(team,raw):
        key=(team,raw)
        if key not in resolved_cache:
            resolved_cache[key]=db.resolve_footballer_name(version,team,raw)
        return dict(resolved_cache[key])
    def resolve(team,raw,confidence):
        resolution=lookup(team,raw)
        resolution["team"]=team
        if resolution.get("status")=="unresolved" and confidence in {"high","medium"}:
            # A local shortlist is NOT a complete roster. Only require review if
            # the other assigned team positively recognizes this exact/unique name.
            conflicting=any(lookup(other,raw).get("status") in {"remembered","exact","auto"}
                            for other in teams if other and other!=team)
            if not conflicting:
                resolution["status"]="observed"
        return resolution
    for event in mapped:
        if not isinstance(event,dict):continue
        team=str(event.get("actor_team_name") or event.get("credited_team_name") or "").strip()
        confidence=str(event.get("confidence") or "low")
        raw=str(event.get("footballer_name") or "").strip()
        if raw and team:
            resolution=resolve(team,raw,confidence)
            event["footballer_resolution"]=resolution
            event["footballer_confirmed"]=False
            if resolution.get("status") in {"remembered","exact","auto"}:
                event["footballer_name"]=resolution.get("name") or raw
        related_raw=str(event.get("related_footballer_name") or "").strip()
        if related_raw and team:
            related=resolve(team,related_raw,confidence)
            event["related_footballer_resolution"]=related
            if related.get("status") in {"remembered","exact","auto"}:
                event["related_footballer_name"]=related.get("name") or related_raw

    fn=result.get("fifa_night") if isinstance(result.get("fifa_night"),dict) else {}
    validation=fn.get("goal_validation") if isinstance(fn.get("goal_validation"),dict) else {}
    review=[e for e in mapped if str(e.get("event_type") or "") in {"normal_goal","penalty_goal"} and _resolution_requires_manual_review(e)]
    validation["unresolved_goal_scorers"]=len(review)
    if review:
        validation["complete"]=False
        validation["status"]="needs_review"
    fn["goal_validation"]=validation
    result["fifa_night"]=fn
    return result


def _map_scan_to_fifa_context(result: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Map visual left/right events to the FIFA Night players owning the assigned teams."""
    result = _normalize_and_validate_event_scan_result(result)
    left_slot = str(result.get("left_participant_slot") or "unknown")
    right_slot = str(result.get("right_participant_slot") or "unknown")

    # If exactly one side was recognized, the other side is deterministic because a
    # FIFA Night match has exactly two participants.
    if left_slot in {"home", "away"} and right_slot == "unknown":
        right_slot = "away" if left_slot == "home" else "home"
    elif right_slot in {"home", "away"} and left_slot == "unknown":
        left_slot = "away" if right_slot == "home" else "home"

    mapping_ok = left_slot in {"home", "away"} and right_slot in {"home", "away"} and left_slot != right_slot
    if not mapping_ok:
        left_slot = right_slot = "unknown"

    result["left_participant_slot"] = left_slot
    result["right_participant_slot"] = right_slot
    slot_for_visual = {"left": left_slot, "right": right_slot}

    # Translate scoreboard and shoot-out score from visual sides to the bracket slots
    # expected by the existing result engine.
    score_left, score_right = result.get("score_left"), result.get("score_right")
    shoot_left, shoot_right = result.get("shootout_left"), result.get("shootout_right")
    home_score = away_score = None
    home_pens = away_pens = None
    if mapping_ok:
        if left_slot == "home":
            home_score, away_score = score_left, score_right
            home_pens, away_pens = shoot_left, shoot_right
        else:
            home_score, away_score = score_right, score_left
            home_pens, away_pens = shoot_right, shoot_left

    mapped_events: list[dict[str, Any]] = []
    for idx, event in enumerate(result.get("events") or [], start=1):
        if not isinstance(event, dict):
            continue
        actor_visual = str(event.get("side") or "unknown")
        credited_visual = str(event.get("credited_side") or "unknown")
        actor_slot = slot_for_visual.get(actor_visual, "unknown")
        credited_slot = slot_for_visual.get(credited_visual, "unknown")
        actor = _participant_by_slot(context, actor_slot) if actor_slot in {"home", "away"} else None
        credited = _participant_by_slot(context, credited_slot) if credited_slot in {"home", "away"} else None
        event_type = str(event.get("event_type") or "unknown")
        footballer = event.get("own_goal_by") if event_type == "own_goal" else event.get("player")
        mapped_events.append({
            "event_order": idx,
            "event_type": event_type,
            "minute": event.get("minute"),
            "stoppage": event.get("stoppage"),
            "minute_label": event.get("minute_label"),
            "footballer_name": footballer,
            "related_footballer_name": event.get("related_player"),
            "actor_player_id": actor.get("player_id") if actor else None,
            "actor_player_name": actor.get("player_name") if actor else None,
            "actor_team_name": actor.get("team") if actor else None,
            "credited_player_id": credited.get("player_id") if credited else None,
            "credited_player_name": credited.get("player_name") if credited else None,
            "credited_team_name": credited.get("team") if credited else None,
            "synthetic_de": False,
            "confidence": event.get("confidence"),
            "source_images": list(event.get("image_indices") or []),
            "visual_side": actor_visual,
            "visual_credited_side": credited_visual,
        })

    # In a DE Grand Final the first own goal that credits the Winners Bracket player
    # is the deliberate technical +1. Minute does not matter (1', 2', 5' etc.).
    wb_pid = str(context.get("de_wb_advantage_player_id") or "")
    if context.get("de_wb_bonus") and wb_pid:
        for event in mapped_events:
            if event.get("event_type") == "own_goal" and str(event.get("credited_player_id") or "") == wb_pid:
                event["synthetic_de"] = True
                break

    # Hard validation in the internal HOME/AWAY slots. Own goals, including the DE
    # technical one, are real scoreboard events and therefore count here.
    goal_types = {"normal_goal", "penalty_goal", "own_goal"}
    home_goals = sum(1 for e in mapped_events if e.get("event_type") in goal_types and str(e.get("credited_player_id") or "") == str((_participant_by_slot(context,"home") or {}).get("player_id") or ""))
    away_goals = sum(1 for e in mapped_events if e.get("event_type") in goal_types and str(e.get("credited_player_id") or "") == str((_participant_by_slot(context,"away") or {}).get("player_id") or ""))
    unknown_goals = sum(1 for e in mapped_events if e.get("event_type") in goal_types and not e.get("credited_player_id"))
    validation = {
        "status": "mapping_unknown" if not mapping_ok else "score_unknown",
        "complete": False,
        "recognized_home": home_goals,
        "recognized_away": away_goals,
        "recognized_goal_events": home_goals + away_goals + unknown_goals,
        "recognized_unknown": unknown_goals,
        "expected_home": home_score,
        "expected_away": away_score,
        "missing_home": None,
        "missing_away": None,
    }
    if mapping_ok and isinstance(home_score, int) and isinstance(away_score, int):
        validation["missing_home"] = max(home_score - home_goals, 0)
        validation["missing_away"] = max(away_score - away_goals, 0)
        if unknown_goals:
            validation["status"] = "needs_review"
        elif home_goals == home_score and away_goals == away_score:
            validation["status"] = "complete"; validation["complete"] = True
        elif home_goals > home_score or away_goals > away_score:
            validation["status"] = "overcount"
        else:
            validation["status"] = "missing_goals"

    result["fifa_night"] = {
        "mapping_ok": mapping_ok,
        "home_score": home_score,
        "away_score": away_score,
        "home_penalties": home_pens,
        "away_penalties": away_pens,
        "left_slot": left_slot,
        "right_slot": right_slot,
        "participants": context.get("participants") or [],
        "events": mapped_events,
        "goal_validation": validation,
        "de_wb_bonus": int(context.get("de_wb_bonus") or 0),
        "de_wb_advantage_player_id": context.get("de_wb_advantage_player_id"),
    }
    return result

# Independent visual card pass. Do not infer a red from the final score, a name,
# the number of fouls or a prior yellow. Only change an already identified row
# when the independent reading uniquely identifies the same row with high confidence.
CARD_RECHECK_SCHEMA: dict[str, Any] = {
    "type":"object", "additionalProperties":False,
    "properties":{"cards":{"type":"array","items":{
        "type":"object","additionalProperties":False,
        "properties":{
            "image_indices":{"type":"array","items":{"type":"integer","minimum":1}},
            "minute":{"type":["integer","null"],"minimum":0,"maximum":130},
            "stoppage":{"type":["integer","null"],"minimum":0,"maximum":30},
            "side":{"type":"string","enum":["left","right","unknown"]},
            "player":{"type":["string","null"]},
            "event_type":{"type":"string","enum":["yellow_card","red_card","unknown"]},
            "confidence":{"type":"string","enum":["high","medium","low"]}},
        "required":["image_indices","minute","stoppage","side","player","event_type","confidence"]}}},
    "required":["cards"]}
CARD_RECHECK_PROMPT = """Independently inspect ONLY the rectangular card icons on the EA FC Events screenshots.
Examine the icon itself at high visual detail. Red rectangular card = red_card; yellow rectangular card = yellow_card.
Red circular football/own-goal icons and red substitution arrows are NOT cards. Do not infer icon color from the name or text.
Two separate yellow rows for one player remain two yellow_card events; do not infer a third row or a direct red.
If the icon is stacked, ambiguous, obscured or the color is unclear, return unknown, not yellow by default.
Return the exact displayed name, physical LEFT/RIGHT side, minute and stoppage time for each rectangular card row.
Merge duplicate rows across overlapping screenshots, retaining all original image indices. High confidence only for clearly visible icon color and row identity. Do not invent rows."""


def _apply_card_recheck(result: dict[str, Any], checked: dict[str, Any]) -> int:
    def row_key(row):
        return (row.get("minute"),row.get("stoppage") or 0,row.get("side"),db._plain_name(str(row.get("player") or "")).replace(".",""))
    def images(row):
        return {str(i) for i in row.get("image_indices") or []}
    events=[e for e in result.get("events") or [] if isinstance(e,dict)]
    cards=[e for e in (checked.get("cards") or []) if isinstance(e,dict)] if isinstance(checked,dict) else []
    changed=0
    for event in events:
        if event.get("event_type") not in {"yellow_card","red_card","unknown"}:continue
        key=row_key(event)
        if key[0] is None or key[2] not in {"left","right"} or not key[3]:continue
        candidates=[c for c in cards if row_key(c)==key and images(c)&images(event)]
        # Conflicting or duplicate same-image rows cannot be reconciled safely.
        if len(candidates)!=1 or sum(1 for e in events if row_key(e)==key and images(e)&images(event))!=1:continue
        card=candidates[0]
        if card.get("confidence")!="high" or card.get("event_type") not in {"yellow_card","red_card"}:continue
        if event.get("event_type")!=card["event_type"]:
            event["event_type"]=card["event_type"]
            event["confidence"]="high"
            changed+=1
    return changed


async def _recheck_card_icons(prepared):
    try:
        return await asyncio.wait_for(_openai_structured_vision(prepared,CARD_RECHECK_PROMPT,CARD_RECHECK_SCHEMA,"ea_fc_card_recheck",timeout_seconds=25.0),timeout=28.0)
    except (HTTPException,TimeoutError):
        return {},{},0


GOAL_EVENT_TYPES = {"normal_goal", "penalty_goal", "own_goal"}

def _opposite_side(side: str) -> str:
    return "right" if side == "left" else "left" if side == "right" else "unknown"

def _normalize_and_validate_event_scan_result(result: dict[str, Any]) -> dict[str, Any]:
    """Normalize goal semantics and derive hard goal-vs-score validation on the server."""
    events = [event for event in (result.get("events") or []) if isinstance(event, dict)]

    # FC27 may list a whole post-match shoot-out as many 120' penalty rows. If the
    # model also returned an explicit non-drawn shoot-out tally, a multi-row 120'
    # penalty sequence is shoot-out metadata, not normal/extra-time match events.
    # Strip that sequence before goal validation so a 3:3 + 7:6 match can never
    # become an artificial 10:9. A single isolated 120' penalty is deliberately
    # kept because it can be a genuine extra-time penalty.
    sl,sr=result.get("shootout_left"),result.get("shootout_right")
    shootout_explicit=isinstance(sl,int) and isinstance(sr,int) and sl!=sr
    penalty_120=[e for e in events if str(e.get("event_type") or "") in {"penalty_goal","penalty_miss"} and int(e.get("minute") or -1)==120]
    sides={str(e.get("side") or "unknown") for e in penalty_120}
    if shootout_explicit and len(penalty_120)>=4 and {"left","right"}.issubset(sides):
        shoot_ids={id(e) for e in penalty_120}
        events=[e for e in events if id(e) not in shoot_ids]
        notes=list(result.get("notes") or [])
        notes.append(f"R24: pominięto {len(penalty_120)} wierszy 120' należących do serii karnych; zapisano osobny wynik shoot-out {sl}:{sr}.")
        result["notes"]=notes

    for event in events:
        event_type = str(event.get("event_type") or "unknown")
        side = str(event.get("side") or "unknown")
        if event_type == "own_goal":
            # A player shown next to the red own-goal ball is NOT a scorer.
            if not event.get("own_goal_by") and event.get("player"):
                event["own_goal_by"] = event.get("player")
            event["player"] = None
            event["credited_side"] = _opposite_side(side)
        elif event_type in {"normal_goal", "penalty_goal"}:
            event["own_goal_by"] = None
            event["credited_side"] = side if side in {"left", "right"} else "unknown"
        else:
            event["own_goal_by"] = None
            event["credited_side"] = "unknown"
        event["image_indices"] = sorted({int(x) for x in (event.get("image_indices") or []) if str(x).isdigit()})

    # Overlapping screenshots often contain the same row twice. Merge only when
    # otherwise-identical events originate from disjoint, non-empty image sets.
    # This keeps two legitimate rows from the same screenshot untouched.
    def dedupe_key(event: dict[str, Any]) -> tuple[Any, ...]:
        norm=lambda value: " ".join(str(value or "").casefold().split())
        return (
            str(event.get("event_type") or "unknown"), event.get("minute"), event.get("stoppage"),
            str(event.get("side") or "unknown"), norm(event.get("player")), norm(event.get("own_goal_by")),
            norm(event.get("related_player")),
        )
    deduped: list[dict[str, Any]] = []
    for event in events:
        images=set(event.get("image_indices") or [])
        existing=None
        if images:
            for candidate in deduped:
                candidate_images=set(candidate.get("image_indices") or [])
                if candidate_images and candidate_images.isdisjoint(images) and dedupe_key(candidate)==dedupe_key(event):
                    existing=candidate;break
        if existing is None:
            deduped.append(event)
        else:
            existing["image_indices"]=sorted(set(existing.get("image_indices") or [])|images)
            if str(event.get("confidence") or "").lower()=="high":
                existing["confidence"]="high"
    events=deduped
    result["events"]=events

    score_left = result.get("score_left")
    score_right = result.get("score_right")
    goal_events = [e for e in events if isinstance(e, dict) and e.get("event_type") in GOAL_EVENT_TYPES]
    recognized_left = sum(1 for e in goal_events if e.get("credited_side") == "left")
    recognized_right = sum(1 for e in goal_events if e.get("credited_side") == "right")
    recognized_unknown = sum(1 for e in goal_events if e.get("credited_side") not in {"left", "right"})

    validation: dict[str, Any] = {
        "recognized_goal_events": len(goal_events),
        "recognized_left": recognized_left,
        "recognized_right": recognized_right,
        "recognized_unknown": recognized_unknown,
        "expected_left": score_left,
        "expected_right": score_right,
        "complete": False,
        "status": "score_unknown",
        "missing_left": None,
        "missing_right": None,
        "extra_left": None,
        "extra_right": None,
    }
    if isinstance(score_left, int) and isinstance(score_right, int):
        validation["missing_left"] = max(score_left - recognized_left, 0)
        validation["missing_right"] = max(score_right - recognized_right, 0)
        validation["extra_left"] = max(recognized_left - score_left, 0)
        validation["extra_right"] = max(recognized_right - score_right, 0)
        exact = (recognized_left == score_left and recognized_right == score_right and recognized_unknown == 0)
        validation["complete"] = exact
        if exact:
            validation["status"] = "complete"
        elif recognized_left > score_left or recognized_right > score_right:
            validation["status"] = "overcount"
        elif recognized_unknown:
            validation["status"] = "needs_review"
        else:
            validation["status"] = "missing_goals"

    result["goal_validation"] = validation
    return result


def _extract_openai_output_text(payload: dict[str, Any]) -> str:
    for item in payload.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and content.get("type") == "output_text":
                text = str(content.get("text") or "").strip()
                if text:
                    return text
    return ""


async def _openai_structured_vision(
    prepared: list[dict[str, Any]],
    prompt: str,
    schema: dict[str, Any],
    schema_name: str,
    *,
    timeout_seconds: float = 75.0,
) -> tuple[dict[str, Any], dict[str, Any], int]:
    api_key=_openai_api_key()
    if not api_key:
        raise HTTPException(503,"Odczyt zdjęć jest chwilowo niedostępny na serwerze.")
    content: list[dict[str, Any]]=[{"type":"input_text","text":prompt}]
    for item in prepared:
        encoded=base64.b64encode(item["normalized"]).decode("ascii")
        content.append({"type":"input_text","text":f"IMAGE {item['image_index']}"})
        content.append({"type":"input_image","image_url":f"data:image/jpeg;base64,{encoded}","detail":"high"})
    body={
        "model":"gpt-5.6-luna",
        "store":False,
        "reasoning":{"effort":"low"},
        "input":[{"role":"user","content":content}],
        "text":{"verbosity":"low","format":{"type":"json_schema","name":schema_name,"strict":True,"schema":schema}},
    }
    started=time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as client:
            response=await client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization":f"Bearer {api_key}","Content-Type":"application/json"},
                json=body,
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(504,"Odczyt zdjęć nie odpowiedział w wymaganym czasie. Spróbuj ponownie.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502,"Nie udało się połączyć z usługą odczytu zdjęć. Spróbuj ponownie.") from exc
    elapsed_ms=round((time.perf_counter()-started)*1000)
    try: payload=response.json()
    except Exception: payload={}
    if response.status_code>=400:
        raise HTTPException(502,"Usługa odczytu zdjęć zwróciła błąd. Spróbuj ponownie.")
    raw_text=_extract_openai_output_text(payload)
    try: result=json.loads(raw_text)
    except Exception as exc:
        raise HTTPException(502,"Odczyt zdjęć zwrócił niepełne dane. Spróbuj ponownie.") from exc
    return result,payload,elapsed_ms


def _extract_gemini_output_text(payload: dict[str, Any]) -> str:
    for candidate in payload.get("candidates") or []:
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            if isinstance(part, dict) and str(part.get("text") or "").strip():
                return str(part.get("text") or "").strip()
    return ""


def _require_vision_test_admin(x_admin_password: str | None) -> None:
    configured = _admin_password()
    if not configured:
        raise HTTPException(503, "ADMIN_PASSWORD nie jest ustawione na serwerze API.")
    if not x_admin_password or not hmac.compare_digest(str(x_admin_password), configured):
        raise HTTPException(401, "Brak dostępu do testu OCR.")


def _annotation_box(item: dict[str, Any]) -> list[dict[str, int]]:
    vertices = ((item.get("boundingPoly") or {}).get("vertices") or [])
    return [
        {"x": int(v.get("x") or 0), "y": int(v.get("y") or 0)}
        for v in vertices
    ]


def _normalize_image_for_google(raw: bytes, index: int) -> tuple[bytes, str, int, int]:
    """Decode user upload with Pillow and re-encode as a standard RGB JPEG for Google Vision."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img = ImageOps.exif_transpose(img)
            width, height = img.size
            if width < 1 or height < 1:
                raise ValueError("invalid dimensions")
            if img.mode != "RGB":
                # JPEG has no alpha channel; flatten transparent pixels onto white.
                if "A" in img.getbands():
                    rgba = img.convert("RGBA")
                    background = Image.new("RGB", rgba.size, "white")
                    background.paste(rgba, mask=rgba.getchannel("A"))
                    img = background
                else:
                    img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=92, optimize=True)
            return out.getvalue(), "image/jpeg", width, height
    except Exception as exc:
        raise HTTPException(422, f"Zdjęcie {index}: nie udało się odczytać pliku jako obrazu ({exc}).") from exc


@app.post("/api/v1/vision/test-scan")
async def vision_test_scan(
    images: list[UploadFile] = File(...),
    provider: str = Form(default="google_ocr"),
    x_admin_password: str | None = Header(default=None, alias="X-Admin-Password"),
) -> dict[str, Any]:
    """Temporary EA FC vision benchmark. Accepts one or more images and never writes to Neon."""
    _require_vision_test_admin(x_admin_password)
    provider = str(provider or "google_ocr").strip().lower()
    aliases = {
        "google": "google_ocr",
        "google_cloud_vision": "google_ocr",
        "ocr": "google_ocr",
        "openai": "openai_luna",
        "luna": "openai_luna",
        "gemini": "gemini_38_flash",
        "gemini_flash": "gemini_36_flash",
        "gemini_flash_lite": "gemini_35_flash_lite",
    }
    provider = aliases.get(provider, provider)
    if provider not in {
        "google_ocr",
        "openai_luna",
        "gemini_38_flash",
        "gemini_37_flash",
        "gemini_36_flash",
        "gemini_35_flash_lite",
    }:
        raise HTTPException(422, "Nieznany provider testu Vision.")
    if not images:
        raise HTTPException(422, "Dodaj co najmniej jedno zdjęcie.")

    prepared: list[dict[str, Any]] = []
    for index, image in enumerate(images, start=1):
        content_type = str(image.content_type or "").lower()
        if content_type not in VISION_ALLOWED_TYPES:
            raise HTTPException(415, f"Zdjęcie {index}: obsługiwane są JPG, PNG i WEBP.")
        raw = await image.read()
        if not raw:
            raise HTTPException(422, f"Zdjęcie {index} jest puste.")
        if len(raw) > VISION_MAX_IMAGE_BYTES:
            raise HTTPException(413, f"Zdjęcie {index} ma więcej niż 12 MB.")
        normalized, normalized_type, width, height = _normalize_image_for_google(raw, index)
        prepared.append({
            "image_index": index,
            "filename": image.filename or f"image_{index}",
            "content_type": content_type,
            "bytes": len(raw),
            "normalized": normalized,
            "normalized_content_type": normalized_type,
            "normalized_bytes": len(normalized),
            "width": width,
            "height": height,
        })

    if provider == "google_ocr":
        api_key = _google_vision_api_key()
        if not api_key:
            raise HTTPException(503, "GOOGLE_VISION_API_KEY nie jest ustawiony na serwerze API.")
        requests_payload = [
            {
                "image": {"content": base64.b64encode(item["normalized"]).decode("ascii")},
                "features": [{"type": "TEXT_DETECTION"}],
            }
            for item in prepared
        ]
        started = time.perf_counter()
        url = f"https://vision.googleapis.com/v1/images:annotate?key={api_key}"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
                response = await client.post(url, json={"requests": requests_payload})
        except httpx.TimeoutException as exc:
            raise HTTPException(504, "Google Vision nie odpowiedział w ciągu 30 sekund.") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Nie udało się połączyć z Google Vision: {exc}") from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code >= 400:
            message = ((payload.get("error") or {}).get("message") if isinstance(payload, dict) else None) or response.text[:500]
            raise HTTPException(502, f"Google Vision API zwrócił błąd: {message}")
        google_responses = payload.get("responses") or []
        parsed_images: list[dict[str, Any]] = []
        for idx, meta in enumerate(prepared):
            item = google_responses[idx] if idx < len(google_responses) else {}
            google_error = item.get("error") or None
            annotations = item.get("textAnnotations") or []
            raw_text = str((annotations[0] or {}).get("description") or "") if annotations else ""
            text_items = [
                {"text": str(a.get("description") or ""), "box": _annotation_box(a)}
                for a in annotations[1:]
                if str(a.get("description") or "").strip()
            ]
            parsed_images.append({
                **{k: v for k, v in meta.items() if k != "normalized"},
                "ok": not bool(google_error),
                "raw_text": raw_text,
                "text_items": text_items,
                "detected_items": len(text_items),
                "google_error": google_error,
            })
        return {
            "provider": "google_ocr",
            "model": "Cloud Vision TEXT_DETECTION",
            "processing_time_ms": elapsed_ms,
            "image_count": len(parsed_images),
            "images": parsed_images,
            "saved_to_database": False,
        }

    if provider == "openai_luna":
        api_key = _openai_api_key()
        if not api_key:
            raise HTTPException(503, "OPENAI_API_KEY nie jest ustawiony na serwerze API.")
        content: list[dict[str, Any]] = [{"type": "input_text", "text": AI_EVENT_SCAN_PROMPT}]
        for item in prepared:
            encoded = base64.b64encode(item["normalized"]).decode("ascii")
            content.append({"type": "input_text", "text": f"IMAGE {item['image_index']}"})
            content.append({
                "type": "input_image",
                "image_url": f"data:image/jpeg;base64,{encoded}",
                "detail": "high",
            })
        body = {
            "model": "gpt-5.6-luna",
            "store": False,
            "reasoning": {"effort": "low"},
            "input": [{"role": "user", "content": content}],
            "text": {
                "verbosity": "low",
                "format": {
                    "type": "json_schema",
                    "name": "ea_fc_event_scan",
                    "strict": True,
                    "schema": AI_EVENT_SCAN_SCHEMA,
                },
            },
        }
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
                response = await client.post(
                    "https://api.openai.com/v1/responses",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=body,
                )
        except httpx.TimeoutException as exc:
            raise HTTPException(504, "OpenAI nie odpowiedział w ciągu 60 sekund.") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Nie udało się połączyć z OpenAI: {exc}") from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code >= 400:
            message = ((payload.get("error") or {}).get("message") if isinstance(payload, dict) else None) or response.text[:800]
            raise HTTPException(502, f"OpenAI API zwrócił błąd: {message}")
        raw_text = _extract_openai_output_text(payload)
        try:
            result = json.loads(raw_text)
        except Exception as exc:
            raise HTTPException(502, f"OpenAI nie zwrócił poprawnego JSON: {raw_text[:800]}") from exc
        result = _normalize_and_validate_event_scan_result(result)
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        estimated_cost = input_tokens * 0.20 / 1_000_000 + output_tokens * 1.20 / 1_000_000
        return {
            "provider": "openai_luna",
            "model": "gpt-5.6-luna",
            "processing_time_ms": elapsed_ms,
            "image_count": len(prepared),
            "result": result,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": int(usage.get("total_tokens") or input_tokens + output_tokens)},
            "estimated_cost_usd": round(estimated_cost, 8),
            "saved_to_database": False,
        }

    gemini_models = {
        "gemini_38_flash": "gemini-3.8-flash",
        "gemini_37_flash": "gemini-3.7-flash",
        "gemini_36_flash": "gemini-3.6-flash",
        "gemini_35_flash_lite": "gemini-3.5-flash-lite",
    }
    gemini_model = gemini_models[provider]

    api_key = _gemini_api_key()
    if not api_key:
        raise HTTPException(503, "GEMINI_API_KEY nie jest ustawiony na serwerze API.")
    parts: list[dict[str, Any]] = [{"text": AI_EVENT_SCAN_PROMPT}]
    for item in prepared:
        parts.append({"text": f"IMAGE {item['image_index']}"})
        parts.append({
            "inlineData": {
                "mimeType": "image/jpeg",
                "data": base64.b64encode(item["normalized"]).decode("ascii"),
            }
        })
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0,
            # generateContent REST expects the legacy structured-output fields here.
            # responseFormat.text.mimeType uses enum values in the REST schema and
            # rejects the literal "application/json". responseMimeType +
            # responseJsonSchema accepts standard JSON Schema (including nullable types).
            "responseMimeType": "application/json",
            "responseJsonSchema": AI_EVENT_SCAN_SCHEMA,
        },
    }
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
            response = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent",
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=body,
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Gemini nie odpowiedział w ciągu 60 sekund.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Nie udało się połączyć z Gemini: {exc}") from exc
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    try:
        payload = response.json()
    except Exception:
        payload = {}
    if response.status_code >= 400:
        message = ((payload.get("error") or {}).get("message") if isinstance(payload, dict) else None) or response.text[:800]
        raise HTTPException(502, f"Gemini API zwrócił błąd: {message}")
    raw_text = _extract_gemini_output_text(payload)
    try:
        result = json.loads(raw_text)
    except Exception as exc:
        raise HTTPException(502, f"Gemini nie zwrócił poprawnego JSON: {raw_text[:800]}") from exc
    result = _normalize_and_validate_event_scan_result(result)
    usage = payload.get("usageMetadata") or {}
    input_tokens = int(usage.get("promptTokenCount") or 0)
    answer_tokens = int(usage.get("candidatesTokenCount") or 0)
    thinking_tokens = int(usage.get("thoughtsTokenCount") or 0)
    output_tokens = answer_tokens + thinking_tokens

    # Current benchmark only needs a rough paid-tier estimate. Keep rates per model
    # isolated here so they are easy to refresh without touching the extraction logic.
    paid_rates = {
        "gemini_38_flash": (0.75, 3.75),
        "gemini_37_flash": (0.75, 3.75),
        "gemini_36_flash": (0.75, 3.75),
        "gemini_35_flash_lite": (0.30, 2.50),
    }
    input_rate, output_rate = paid_rates[provider]
    paid_estimate = input_tokens * input_rate / 1_000_000 + output_tokens * output_rate / 1_000_000
    return {
        "provider": provider,
        "model": gemini_model,
        "processing_time_ms": elapsed_ms,
        "image_count": len(prepared),
        "result": result,
        "usage": {
            "input_tokens": input_tokens,
            "answer_tokens": answer_tokens,
            "thinking_tokens": thinking_tokens,
            "total_tokens": int(usage.get("totalTokenCount") or input_tokens + output_tokens),
        },
        "paid_tier_estimated_cost_usd": round(paid_estimate, 8),
        "free_tier_may_apply": True,
        "saved_to_database": False,
    }



@app.post("/api/v1/tournaments/{tournament_id}/matches/{match_no}/scan-preview")
async def match_scan_preview(
    tournament_id: str,
    match_no: int,
    images: list[UploadFile] = File(...),
    authorization: str | None = Header(default=None),
    x_admin_password: str | None = Header(default=None, alias="X-Admin-Password"),
    historical: bool = False,
) -> dict[str, Any]:
    """Mixed Events + Summary scan for one real FIFA Night match.

    Both Events and Summary are preview-only until the existing result save.
    Summary is validated automatically, without an extra confirmation screen.
    """
    admin_ok=bool(x_admin_password and _admin_password() and hmac.compare_digest(str(x_admin_password), _admin_password()))
    if historical:
        if not admin_ok: _require_controller_header(authorization)
        try: db.event_edit_snapshot(tournament_id, match_no)
        except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    elif not admin_ok:
        _require_game_control(tournament_id, authorization)
    if not images:
        raise HTTPException(422, "Dodaj co najmniej jedno zdjęcie.")
    match=next((m for m in db.matches(tournament_id) if int(m.get('match_no') or 0)==int(match_no)),None)
    if not historical and match and (match.get('home_score') is not None or str(match.get('match_status') or 'pending')!='pending'):
        raise HTTPException(409,"Ten mecz został już rozstrzygnięty. Odśwież stan FIFA Night.")
    try:
        context=db.match_ai_context(tournament_id,int(match_no))
    except ValueError as exc:
        raise HTTPException(404,str(exc)) from exc

    prepared: list[dict[str, Any]]=[]
    for index,image in enumerate(images,start=1):
        content_type=str(image.content_type or "").lower()
        if content_type not in VISION_ALLOWED_TYPES:
            raise HTTPException(415,f"Zdjęcie {index}: obsługiwane są JPG, PNG i WEBP.")
        raw=await image.read()
        if not raw:
            raise HTTPException(422,f"Zdjęcie {index} jest puste.")
        if len(raw)>VISION_MAX_IMAGE_BYTES:
            raise HTTPException(413,f"Zdjęcie {index} ma więcej niż 12 MB.")
        normalized,normalized_type,width,height=_normalize_image_for_google(raw,index)
        prepared.append({
            "image_index":index,"filename":image.filename or f"image_{index}","content_type":content_type,"bytes":len(raw),
            "normalized":normalized,"normalized_content_type":normalized_type,"normalized_bytes":len(normalized),"width":width,"height":height,
        })

    total_started=time.perf_counter()
    summary_preview=None
    summary_meta: dict[str, Any]={"detected":False,"saved":False,"usable_for_awards":False,"parser_version":SUMMARY_PARSER_VERSION}
    classifier_usage: dict[str, Any]={}
    classifier_elapsed=0
    event_prepared=prepared

    # First pass: classify every screenshot and extract Summary only. If this
    # auxiliary pass ever fails, keep the old Events scanner working by falling
    # back to all images instead of breaking result entry.
    try:
        classified,classifier_payload,classifier_elapsed=await _openai_structured_vision(
            prepared,_summary_classifier_prompt(context),AI_SCREEN_CLASSIFY_SUMMARY_SCHEMA,"ea_fc_screen_classifier_summary",timeout_seconds=60.0
        )
        classifier_usage=classifier_payload.get("usage") or {}
        screen_types={}
        for row in classified.get("screens") or []:
            if not isinstance(row,dict):continue
            try:idx=int(row.get("image_index"))
            except Exception:continue
            screen_types[idx]=str(row.get("screen_type") or "unknown")
        # Unknown remains in the Events pass as a conservative fallback. Confirmed
        # Summary/other-stat tabs are kept away from the Events timeline parser.
        event_prepared=[x for x in prepared if screen_types.get(int(x["image_index"]),"unknown") in {"events","unknown"}]
        summary=classified.get("summary") or {}
        if bool(summary.get("present")):
            summary_meta["detected"]=True
            stats,confidence=_summary_to_storage(summary,context)
            # Only problematic reads get one bounded automatic retry. Keep a valid
            # first read if the retry is unavailable or less complete.
            issues=confidence.get('validation_issues') or []
            if issues or confidence.get('summary')=='low' or confidence.get('mapping')=='low' or not confidence.get('mapping_ok'):
                try:
                    indices=set(stats.get('source_image_indices') or [])
                    retry_images=[x for x in prepared if x['image_index'] in indices] or prepared
                    checked,retry_payload,retry_elapsed=await _openai_structured_vision(
                        retry_images,_summary_classifier_prompt(context)+"\nSECOND CHECK: inspect the Summary again, especially possession, signs, digits and team mapping.",
                        AI_SCREEN_CLASSIFY_SUMMARY_SCHEMA,"ea_fc_summary_recheck",timeout_seconds=25.0)
                    classifier_elapsed+=retry_elapsed
                    for k,v in (retry_payload.get('usage') or {}).items():
                        if k in ('input_tokens','output_tokens','total_tokens'):
                            classifier_usage[k]=int(classifier_usage.get(k) or 0)+int(v or 0)
                    if (checked.get('summary') or {}).get('present'):
                        retry_stats,retry_conf=_summary_to_storage(checked['summary'],context)
                        def quality(st,co):
                            return (bool(st.get('usable_for_awards')),sum(st.get(side,{}).get(k) is not None for side in ('home','away') for k in ('expected_goals','possession','shots','fouls')),-len(co.get('validation_issues') or []),co.get('summary')!='low')
                        if quality(retry_stats,retry_conf)>=quality(stats,confidence):
                            stats,confidence=retry_stats,retry_conf
                except HTTPException:
                    pass
            if stats.get('usable_for_awards'):
                summary_preview={"stats":stats,"confidence":confidence,"game_version":context.get('game_version'),"parser_version":SUMMARY_PARSER_VERSION,
                    "tournament_id":str(tournament_id),"match_no":int(match_no),"participants":context.get('participants') or []}
            summary_meta.update({
                "saved":False,"usable_for_awards":bool(stats.get("usable_for_awards")),
                "source_image_indices":stats.get("source_image_indices") or [],
                "mapping_confidence":confidence.get("mapping"),"summary_confidence":confidence.get("summary"),
            })
    except HTTPException as exc:
        summary_meta["warning"]="Klasyfikacja Summary nie powiodła się; Events zeskanowano w trybie zgodności."
        summary_meta["classifier_status_code"]=exc.status_code
        event_prepared=prepared

    event_payload: dict[str, Any]={}
    event_elapsed=0
    if event_prepared:
        # Run the independent card read concurrently, so a second full sequential
        # AI request does not slow down the normal match entry flow.
        main_read,card_read=await asyncio.gather(
            _openai_structured_vision(event_prepared,_match_event_scan_prompt(context),MATCH_EVENT_SCAN_SCHEMA,"ea_fc_match_scan",timeout_seconds=75.0),
            _recheck_card_icons(event_prepared))
        event_result,event_payload,event_elapsed=main_read
        cards,card_payload,card_elapsed=card_read
        corrected=_apply_card_recheck(event_result,cards)
        event_elapsed=max(event_elapsed,card_elapsed)
        usage=event_payload.get("usage") or {}
        event_payload["usage"]=usage
        for key in ("input_tokens","output_tokens","total_tokens"):
            usage[key]=int(usage.get(key) or 0)+int((card_payload.get("usage") or {}).get(key) or 0)
        event_result=_map_scan_to_fifa_context(event_result,context)
        event_result["card_recheck"]={"completed":bool(cards),"corrected_rows":corrected}
        event_result=_resolve_scan_footballer_names(event_result,context)
    else:
        event_result=_empty_event_scan_result(context)

    event_usage=event_payload.get("usage") or {}
    input_tokens=int(classifier_usage.get("input_tokens") or 0)+int(event_usage.get("input_tokens") or 0)
    output_tokens=int(classifier_usage.get("output_tokens") or 0)+int(event_usage.get("output_tokens") or 0)
    total_tokens=int(classifier_usage.get("total_tokens") or 0)+int(event_usage.get("total_tokens") or 0)
    if total_tokens<=0: total_tokens=input_tokens+output_tokens
    estimated_cost=input_tokens*0.20/1_000_000+output_tokens*1.20/1_000_000
    elapsed_ms=round((time.perf_counter()-total_started)*1000)
    return {
        "provider":"openai_luna","model":"gpt-5.6-luna","processing_time_ms":elapsed_ms,"image_count":len(prepared),
        "context":context,"result":event_result,
        "usage":{"input_tokens":input_tokens,"output_tokens":output_tokens,"total_tokens":total_tokens},
        "estimated_cost_usd":round(estimated_cost,8),
        "saved_to_database":False,
        "summary_scan":summary_meta,
        "summary_saved_to_database":False,
        "summary_preview":summary_preview,
        "phase_times_ms":{"classify_summary":classifier_elapsed,"events":event_elapsed},
    }

@app.post("/api/v1/auth/controller")
def controller_login(payload: ControllerLogin) -> dict[str, Any]:
    configured = _admin_password()
    if not configured:
        raise HTTPException(503, "ADMIN_PASSWORD nie jest ustawione na serwerze API.")
    if not hmac.compare_digest(payload.password, configured):
        raise HTTPException(401, "Nieprawidłowe hasło administratora.")
    token, expires_at = issue_controller_token()
    return {"token": token, "expires_at": expires_at, "scope": "controller"}


@app.get("/api/v1/auth/me")
def auth_me(_claims: dict[str, Any] = Depends(require_controller)) -> dict[str, Any]:
    return {"controller": True}


@app.post("/api/v1/settings/team-mode")
def set_team_mode(payload: TeamModePayload, _claims: dict[str, Any] = Depends(require_controller)) -> dict[str, Any]:
    mode=db.set_team_mode(payload.team_mode)
    return {
        "team_mode":mode,
        "team_mode_effective_by_version":{v:effective_team_mode(v,mode) for v in GAME_VERSIONS},
        "national_mode_available_versions":["FC27"],
    }


@app.post("/api/v1/settings/fc27-real-ban")
def set_fc27_real_ban(payload: Fc27RealBanPayload, _claims: dict[str, Any] = Depends(require_controller)) -> dict[str, Any]:
    enabled=db.set_fc27_real_banned(bool(payload.enabled))
    return {
        "fc27_real_banned":enabled,
        "fc27_club_pool":allowed_teams(5,"FC27","clubs",enabled),
        "fc27_wildcard_suggestions":db.wildcard_team_suggestions("FC27","clubs",enabled),
        "strong_clubs":["PSG","FC Barcelona"] if enabled else ["PSG","FC Barcelona","Real Madryt"],
    }


def _special_event_payload(tid: str, fmt: str) -> dict[str, Any] | None:
    """Return one normalized in-tournament draw/reveal card for the mobile clients."""
    try:
        if fmt == "double7":
            state = db.double7_combined_draw_state(tid)
            if state and not state.get("ack"):
                return {"kind": "double7_combined", "selected": bool(state.get("selected")), **state}
        if fmt == "double8":
            state = db.double_wb_draw_state(tid)
            if state and not state.get("ack"):
                return {"kind": "double8_wb", "selected": bool(state.get("selected")), **state}
        if fmt == "double5":
            state = db.double5_draw_state(tid)
            if state and not state.get("ack"):
                return {"kind": "double5_opponent", "selected": bool(state.get("selected")), **state}
        if fmt in ("groups6", "groups6_full", "groups7", "groups7_sf", "groups8_sf", "groups8_barrage", "groups10_sf"):
            state = db.group_playoff_reveal_state(tid)
            if state:
                # Pairings are already prepared by the scheduler; on mobile the user
                # only acknowledges the reveal before play continues.
                return {"kind": "group_playoffs", "selected": True, **state}
        # Generic visible-draw queue works across formats. It is populated only when
        # 2+ equally legal variants survived the format-specific hard constraints.
        state=db.big_visible_draw_state(tid)
        if state:return state
    except Exception:
        return None
    return None


def _setup_payload(tid: str) -> dict[str, Any]:
    b = db.setup_bundle(tid)
    t = b.get("tournament") or {}
    meta = b.get("meta") or {}
    extra = meta.get("extra") or {}
    players = b.get("players") or []
    fmt = str(meta.get("format_key") or "")
    player_rows = [{
        "player_id": p.get("player_id"), "name": p.get("name"), "team": p.get("team"),
        "team_reveal_order": int(p.get("team_reveal_order") or 0),
        "team_revealed": bool(int(p.get("team_revealed") or 0)),
        "group_name": p.get("group_name") or "",
    } for p in players]
    try:
        available = db.available_draft_teams(tid) if str(t.get("phase") or "") == "team_draft" else []
    except Exception:
        available = []
    try:
        wildcard_suggestions = db.available_wildcard_suggestions(tid)
    except Exception:
        wildcard_suggestions = db.wildcard_team_suggestions(
            normalize_game_version(t.get("game_version")),
            effective_team_mode(t.get("game_version"),extra.get("team_mode") or "clubs"),
        )
    try:
        remaining_wheel_pool = db.remaining_wheel_pool(tid) if str(t.get("phase") or "") == "team_draw" else []
    except Exception:
        remaining_wheel_pool = []
    tournament_payload = {
        "id": tid, "status": t.get("status"), "phase": t.get("phase"),
        "is_test": bool(int(t.get("is_test") or 0)), "game_version": normalize_game_version(t.get("game_version")),
        "team_mode": effective_team_mode(t.get("game_version"),extra.get("team_mode") or "clubs"),
        "real_helper_available": real_helper_available(t.get("game_version"),extra.get("team_mode") or "clubs"),
        "player_count": int(meta.get("player_count") or len(players)),
        "format_key": fmt, "format_label": FORMAT_LABELS.get(fmt, fmt),
        "format_matches": FORMAT_MATCH_COUNTS.get(fmt, ""),
        "stake_per_player": float(extra.get("stake_per_player") or 0),
    }
    # PWA/APK must not receive the Streamlit-only administrative draw-profile
    # configuration.  It has already been applied server-side when assignments
    # were created, so clients neither need nor should see its snapshot.
    mobile_extra={k:v for k,v in extra.items() if k!="fc27_real_player_handicap_snapshot"}
    meta_payload = {
        "extra": {
            **mobile_extra,
            "draft_order_revealed": bool(extra.get("draft_order_revealed")),
            "draft_redraw_count": int(extra.get("draft_redraw_count") or 0),
            "pending_wildcard": extra.get("pending_wildcard"),
        },
        "draw": meta.get("draw") or {},
        "draw_revealed": bool(int(meta.get("draw_revealed") or 0)),
        "redraw_count": int(meta.get("redraw_count") or 0),
        "team_pool": list(meta.get("team_pool") or []),
    }
    # Hybrid response keeps the API convenient for the final app while remaining
    # easy to inspect from older/debug clients.
    return {
        "tournament": tournament_payload, "meta": meta_payload, "players": player_rows,
        "draft_available": available, "wildcard_suggestions": wildcard_suggestions,
        "pending_wildcard": extra.get("pending_wildcard"),
        "remaining_wheel_pool": remaining_wheel_pool,
        "structure_preview": b.get("structure_preview") or [],
        **tournament_payload,
        "team_pool": meta_payload["team_pool"], "draw": meta_payload["draw"],
        "draw_revealed": meta_payload["draw_revealed"], "redraw_count": meta_payload["redraw_count"],
        "draft_order_revealed": bool(extra.get("draft_order_revealed")),
        "draft_redraw_count": int(extra.get("draft_redraw_count") or 0),
        "available_draft_teams": available,
    }


def live_payload() -> dict[str, Any]:
    tournament = db.current_tournament()
    if not tournament:
        return {"server_time": utc_now(), "api_version": API_VERSION, "tournament": None}

    tid = str(tournament["id"])
    phase=str(tournament.get("phase") or "")
    # During setup there are no playable matches yet; return the setup state directly.
    if phase in {"draft_order","team_draft","team_draw","structure_draw"}:
        setup=_setup_payload(tid)
        return {"server_time": utc_now(), "api_version": API_VERSION, "tournament": {
            "id":tid,"status":tournament.get("status"),"phase":phase,"is_test":bool(int(tournament.get("is_test") or 0)),
            "game_version": normalize_game_version(tournament.get("game_version")), "player_count":setup["player_count"],"format_key":setup["format_key"],"format_label":setup["format_label"],
            "format_matches":setup["format_matches"],"created_at":tournament.get("created_at"),"completed_at":tournament.get("completed_at"),
            "players":setup["players"],"current_match":None,"current_context":None,"next_match":None,"schedule":[],"standings":{},
            "live_scorers":[],"summary":None,"setup":setup,"special_event":None,"special_draw":None,
            "controls":{},"defer":{"allowed":False},"skip":{"allowed":False},"forfeit":{"allowed":False},"active_absences":[],
        }}

    bundle = db.bundle(tid)
    meta = bundle.get("meta") or {}
    extra = meta.get("extra") or {}
    matches = bundle.get("matches") or []
    schedule_raw = db.live_schedule_from(matches, extra)
    current_raw = db.current_match_from(matches, extra)
    current_context = None
    if current_raw and current_raw.get("home_player_id") and current_raw.get("away_player_id"):
        try: current_context = db.match_context(current_raw["home_player_id"], current_raw["away_player_id"])
        except Exception: current_context = None
    current_no = int(current_raw.get("match_no") or 0) if current_raw else 0
    if current_raw:
        # One public NEXT source for API + Streamlit.  It is derived from the same
        # iterative scheduler projection as the public M1/M2 timetable; uncertain KO
        # unlocks deliberately return no NEXT until the current result is known.
        next_raw = db.visible_next_match_from(matches, current_no, extra)
    else:
        next_raw = None
    group_tiebreak = {"required": False}
    if current_raw and str(current_raw.get("stage") or "")=="GROUP":
        try: group_tiebreak = db.group_match_tiebreak_context(tid,current_no)
        except Exception: group_tiebreak = {"required": False}
    try: standings = db.standings(tid)
    except Exception: standings = {}
    try: scorers = db.tournament_live_scorers(tid, 5)
    except Exception: scorers=[]
    fmt = str(meta.get("format_key") or tournament.get("format_key") or "")
    summary = None
    if str(tournament.get("status")) == "completed":
        try: summary=db.tournament_summary(tid)
        except Exception: summary=None
    controls={}
    if current_raw:
        try: controls["defer"]=db.can_defer_match(tid,current_no)
        except Exception: controls["defer"]={"allowed":False}
        try: controls["skip"]=db.can_skip_match(tid,current_no)
        except Exception: controls["skip"]={"allowed":False}
        controls["forfeit"]={"allowed":bool(current_raw.get("home_player_id") and current_raw.get("away_player_id") and current_raw.get("home_score") is None)}
    try: absences=db.active_absences(tid)
    except Exception: absences=[]
    special=_special_event_payload(tid,fmt) if str(tournament.get("status"))=="active" else None
    display_by_no={int(m.get("match_no") or 0):int(m.get("display_match_no") or m.get("match_no") or 0) for m in schedule_raw}
    if current_raw:
        current_raw=dict(current_raw,display_match_no=display_by_no.get(current_no,current_no))
    if next_raw:
        next_no=int(next_raw.get("match_no") or 0)
        next_raw=dict(next_raw,display_match_no=display_by_no.get(next_no,next_no))
    current_clean=clean_match(current_raw) if current_raw else None
    if current_clean is not None: current_clean["group_tiebreak"]=group_tiebreak
    def display_route(text):
        return re.sub(r"\bM(\d+)\b",lambda mm:f"M{display_by_no.get(int(mm.group(1)),int(mm.group(1)))}",str(text or ""))
    schedule_clean=[]
    for raw in schedule_raw:
        item=clean_match(raw)
        item["home_source_display"]=display_route(item.get("home_source_display")) or item.get("home_source_display")
        item["away_source_display"]=display_route(item.get("away_source_display")) or item.get("away_source_display")
        if int(item.get("match_no") or 0)==current_no:
            item["group_tiebreak"]=group_tiebreak
        schedule_clean.append(item)
    next_clean=clean_match(next_raw) if next_raw else None
    if not int(tournament.get('is_test') or 0):
        cards=[m for m in (current_clean,next_clean) if m]
        played_cards=[m for m in schedule_clean if m.get('home_score') is not None and m.get('match_status')!='forfeit']
        all_cards=cards+played_cards
        previews=db.competition_preview([dict(m,tournament_id=tid) for m in all_cards]) if all_cards else []
        for m,preview in zip(all_cards,previews):
            if preview:
                m['elo_result' if m.get('home_score') is not None else 'competition']=preview
    if extra.get('two_leg'):controls['forfeit']={'allowed':False}
    return {
        "server_time": utc_now(), "api_version": API_VERSION,
        "tournament": {
            "id": tid, "status": tournament.get("status"), "phase": tournament.get("phase"),
            "is_test": bool(int(tournament.get("is_test") or 0)), "game_version": normalize_game_version(tournament.get("game_version")),
            "team_mode": effective_team_mode(tournament.get("game_version"),extra.get("team_mode") or "clubs"),
            "real_helper_available": real_helper_available(tournament.get("game_version"),extra.get("team_mode") or "clubs"),
            "player_count": int(meta.get("player_count") or tournament.get("player_count") or 0),
            "format_key": fmt, "format_label": "Dwumecz 1 vs 1" if extra.get("two_leg") else FORMAT_LABELS.get(fmt, fmt), "format_matches": "2 mecze" if extra.get("two_leg") else FORMAT_MATCH_COUNTS.get(fmt, ""),
            "created_at": tournament.get("created_at"), "completed_at": tournament.get("completed_at"),
            "players": [{"player_id":p.get("player_id"),"name":p.get("name"),"team":p.get("team"),"group_name":p.get("group_name")} for p in (bundle.get("players") or [])],
            "current_match": current_clean,
            "current_context": current_context if not special else None,
            "analysis": live_analysis(db,bundle,current_raw,standings) if current_raw and not special else None,
            "next_match": next_clean,
            "schedule": schedule_clean, "standings": standings, "live_scorers": scorers,
            "summary": summary, "setup": None, "special_event": special, "special_draw": special,
            "stake_per_player": float(extra.get("stake_per_player") or 0),
            "cash_player_ids": [str(x) for x in (extra.get("cash_player_ids") or [])],
            "cash_player_names": list(extra.get("cash_player_names") or []),
            "jackpot_cents": db.current_jackpot_cents(),
            "controls": controls, "defer": controls.get("defer") or {"allowed": False},
            "skip": controls.get("skip") or {"allowed": False}, "forfeit": controls.get("forfeit") or {"allowed": False}, "active_absences": absences,
        },
    }


@app.get("/api/v1/live")
def get_live() -> dict[str, Any]:
    return live_payload()


@app.get("/api/v1/tv/feed/{tournament_id}")
def get_tv_feed(tournament_id: str) -> dict[str, Any]:
    """Small public feed for the Streamlit TV synchronizer.

    The TV browser polls this endpoint frequently during draws.  Events are queued in
    the database, so a quick sequence of phone clicks is replayed in order instead of
    being collapsed into the last visible state.
    """
    current=db.current_tournament()
    if not current or str(current.get("id"))!=str(tournament_id):
        raise HTTPException(404,"Ten FIFA Night nie jest już aktywną rozgrywką.")
    return db.tv_feed(tournament_id,40)


@app.get("/api/v1/config")
def get_config() -> dict[str, Any]:
    formats: dict[str, list[dict[str, str]]] = {}
    format_keys = {
        3: ["league3_final"], 4: ["league4_final", "double4"], 5: ["double5", "league5_final"],
        6: ["groups6", "groups6_full", "double6"], 7: ["double7", "groups7", "groups7_sf"],
        8: ["groups8_sf", "knockout8", "double8", "groups8_barrage", "swiss8"],
        9: ["groups9_final4", "groups9_barrage_final3", "groups9_top8", "double9"],
        10: ["groups10_sf", "swiss10", "double10"],
    }
    for count, keys in format_keys.items():
        formats[str(count)] = [{"key": k, "label": FORMAT_LABELS.get(k, k), "matches": FORMAT_MATCH_COUNTS.get(k, "")} for k in keys]
    official_names=db.official_player_names()
    team_mode=db.team_mode_setting()
    fc27_real_banned=db.fc27_real_banned_setting()
    return {
        "api_version": API_VERSION,
        "players": official_names,
        "official_names": official_names,
        "last_player_count": db.last_player_count(),
        "last_lineups": {str(n): db.last_lineup(n) for n in range(3, 11)},
        "last_stake": db.last_stake(),
        "jackpot_cents": db.current_jackpot_cents(),
        "game_versions": list(GAME_VERSIONS),
        "team_mode": team_mode,
        "team_modes": list(TEAM_MODES),
        "fc27_real_banned": fc27_real_banned,
        "team_mode_effective_by_version": {v:effective_team_mode(v,team_mode) for v in GAME_VERSIONS},
        "national_mode_available_versions": ["FC27"],
        "fixed_teams": fixed_teams_for_version("FC26",team_mode),
        "team_pools": {v:{str(n):allowed_teams(n,v,team_mode,fc27_real_banned if v=="FC27" else False) for n in range(3,11)} for v in GAME_VERSIONS},
        "wildcard_suggestions_by_version": {v:db.wildcard_team_suggestions(v,team_mode,fc27_real_banned if v=="FC27" else False) for v in GAME_VERSIONS},
        "wildcard_suggestions": db.wildcard_team_suggestions("FC26",team_mode),
        "real_helper_team": REAL_HELPER_TEAM,
        "real_helper_available_by_version": {v:real_helper_available(v,team_mode) for v in GAME_VERSIONS},
        "formats": formats,
        "format_labels": FORMAT_LABELS,
        "format_match_counts": FORMAT_MATCH_COUNTS,
    }


@app.post("/api/v1/tournaments")
def create_tournament(payload: CreateTournamentPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _ensure_can_start(bool(payload.is_test), authorization)
    try:
        game_version=normalize_game_version(payload.game_version)
        team_mode=db.team_mode_setting()
        fc27_real_banned=db.fc27_real_banned_setting() if game_version=="FC27" and effective_team_mode(game_version,team_mode)=="clubs" else False
        teams=allowed_teams(int(payload.player_count),game_version,team_mode,fc27_real_banned)
        tid=db.create_tournament(payload.player_names,int(payload.player_count),payload.format_key,teams,bool(payload.is_test),float(payload.stake_per_player),payload.cash_flags or None,game_version,team_mode)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"id":tid,"live":live_payload()}


@app.post("/api/v1/duels")
def create_duel(payload: CreateDuelPayload) -> dict[str, Any]:
    current=db.current_tournament()
    if current and str(current.get("status") or "") == "active": raise HTTPException(409,"Najpierw zakończ albo zresetuj bieżący FIFA Night.")
    if current: db.start_new()
    try: tid=db.create_duel(payload.player_names,payload.team_names,False,float(payload.stake_per_player),payload.cash_flags or None,payload.game_version,db.team_mode_setting(),two_leg=payload.two_leg)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"id":tid,"live":live_payload()}


@app.get("/api/v1/tournaments/{tournament_id}/setup")
def get_setup(tournament_id: str) -> dict[str, Any]:
    _current_tournament_or_409(tournament_id)
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/test-mode")
def set_test_mode(tournament_id: str, payload: TestModePayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    _current_tournament_or_409(tournament_id)
    try: db.set_test_mode(tournament_id,bool(payload.is_test))
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


def _setup_action_control(tid: str, authorization: str | None) -> None:
    _require_game_control(tid,authorization)


@app.post("/api/v1/tournaments/{tournament_id}/draft/reveal")
def draft_reveal(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.reveal_draft_order(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/draft/reroll")
def draft_reroll(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.reroll_draft_order(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/draft/confirm")
def draft_confirm(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.confirm_draft_order(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)




@app.post("/api/v1/tournaments/{tournament_id}/real-helper")
def real_helper(tournament_id: str, payload: RealHelperPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: assigned=db.assign_real_helper(tournament_id,payload.player_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"assigned":assigned,"live":live_payload()}

@app.post("/api/v1/tournaments/{tournament_id}/draft/pick")
def draft_pick(tournament_id: str, payload: DraftPickPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.draft_pick(tournament_id,payload.player_id,payload.slot,payload.wildcard_name)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/teams/reveal")
def teams_reveal(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: revealed=db.reveal_next_team(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"revealed":revealed,"setup":_setup_payload(tournament_id)}


@app.post("/api/v1/tournaments/{tournament_id}/wildcard/confirm")
def wildcard_confirm(tournament_id: str, payload: WildcardPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: team=db.confirm_wildcard_team(tournament_id,payload.player_id,payload.team_name)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"team":team,"setup":_setup_payload(tournament_id)}


@app.post("/api/v1/tournaments/{tournament_id}/teams/finish")
def teams_finish(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.start_structure_draw(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/structure/reveal")
def structure_reveal(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.reveal_structure(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/structure/reroll")
def structure_reroll(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.reroll_structure(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return _setup_payload(tournament_id)


@app.post("/api/v1/tournaments/{tournament_id}/structure/confirm")
def structure_confirm(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _setup_action_control(tournament_id,authorization)
    try: db.confirm_structure(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/special/{kind}/reveal")
def special_reveal(tournament_id: str, kind: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    try:
        if kind=="double7_combined": db.reveal_double7_combined_draw(tournament_id)
        elif kind=="double8_wb": db.reveal_double_wb_draw(tournament_id)
        elif kind=="double5_opponent": db.reveal_double5_opponent(tournament_id)
        elif str(kind).startswith("double") or str(kind).startswith("tiebreak_"): db.reveal_big_visible_draw(tournament_id,kind)
        else: raise ValueError("To losowanie nie ma osobnej akcji losuj.")
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/special/{kind}/ack")
def special_ack(tournament_id: str, kind: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    try:
        if kind=="double7_combined": db.ack_double7_combined_draw(tournament_id)
        elif kind=="double8_wb": db.ack_double_wb_draw(tournament_id)
        elif kind=="double5_opponent": db.ack_double5_draw(tournament_id)
        elif kind=="group_playoffs": db.ack_group_playoffs(tournament_id)
        else: db.ack_big_visible_draw(tournament_id,kind)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/new")
def start_new_tournament(tournament_id: str) -> dict[str, Any]:
    current = db.current_tournament()
    if current and str(current.get("id")) != str(tournament_id):
        raise HTTPException(409, "Na serwerze jest już inna bieżąca rozgrywka.")
    if current and str(current.get("status") or "") == "active":
        raise HTTPException(409, "Najpierw zakończ albo zresetuj bieżącą rozgrywkę.")
    db.start_new()
    return live_payload()


@app.get("/api/v1/stats/players")
def get_player_stats() -> dict[str, Any]:
    with db.connect() as conn:official=db._official_matches_conn(conn)
    return {"players": db.all_time_stats(), "elo_ranking":db.elo_ranking(official),"belt_holder_id":db.belt_state(official).get("holder_id"), "server_time": utc_now()}


@app.get("/api/v1/stats/badges")
def get_badge_stats() -> dict[str, Any]:
    return db.badge_collection_stats(db.achievement_center())


@app.get("/api/v1/stats/records")
def get_records() -> dict[str, Any]:
    return {"records": db.all_time_records(), "server_time": utc_now()}


@app.get("/api/v1/stats/teams-scorers")
def get_teams_scorers() -> dict[str, Any]:
    return {"teams":db.team_stats(),"scorers":db.scorer_stats(),"event_stats":db.player_event_stats(),"server_time":utc_now()}


@app.get("/api/v1/stats/finance")
def get_finance_stats() -> dict[str, Any]:
    return {"ranking":db.financial_ranking(),"tournaments":db.settlement_tournaments(200),"jackpot_cents":db.current_jackpot_cents()}


@app.get("/api/v1/stats/teams")
def get_team_stats() -> dict[str, Any]:
    return {"teams": db.team_stats(), "server_time": utc_now()}

@app.get("/api/v1/stats/scorers")
def get_scorer_stats() -> dict[str, Any]:
    return {"scorers": db.scorer_stats(), "server_time": utc_now()}

@app.get("/api/v1/finance/tournaments")
def get_finance_tournaments() -> dict[str, Any]:
    data = get_finance_stats()
    return {"items": data.get("tournaments") or [], "ranking": data.get("ranking") or [], "jackpot_cents": data.get("jackpot_cents") or 0}


@app.get("/api/v1/stats/belt")
def get_belt():
    return db.belt_state()


@app.get("/api/v1/stats/compare/{first}/{second}")
def compare_players(first: str, second: str):
    from rivalry import comparison_rows
    if first==second:raise HTTPException(422,"Wybierz dwóch różnych graczy.")
    a,b=db.player_profile(first),db.player_profile(second)
    if not a or not b:raise HTTPException(404,"Nie znaleziono gracza.")
    return {'a':a,'b':b,'rows':comparison_rows(db,a,b)}


@app.get("/api/v1/players/{player_id}")
def get_player_profile(player_id: str) -> dict[str, Any]:
    profile = db.player_profile(player_id)
    if not profile: raise HTTPException(404, "Nie znaleziono gracza.")
    center=None
    try:
        center = db.achievement_center()
        achievement = next((p for p in center.get("players", []) if str(p.get("player_id")) == str(player_id)), None)
        if achievement is not None:
            achievement={**achievement,"catalog":center.get("catalog") or [],"rarity":db.badge_collection_stats(center)["rarity"]}
    except Exception: achievement = None
    try: awards = db.player_award_wins(player_id)
    except Exception: awards = []
    try: trophy=db.player_trophy_case(player_id,center=center,awards=awards)
    except Exception: trophy={}
    try: event_stats=db.player_detailed_event_stats(player_id)
    except Exception: event_stats={}
    return {"profile": profile, "achievement": achievement, "awards": awards, "trophy_case":trophy,"event_stats":event_stats}


def _current_awards_year() -> int:
    return datetime.now(timezone.utc).year


def _season_payload_or_404(season_no: int) -> dict[str, Any]:
    if int(season_no) < 1:
        raise HTTPException(422, "Nieprawidłowy sezon.")
    current=db.current_awards_season(); current_no=int(current.get("season_no") or 1)
    if int(season_no)==current_no:
        data=db.cached_annual_awards(_current_awards_year())
        if int((data.get("season") or {}).get("season_no") or 0)==int(season_no):
            return data
        # Season closed between the navigation read and the calculation.
        # Never return a new season under the old season's cache key.
    snap=db.awards_season_snapshot(int(season_no))
    if not snap:
        raise HTTPException(404, "Nie znaleziono sezonu Awards.")
    return snap


def _require_current_awards_season(season_no: int) -> dict[str, Any]:
    current=db.current_awards_season(); current_no=int(current.get("season_no") or 1)
    if int(season_no)!=current_no:
        raise HTTPException(409, "Sterowanie Galą jest dostępne tylko dla bieżącego sezonu.")
    return current


@app.get("/api/v1/awards-seasons")
def get_awards_seasons() -> dict[str, Any]:
    current=db.current_awards_season()
    history=list(db.awards_season_history() or [])
    rows=[dict(x) for x in history if isinstance(x,dict)]
    rows=[x for x in rows if int(x.get("season_no") or -1)!=int(current.get("season_no") or 1)]
    rows.append(dict(current))
    rows.sort(key=lambda x:int(x.get("season_no") or 0))
    return {"current":current,"seasons":rows,"gala_nav_visible":db.awards_gala_nav_visible(_current_awards_year()),"server_time":utc_now()}


@app.get("/api/v1/awards-season/{season_no}")
def get_awards_season(season_no: int) -> dict[str, Any]:
    return _season_payload_or_404(int(season_no))


# Old clients can poll faster than Neon responds. Share only concurrent reads,
# not completed responses, so polling never creates one sync thread per tick.
_gala_reads: dict[tuple, asyncio.Task] = {}

async def _coalesced_gala_read(key: tuple, fn, *args):
    task=_gala_reads.get(key)
    if task is None or task.done():
        task=asyncio.create_task(run_in_threadpool(fn,*args))
        _gala_reads[key]=task
        def finished(done):
            if _gala_reads.get(key) is done:
                _gala_reads.pop(key,None)
            # Observe failures even when all clients have disconnected.
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
    return await asyncio.shield(task)

@app.get("/api/v1/gala-season/{season_no}")
async def get_awards_gala_season(season_no: int) -> dict[str, Any]:
    return await _coalesced_gala_read(("season",season_no),_get_awards_gala_season,season_no)

def _get_awards_gala_season(season_no: int) -> dict[str, Any]:
    current=db.current_awards_season(); current_no=int(current.get("season_no") or 1)
    if int(season_no)==current_no:
        data=db.awards_gala_status(_current_awards_year())
        return {**data,"season":current,"closed":False}
    snap=_season_payload_or_404(int(season_no))
    gala=dict(snap.get("gala") or {})
    season=dict(snap.get("season") or {"season_no":int(season_no),"label":f"Sezon {int(season_no)}"})
    return {**gala,"season":season,"closed":True,"available":False}


@app.post("/api/v1/gala-season/{season_no}/wrapped")
def start_awards_wrapped_season(season_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization); season=_require_current_awards_season(int(season_no))
    log=logging.getLogger("uvicorn.error")
    started=time.monotonic()
    log.info("R49 Wrapped: start season=%s",season_no)
    try:
        result=db.start_awards_wrapped(_current_awards_year(),season_no)
        return {**result,"season":season,"closed":False}
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    finally:
        log.info("R49 Wrapped: request finished season=%s elapsed=%.2fs",season_no,time.monotonic()-started)


@app.post("/api/v1/gala-season/{season_no}/start")
def start_awards_gala_season(season_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization); season=_require_current_awards_season(int(season_no))
    try:return {**db.start_awards_gala(_current_awards_year()),"season":season,"closed":False}
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@app.post("/api/v1/gala-season/{season_no}/next")
def next_awards_gala_season(season_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization); season=_require_current_awards_season(int(season_no))
    try:return {**db.advance_awards_gala(_current_awards_year()),"season":season,"closed":False}
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@app.post("/api/v1/gala-season/{season_no}/replay")
def replay_awards_gala_season(season_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization); season=_require_current_awards_season(int(season_no))
    try:return {**db.replay_awards_gala_category(_current_awards_year()),"season":season,"closed":False}
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@app.post("/api/v1/gala-season/{season_no}/reset")
def reset_awards_gala_season(season_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization); season=_require_current_awards_season(int(season_no))
    return {**db.reset_awards_gala(_current_awards_year()),"season":season,"closed":False}


@app.get("/api/v1/awards/{year}")
def get_awards(year: int) -> dict[str, Any]:
    if year < 2020 or year > 2100: raise HTTPException(422, "Nieprawidłowy rok.")
    return db.cached_annual_awards(int(year))


@app.get("/api/v1/gala/{year}")
async def get_awards_gala(year: int) -> dict[str, Any]:
    if year < 2020 or year > 2100: raise HTTPException(422, "Nieprawidłowy rok.")
    return await _coalesced_gala_read(("year",year),db.awards_gala_status,int(year))


@app.post("/api/v1/gala/{year}/start")
def start_awards_gala(year: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    try:return db.start_awards_gala(int(year))
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@app.post("/api/v1/gala/{year}/next")
def next_awards_gala(year: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    try:return db.advance_awards_gala(int(year))
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@app.post("/api/v1/gala/{year}/replay")
def replay_awards_gala(year: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    try:return db.replay_awards_gala_category(int(year))
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@app.post("/api/v1/gala/{year}/tv-ready")
def awards_gala_tv_ready(year: int, current_index: int | None = None) -> dict[str, Any]:
    # Public/idempotent TV acknowledgement. It can only start the clock of the
    # category that is already armed by an authenticated controller action.
    return db.mark_awards_gala_tv_ready(int(year),current_index)


@app.post("/api/v1/gala/{year}/reset")
def reset_awards_gala(year: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    return db.reset_awards_gala(int(year))


@app.get("/api/v1/milestones")
def get_milestones() -> dict[str, Any]:
    return db.global_milestones()


@app.get("/api/v1/tournaments/{tournament_id}/matches/{match_no}/scorer-options")
def scorer_options(tournament_id: str, match_no: int) -> dict[str, Any]:
    match = next((m for m in db.matches(tournament_id) if int(m.get("match_no") or 0) == int(match_no)), None)
    if not match: raise HTTPException(404, "Nie znaleziono meczu.")
    return {
        "home":{"team":match.get("home_team") or "","options":db.team_scorer_options(match.get("home_team") or "") if match.get("home_team") else []},
        "away":{"team":match.get("away_team") or "","options":db.team_scorer_options(match.get("away_team") or "") if match.get("away_team") else []},
    }


@app.post("/api/v1/tournaments/{tournament_id}/matches/{match_no}/scorers")
def add_match_scorer(tournament_id: str, match_no: int, payload: AddScorerPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    match=next((m for m in db.matches(tournament_id) if int(m.get("match_no") or 0)==int(match_no)),None)
    if not match: raise HTTPException(404,"Nie znaleziono meczu.")
    side=payload.side.lower().strip()
    if side not in {"home","away"}: raise HTTPException(422,"Strona musi być home albo away.")
    team=str(match.get(f"{side}_team") or "").strip()
    if not team: raise HTTPException(422,"Brak drużyny dla tej strony meczu.")
    try: db.add_team_scorers(team,[payload.name.strip()])
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return scorer_options(tournament_id,match_no)


def _scorers_to_dict(payload: ScorersPayload | None, match: dict[str, Any]) -> dict[str, Any] | None:
    if payload is None: return None
    out: dict[str, Any] = {}
    for side in ("home", "away"):
        side_payload = getattr(payload, side)
        # Team assignment is authoritative on the server. A client may display/send
        # a team field for convenience, but it must never be allowed to rewrite stats.
        team = str(match.get(f"{side}_team") or "")
        if side_payload is None:
            out[side] = {"team": team, "items": []}; continue
        out[side] = {"team": team, "items": [{"name": x.name.strip(), "goals": int(x.goals)} for x in side_payload.items if x.name.strip()]}
    return out




@app.post("/api/v1/tournaments/{tournament_id}/matches/{match_no}/result")
def save_match_result(tournament_id: str, match_no: int, payload: ResultPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    tournament=_current_tournament_or_409(tournament_id)
    _require_game_control(tournament_id,authorization)
    match=next((m for m in db.matches(tournament_id) if int(m.get("match_no") or 0)==int(match_no)),None)
    if not match: raise HTTPException(404,"Nie znaleziono meczu.")
    if match.get("home_score") is not None or str(match.get("match_status") or "pending")=="skipped":
        raise HTTPException(409,"Ten mecz został już zapisany na innym urządzeniu. Odświeżono stan FIFA Night.")
    current=(live_payload().get("tournament") or {}).get("current_match")
    if not current or int(current.get("match_no") or 0)!=int(match_no):
        raise HTTPException(409,"Kolejność FIFA Night zmieniła się na innym urządzeniu. Odśwież ekran.")
    scorers=_scorers_to_dict(payload.scorers,match)
    fmt=str(tournament.get("format_key") or "")
    events=payload.events
    if scorers and events is None:
        wb_bonus=fmt.startswith("double") and str(match.get("stage"))=="FINAL"
        expected_home=max(0,int(payload.home_score)-(1 if wb_bonus else 0));expected_away=int(payload.away_score)
        home_sum=sum(int(x["goals"]) for x in scorers.get("home",{}).get("items",[]));away_sum=sum(int(x["goals"]) for x in scorers.get("away",{}).get("items",[]))
        if home_sum>expected_home or away_sum>expected_away: raise HTTPException(422,"Suma wpisanych goli strzelców nie może przekraczać wyniku meczu.")
    if events is not None:
        try:events,_=_normalize_events_for_save(match,fmt,int(payload.home_score),int(payload.away_score),events)
        except ValueError as exc:raise HTTPException(422,str(exc)) from exc
    try:
        db.save_result(tournament_id,int(match_no),int(payload.home_score),int(payload.away_score),payload.home_penalties,payload.away_penalties,scorers,events,summary_preview=payload.summary_preview)
    except MatchAlreadyDecidedError as exc:
        raise HTTPException(409,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    # If the scan returned an ambiguous abbreviation and the user corrected it,
    # remember that choice for this game version + club. This happens only after
    # the result was saved successfully, so cancelled previews never train aliases.
    if payload.events is not None:
        version=normalize_game_version(tournament.get("game_version"))
        for raw in payload.events:
            if not isinstance(raw,dict):continue
            actor_pid=str(raw.get("actor_player_id") or "")
            team=str(match.get("home_team") if actor_pid==str(match.get("home_player_id") or "") else match.get("away_team") if actor_pid==str(match.get("away_player_id") or "") else "")
            if not team:continue
            db.learn_saved_event_names(version,team,raw)
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/matches/{match_no}/forfeit")
def forfeit_match(tournament_id: str, match_no: int, payload: ForfeitPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    current=(live_payload().get("tournament") or {}).get("current_match")
    if not current or int(current.get("match_no") or 0)!=int(match_no):
        raise HTTPException(409,"Kolejność FIFA Night zmieniła się na innym urządzeniu. Odśwież ekran.")
    try: db.forfeit_match(tournament_id,int(match_no),payload.forfeiting_player_id)
    except MatchAlreadyDecidedError as exc: raise HTTPException(409,str(exc)) from exc
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/undo-last")
def undo_last(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    match_no=db.undo_last_result(tournament_id)
    if match_no is None: raise HTTPException(409,"Nie ma wyniku ani pominięcia do cofnięcia.")
    payload=live_payload();payload["undone_match_no"]=int(match_no);return payload


@app.post("/api/v1/tournaments/{tournament_id}/matches/{match_no}/defer")
def defer_match(tournament_id: str, match_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    try: db.defer_match(tournament_id,int(match_no))
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/matches/{match_no}/skip")
def skip_match(tournament_id: str, match_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    try: db.skip_match(tournament_id,int(match_no))
    except MatchAlreadyDecidedError as exc: raise HTTPException(409,str(exc)) from exc
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.post("/api/v1/tournaments/{tournament_id}/abandon")
def abandon_tournament(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    _current_tournament_or_409(tournament_id)
    try: result=db.abandon_tournament(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"result":result,"live":live_payload()}


@app.post("/api/v1/tournaments/{tournament_id}/reset")
def reset_tournament(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_game_control(tournament_id,authorization)
    try: db.reset_current(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return live_payload()


@app.get("/api/v1/history")
def get_history(include_tests: bool = Query(default=False)) -> dict[str, Any]:
    items=[]
    for row in db.completed_tournaments(include_tests=bool(include_tests),limit=500):
        item=dict(row)
        fmt=str(item.get("format_key") or "")
        item["format_label"]="Dwumecz 1 vs 1" if item.get("two_leg") else FORMAT_LABELS.get(fmt,fmt)
        item["unfinished"]=str(item.get("status") or "")=="abandoned"
        item["is_duel"]=fmt=="duel1v1"
        items.append(item)
    return {"items":items}


class HistoricalEventsPayload(BaseModel):
    revision: str = Field(min_length=1, max_length=128)
    events: list[dict[str, Any]] = Field(max_length=250)


@app.get("/api/v1/tournaments/{tournament_id}/matches/{match_no}/events-edit")
def historical_events_read(tournament_id: str, match_no: int, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    try: return db.event_edit_snapshot(tournament_id,match_no)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc


@app.put("/api/v1/tournaments/{tournament_id}/matches/{match_no}/events-edit")
def historical_events_write(tournament_id: str, match_no: int, payload: HistoricalEventsPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    try: return db.edit_completed_events(tournament_id,match_no,payload.revision,payload.events)
    except MatchAlreadyDecidedError as exc: raise HTTPException(409,str(exc)) from exc
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc


@app.get("/api/v1/events-integrity")
def events_integrity(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    return db.events_integrity_report()


@app.get("/api/v1/history/{tournament_id}")
def get_history_detail(tournament_id: str) -> dict[str, Any]:
    row=db.archived_tournament(tournament_id)
    if not row: raise HTTPException(404,"Nie znaleziono pozycji w Historii.")
    b=db.bundle(tournament_id);t=b.get("tournament") or {};fmt=str((b.get("meta") or {}).get("format_key") or row.get("format_key") or "")
    player_names={str(p.get("id") or p.get("player_id") or ""):str(p.get("name") or "") for p in (b.get("players") or [])}
    detailed=[]
    for m in b.get("matches") or []:
        item=clean_match(m)
        try:item["scorers"]=db.match_scorers(tournament_id,int(m.get("match_no") or 0))
        except Exception:item["scorers"]=[]
        try:
            item["events"]=db.match_events(tournament_id,int(m.get("match_no") or 0))
            for event in item["events"]:
                event["actor_player_name"]=player_names.get(str(event.get("actor_player_id") or "")) or event.get("actor_player_name")
                event["credited_player_name"]=player_names.get(str(event.get("credited_player_id") or "")) or event.get("credited_player_name")
        except Exception:item["events"]=[]
        detailed.append(item)
    try: standings=db.standings(tournament_id)
    except Exception: standings={}
    summary=None
    if str(t.get("status") or "")=="completed":
        try: summary=db.tournament_summary(tournament_id)
        except Exception: summary=None
    try:finance=db.finance_event(tournament_id)
    except Exception:finance=None
    try:unlocked=db.achievements_unlocked_in_tournament(tournament_id)
    except Exception:unlocked=[]
    try:milestones=db.milestones_in_tournament(tournament_id)
    except Exception:milestones=[]
    tournament_payload=dict(t)
    tournament_payload["unfinished"]=str(tournament_payload.get("status") or "")=="abandoned"
    tournament_payload["format_label"]="Dwumecz 1 vs 1" if row.get("two_leg") else FORMAT_LABELS.get(fmt,fmt)
    archive_payload=dict(row)
    archive_payload["unfinished"]=str(archive_payload.get("status") or "")=="abandoned"
    archive_payload["format_label"]=tournament_payload["format_label"]
    return {"archive":archive_payload,"tournament":tournament_payload,"meta":b.get("meta") or {},"players":b.get("players") or [],"matches":detailed,"standings":standings,"summary":summary,"finance":finance,"achievements":unlocked,"milestones":milestones,"format_label":tournament_payload["format_label"]}


@app.delete("/api/v1/history/{tournament_id}")
def delete_history_item(tournament_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    try:deleted=db.delete_archived_tournament(tournament_id)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
    return {"deleted":deleted}


@app.post("/api/v1/finance/settlement")
def settlement(payload: SettlementRequest) -> dict[str, Any]:
    return db.settlement_summary(payload.tournament_ids)


@app.post("/api/v1/finance/settled")
def set_settled(payload: SettledPayload, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _require_controller_header(authorization)
    count=db.set_tournaments_settled(payload.tournament_ids,bool(payload.settled))
    return {"updated":count,"finance":get_finance_stats()}


@app.get("/api/v1/exports/tournament/{tournament_id}/summary.png")
def export_tournament_png(tournament_id: str) -> Response:
    rows=db.completed_tournaments(include_tests=True,limit=500)
    row=next((x for x in rows if str(x.get("id"))==str(tournament_id)),None)
    if not row: raise HTTPException(404,"Nie znaleziono turnieju.")
    if str(row.get("status") or "")!="completed": raise HTTPException(422,"Niedokończony turniej nie ma końcowego podsumowania PNG.")
    b=db.bundle(tournament_id);summary=db.tournament_summary(tournament_id)
    png=generate_summary_png(b,summary,FORMAT_LABELS,row.get("official_no"))
    return Response(content=png,media_type="image/png",headers={"Content-Disposition":f'inline; filename="fifa-night-{row.get("official_no") or "test"}.png"'})


@app.get("/api/v1/exports/settlement.png")
def export_settlement_png(ids: str = Query(default="")) -> Response:
    tids=[x.strip() for x in ids.split(",") if x.strip()]
    if not tids: raise HTTPException(422,"Wybierz co najmniej jeden turniej.")
    data=db.settlement_summary(tids)
    labels=[]
    for e in data.get("tournaments") or []:
        labels.append(f"{FORMAT_LABELS.get(str(e.get('format_key') or ''),str(e.get('format_key') or ''))} • {str(e.get('completed_at') or e.get('created_at') or '')[:10]}")
    return Response(content=generate_settlement_png(data,labels),media_type="image/png")


@app.get("/api/v1/exports/season/{season_no}/summary.png")
def export_season_png(season_no: int) -> Response:
    data=_season_payload_or_404(int(season_no)); overview=data.get("overview") or {}; cats=data.get("categories") or []
    highlights=[]
    if overview.get("top_player"):highlights.append({"label":"Lider klasyfikacji Gracza Sezonu","value":overview.get("top_player")})
    if overview.get("top_team"):highlights.append({"label":"Najwyżej sklasyfikowana drużyna","value":overview.get("top_team")})
    match_cat=next((c for c in cats if c.get("key")=="match_year"),None)
    if match_cat and match_cat.get("candidates"):highlights.append({"label":"Mecz Sezonu — lider na teraz","value":match_cat["candidates"][0].get("name")})
    return Response(content=generate_year_summary_png(f"Sezon {int(season_no)}",overview,highlights),media_type="image/png")


@app.get("/api/v1/exports/season/{season_no}/awards.png")
def export_season_awards_png(season_no: int) -> Response:
    data=_season_payload_or_404(int(season_no)); sels=data.get("selections") or {}; rows=[]
    for cat in data.get("categories") or []:
        sel=sels.get(cat.get("key")) or {}
        if sel.get("name"):
            title=str(cat.get("title") or "");title=title.split(" ",1)[1] if " " in title else title
            rows.append({"title":title,"name":sel.get("name")})
    return Response(content=generate_awards_png(f"Sezon {int(season_no)}",rows),media_type="image/png")


@app.get("/api/v1/exports/year/{year}/summary.png")
def export_year_png(year: int) -> Response:
    data=db.annual_awards(year);overview=data.get("overview") or {};cats=data.get("categories") or []
    highlights=[]
    if overview.get("top_player"):highlights.append({"label":"Lider klasyfikacji Gracza Sezonu","value":overview.get("top_player")})
    if overview.get("top_team"):highlights.append({"label":"Najwyżej sklasyfikowana drużyna","value":overview.get("top_team")})
    match_cat=next((c for c in cats if c.get("key")=="match_year"),None)
    if match_cat and match_cat.get("candidates"):highlights.append({"label":"Mecz Sezonu — lider na teraz","value":match_cat["candidates"][0].get("name")})
    return Response(content=generate_year_summary_png(year,overview,highlights),media_type="image/png")


@app.get("/api/v1/exports/year/{year}/awards.png")
def export_awards_png(year: int) -> Response:
    data=db.annual_awards(year);sels=data.get("selections") or {};rows=[]
    for cat in data.get("categories") or []:
        sel=sels.get(cat.get("key")) or {}
        if sel.get("name"):
            title=str(cat.get("title") or "");title=title.split(" ",1)[1] if " " in title else title
            rows.append({"title":title,"name":sel.get("name")})
    return Response(content=generate_awards_png(year,rows),media_type="image/png")
