from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from flask import current_app, jsonify
from pyvexevents import MatchRound, VexEventsNotFoundError

from . import api_bp
from ._common import get_active_settings, require_token
from .. import db
from ..services.concurrency import run_parallel
from ..services.constants import PROGRAM_TABLE_KEY, team_sort_key
from ..services.errors import MissingTokenError
from ..services.resolve import resolve_team
from ..services.vex_client import client_for


# Elimination rounds, earliest first, with the label shown for a team that
# was knocked out there.
_ELIM_ROUNDS = [
    (MatchRound.ROUND_OF_16, "Round of 16"),
    (MatchRound.QUARTERFINALS, "Quarterfinalist"),
    (MatchRound.SEMIFINALS, "Semifinalist"),
    (MatchRound.FINALS, "Finalist"),
]


def _elimination_result(matches: List[Dict[str, Any]], team_id: int) -> Optional[str]:
    """How far a team got in an event's elimination bracket (V5RC has no
    finals ranking), or None if it played no elimination matches."""
    for round_id, label in reversed(_ELIM_ROUNDS):
        played = [m for m in matches if m.get("round") == round_id]
        if not played:
            continue
        if round_id != MatchRound.FINALS:
            return label
        wins = losses = 0
        for match in played:
            ours = theirs = 0
            for alliance in match.get("alliances") or []:
                score = alliance.get("score") or 0
                if any((t.get("team") or {}).get("id") == team_id for t in alliance.get("teams") or []):
                    ours = score
                else:
                    theirs = score
            wins += ours > theirs
            losses += theirs > ours
        return "Champion" if wins > losses else label
    return None


def fetch_elimination_result(client, team_id: int, event_id: int) -> Optional[str]:
    """One team's elimination result at one event, fetched from VEX."""
    try:
        matches = list(
            client.iter_team_matches(
                team_id,
                events=[event_id],
                rounds=[round_id.value for round_id, _ in _ELIM_ROUNDS],
                per_page=250,
            )
        )
    except VexEventsNotFoundError:
        return None
    return _elimination_result(matches, team_id)


def _by_event(items) -> Dict[int, List[Dict[str, Any]]]:
    grouped: Dict[int, List[Dict[str, Any]]] = {}
    for item in items:
        event_id = (item.get("event") or {}).get("id")
        if event_id is not None:
            grouped.setdefault(event_id, []).append(item)
    return grouped


def _season_results(client, program: str, team_id: int, season_id: int) -> Dict[int, Dict[str, Any]]:
    """Per-event results for one team across a season, keyed by event id."""

    def _fetch(method) -> Dict[int, List[Dict[str, Any]]]:
        try:
            return _by_event(method(team_id, seasons=[season_id], per_page=250))
        except VexEventsNotFoundError:
            return {}

    rankings = _fetch(client.iter_team_rankings)
    skills = _fetch(client.iter_team_skills)
    awards = _fetch(client.iter_team_awards)
    matches = _fetch(client.iter_team_matches) if program == "V5RC" else {}

    results: Dict[int, Dict[str, Any]] = {}
    for event_id in set(rankings) | set(skills) | set(awards) | set(matches):
        ranking = (rankings.get(event_id) or [{}])[0]
        results[event_id] = {
            "qualRank": ranking.get("rank"),
            "divisionId": (ranking.get("division") or {}).get("id"),
            "finals": _elimination_result(matches.get(event_id, []), team_id),
            "skillsRank": next(
                (s["rank"] for s in skills.get(event_id, []) if s.get("rank") is not None), None
            ),
            "awards": [
                a.get("title")
                for a in sorted(awards.get(event_id, []), key=lambda a: a.get("order") or 0)
            ],
        }
    return results


def fetch_finalist_ranks(client, division: Tuple[int, int]) -> Dict[int, int]:
    """{team id: finals rank} for one (event id, division id). Only VIQRC
    publishes these."""
    try:
        rows = list(client.iter_event_division_finalist_rankings(*division, per_page=250))
    except VexEventsNotFoundError:
        return {}
    return {(r.get("team") or {}).get("id"): r.get("rank") for r in rows}


# Held while writing the schedule cache: the schedule and active-teams
# refreshes run on separate scheduler threads and both update it.
cache_lock = threading.Lock()


def _merge_active(payload: Dict[str, Any], active: Dict[str, Any]) -> bool:
    """Copy the ranks and finals results in an Active Teams payload onto the matching schedule
    rows. A missing rank never erases a known one. True if anything changed."""
    changed = False
    for table_key in PROGRAM_TABLE_KEY.values():
        latest = {
            (group["eventId"], team["number"]): team
            for group in active.get(table_key) or []
            for team in group["teams"]
        }
        for group in payload.get(table_key) or []:
            for row in group["teams"]:
                team = latest.get((group["eventId"], row["number"]))
                if team is None:
                    continue
                for source, target in (
                    ("eventRank", "qualRank"),
                    ("finals", "finals"),
                    ("skillsRank", "skillsRank"),
                ):
                    value = team.get(source)
                    if value is not None and row.get(target) != value:
                        row[target] = value
                        changed = True
    return changed


def apply_active_results(active: Dict[str, Any]) -> None:
    """Update the cached schedule from freshly fetched Active Teams data,
    without any further VEX calls. The caller must hold ``cache_lock``."""
    cached = db.get_cache("schedule")
    if cached is not None and _merge_active(cached["payload"], active):
        db.save_cache("schedule", cached["payload"])


def refresh() -> Optional[Dict[str, Any]]:
    """Fetch fresh full-season Schedule data from VEX and cache it. Returns
    the payload on success, or ``None`` (after logging) if teams/token
    aren't configured yet -- callers treat that as a no-op skip, not an
    error."""
    settings = get_active_settings()
    teams_cfg: List[Dict[str, str]] = settings.get("teams") or []
    if not teams_cfg:
        current_app.logger.info("schedule refresh skipped: no teams configured")
        return None

    try:
        token = require_token(settings)
    except MissingTokenError as exc:
        current_app.logger.info("schedule refresh skipped: %s", exc)
        return None

    started = datetime.now(timezone.utc)
    client = client_for(token)
    season_ids = {"VIQRC": settings.get("viqrcSeason"), "V5RC": settings.get("v5rcSeason")}

    def _resolve(team_cfg: Dict[str, str]) -> Tuple[Dict[str, str], Optional[dict]]:
        team = resolve_team(client, token, team_cfg["number"], team_cfg["program"])
        return team_cfg, team

    resolved = run_parallel(teams_cfg, _resolve)

    warnings: List[str] = []

    def _season_for(
        entry: Tuple[Dict[str, str], Optional[dict]]
    ) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]]]:
        team_cfg, team = entry
        season_id = season_ids.get(team_cfg["program"])
        if team is None or season_id is None:
            return [], {}
        events = list(client.iter_team_events(team["id"], seasons=[season_id], per_page=250))
        return events, _season_results(client, team_cfg["program"], team["id"], season_id)

    seasons = run_parallel(resolved, _season_for)

    divisions = {
        (event_id, result["divisionId"])
        for (team_cfg, _), (_, results) in zip(resolved, seasons)
        if team_cfg["program"] == "VIQRC"
        for event_id, result in results.items()
        if result["divisionId"] is not None
    }
    finalist_ranks = dict(
        zip(divisions, run_parallel(divisions, lambda d: fetch_finalist_ranks(client, d)))
    )

    groups: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for (team_cfg, team), (events, results) in zip(resolved, seasons):
        if team is None:
            warnings.append(f"Team {team_cfg['number']} ({team_cfg['program']}): number not found")
            continue
        if season_ids.get(team_cfg["program"]) is None:
            continue
        for event in events:
            event_id = event["id"]
            bucket = groups.setdefault(
                (team_cfg["program"], event_id),
                {
                    "eventId": event_id,
                    "eventName": event.get("name"),
                    "sku": event.get("sku"),
                    "start": event.get("start"),
                    "end": event.get("end"),
                    "program": team_cfg["program"],
                    "teams": [],
                },
            )
            result = results.get(event_id, {})
            finals = result.get("finals")
            if team_cfg["program"] == "VIQRC":
                finals = finalist_ranks.get((event_id, result.get("divisionId")), {}).get(team["id"])
            bucket["teams"].append(
                {
                    "number": team_cfg["number"],
                    "name": team.get("name"),
                    "program": team_cfg["program"],
                    "qualRank": result.get("qualRank"),
                    "finals": finals,
                    "skillsRank": result.get("skillsRank"),
                    "awards": result.get("awards", []),
                }
            )

    event_groups = list(groups.values())
    event_groups.sort(key=lambda g: g["start"] or "")
    for g in event_groups:
        g["teams"].sort(key=lambda t: team_sort_key(t["number"]))

    payload: Dict[str, Any] = {key: [] for key in PROGRAM_TABLE_KEY.values()}
    for g in event_groups:
        table_key = PROGRAM_TABLE_KEY.get(g["program"])
        if table_key is not None:
            payload[table_key].append(g)
    payload.update({"warnings": warnings, "teamsConfigured": True})
    with cache_lock:
        # This refresh can take a long time (rate limiting), so don't
        # overwrite newer Active Teams results with what it fetched earlier.
        active = db.get_cache("active_teams")
        if active is not None and datetime.fromisoformat(active["updatedAt"]) >= started:
            _merge_active(payload, active["payload"])
        db.save_cache("schedule", payload)
    return payload


@api_bp.route("/schedule", methods=["GET"])
def schedule():
    cached = db.get_cache("schedule")
    if cached is None:
        return jsonify({"IQ": [], "V5": [], "warnings": [], "teamsConfigured": False})
    return jsonify(cached["payload"])
