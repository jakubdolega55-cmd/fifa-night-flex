"""Shared canonical event validation for live and historical matches."""
import re
from typing import Any

def _resolution_requires_manual_review(event: dict[str, Any]) -> bool:
    """Block only unresolved/ambiguous readings not explicitly corrected or confirmed.

    R45's observed status means a plausible name absent from a partial local squad,
    not a validation error. Low-confidence and opposing-roster matches still need review.
    """
    resolution=event.get("footballer_resolution") if isinstance(event.get("footballer_resolution"),dict) else {}
    status=str(resolution.get("status") or "")
    if status not in {"ambiguous","unresolved"}:
        return False
    raw=str(resolution.get("raw") or "").strip()
    current=str(event.get("footballer_name") or "").strip()
    if not raw or " ".join(raw.casefold().split())!=" ".join(current.casefold().split()):
        return False
    return not bool(event.get("footballer_confirmed"))


def _normalize_events_for_save(match: dict[str, Any], fmt: str, hs: int, ass: int, events: list[dict[str, Any]], *, allow_incomplete: bool=False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Canonicalize user-corrected scan events and prove that all match goals are accounted for.

    The client may edit event type, footballer and FIFA Night side after scan-preview.
    Never trust credited_player_id/synthetic_de from the client: derive both again here.
    """
    allowed={"normal_goal","penalty_goal","own_goal","penalty_miss","yellow_card","red_card","injury","substitution"}
    home_pid=str(match.get("home_player_id") or "")
    away_pid=str(match.get("away_player_id") or "")
    participant_ids={home_pid,away_pid}
    participant_ids.discard("")
    if len(participant_ids)!=2:
        raise ValueError("Ten mecz nie ma dwóch ustalonych graczy.")
    info={
        home_pid:{"name":match.get("home_name"),"team":str(match.get("home_team") or "")},
        away_pid:{"name":match.get("away_name"),"team":str(match.get("away_team") or "")},
    }
    normalized=[]
    for original_order,raw in enumerate(events,1):
        if not isinstance(raw,dict):
            continue
        typ=str(raw.get("event_type") or "unknown").strip()
        if typ not in allowed:
            # Same behaviour as the Streamlit editor: unknown/unsupported rows are ignored.
            continue
        actor_pid=str(raw.get("actor_player_id") or "").strip()
        if actor_pid not in participant_ids:
            raise ValueError(f"Wydarzenie {original_order}: wybierz gracza FIFA Night, którego dotyczy zdarzenie.")
        credited_pid=None
        if typ in {"normal_goal","penalty_goal"}:
            credited_pid=actor_pid
        elif typ=="own_goal":
            credited_pid=away_pid if actor_pid==home_pid else home_pid
        footballer=" ".join(str(raw.get("footballer_name") or "").strip().split())
        related=" ".join(str(raw.get("related_footballer_name") or "").strip().split())
        if typ in {"normal_goal","penalty_goal"} and _resolution_requires_manual_review({**raw,"footballer_name":footballer}):
            resolution=raw.get("footballer_resolution") if isinstance(raw.get("footballer_resolution"),dict) else {}
            raw_name=str(resolution.get("raw") or footballer or "?")
            status=str(resolution.get("status") or "unresolved")
            if status=="ambiguous":
                raise ValueError(f"Wydarzenie {original_order}: strzelec „{raw_name}” jest niejednoznaczny dla tej drużyny — wybierz właściwego piłkarza.")
            raise ValueError(f"Wydarzenie {original_order}: strzelec „{raw_name}” nie został potwierdzony w składzie tej drużyny — popraw nazwisko albo potwierdź je ręcznie.")
        minute=raw.get("minute");stoppage=raw.get("stoppage")
        try:minute=int(minute) if minute is not None and str(minute)!="" else None
        except Exception:minute=None
        try:stoppage=int(stoppage) if stoppage is not None and str(stoppage)!="" else None
        except Exception:stoppage=None
        # User corrections may arrive as a display label such as 90+2. Store a
        # punctuation-free canonical label; the UI adds the minute mark exactly once.
        raw_minute_label=str(raw.get("minute_label") or "").strip().replace("’","").replace("′","").replace("'","")
        label_match=re.fullmatch(r"(\d{1,3})(?:\s*\+\s*(\d{1,2}))?",raw_minute_label) if raw_minute_label else None
        if label_match:
            minute=int(label_match.group(1))
            stoppage=int(label_match.group(2)) if label_match.group(2) else None
        minute_label=(f"{minute}+{stoppage}" if minute is not None and stoppage is not None else str(minute) if minute is not None else "")
        actor=info[actor_pid];credited=info.get(str(credited_pid or ""))
        normalized.append({
            "_original_order":original_order,"event_type":typ,"minute":minute,"stoppage":stoppage,
            "minute_label":minute_label,
            "footballer_name":footballer,"related_footballer_name":related,
            "actor_player_id":actor_pid,"actor_player_name":actor.get("name"),"actor_team_name":actor.get("team"),
            "credited_player_id":credited_pid,"credited_player_name":credited.get("name") if credited else None,
            "credited_team_name":credited.get("team") if credited else None,
            "synthetic_de":False,"confidence":raw.get("confidence") or "manual",
            "source_images":list(raw.get("source_images") or []),
        })
    normalized.sort(key=lambda e:(999 if e.get("minute") is None else int(e["minute"]),-1 if e.get("stoppage") is None else int(e["stoppage"]),int(e.get("_original_order") or 9999)))
    for idx,e in enumerate(normalized,1):
        e["event_order"]=idx
        e.pop("_original_order",None)
    # The Winners Bracket bonus is implemented as the first visible own goal credited to HOME.
    if fmt.startswith("double") and str(match.get("stage") or "")=="FINAL":
        for e in normalized:
            if e.get("event_type")=="own_goal" and str(e.get("credited_player_id") or "")==home_pid:
                e["synthetic_de"]=True
                break
    goal_types={"normal_goal","penalty_goal","own_goal"}
    hg=sum(1 for e in normalized if e.get("event_type") in goal_types and str(e.get("credited_player_id") or "")==home_pid)
    ag=sum(1 for e in normalized if e.get("event_type") in goal_types and str(e.get("credited_player_id") or "")==away_pid)
    missing_names=sum(1 for e in normalized if e.get("event_type") in {"normal_goal","penalty_goal"} and not str(e.get("footballer_name") or "").strip())
    validation={
        "home_goals":hg,"away_goals":ag,"missing_home":max(int(hs)-hg,0),"missing_away":max(int(ass)-ag,0),
        "over":hg>int(hs) or ag>int(ass),"missing_goal_names":missing_names,
        "complete":hg==int(hs) and ag==int(ass) and missing_names==0,
    }
    if validation["over"] or missing_names or (not allow_incomplete and not validation["complete"]):
        details=[]
        if validation["missing_home"]:details.append(f"HOME: brakuje {validation['missing_home']} gola/goli")
        if validation["missing_away"]:details.append(f"AWAY: brakuje {validation['missing_away']} gola/goli")
        if validation["over"]:details.append(f"wydarzenia dają {hg}:{ag}, a wynik to {int(hs)}:{int(ass)}")
        if missing_names:details.append("gol lub gol z karnego nie ma wpisanego piłkarza")
        raise ValueError("Odczyt wydarzeń wymaga korekty: "+("; ".join(details) or "sprawdź gole i ich przypisanie."))
    return normalized,validation

