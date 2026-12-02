from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from datetime import timedelta
from difflib import SequenceMatcher

from .models import EventGroup, Quote


DEFAULT_TEAM_ALIASES = {
    "sunderland": "sunderland afc",
    "man city": "manchester city",
    "man utd": "manchester united",
    "man united": "manchester united",
    "spurs": "tottenham hotspur",
    "wolves": "wolverhampton wanderers",
    "leeds": "leeds united",
    "newcastle": "newcastle united",
    "west ham": "west ham united",
    "forest": "nottingham forest",
    "nottm forest": "nottingham forest",
    "sheff utd": "sheffield united",
    "sheff wed": "sheffield wednesday",
    "qpr": "queens park rangers",
    "psg": "paris saint germain",
    "bayern": "bayern munich",
    "barcelone": "barcelona",
    "ipswich": "ipswich town",
    "hertha berlin": "hertha bsc",
    "inter milano": "inter milan",
    "genoa cfc": "genoa",
    "dynamo dresden": "sg dynamo dresden",
    "stuttgart": "vfb stuttgart",
    "tottenham": "tottenham hotspur",
    "hull": "hull city",
}


_OUTCOME_ALIASES = {
    "1": "home",
    "home": "home",
    "home_win": "home",
    "x": "draw",
    "draw": "draw",
    "tie": "draw",
    "2": "away",
    "away": "away",
    "away_win": "away",
    "over": "over",
    "under": "under",
    "yes": "yes",
    "no": "no",
}


def normalize_outcome(value: str) -> str:
    return _OUTCOME_ALIASES.get(value.strip().lower(), value.strip().lower())


def normalize_sport(value: str) -> str:
    value = value.strip().casefold().replace("-", "_")
    if value == "football" or value.startswith("soccer") or value in {"futbol", "futsal", "beach_soccer"}:
        return "soccer"
    if value.startswith("basketball"):
        return "basketball"
    if value.startswith("tennis"):
        return "tennis"
    if value in {"hockey", "icehockey", "ice_hockey"}:
        return "ice_hockey"
    return value


def normalize_team(value: str, aliases: dict[str, str] | None = None) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(character for character in value if not unicodedata.combining(character))
    value = value.casefold().replace("&", " and ")
    # Unicode letters/numbers preserve Armenian, Cyrillic and Latin identities.
    tokens = re.findall(r"[^\W\d_]+|\d+", value, flags=re.UNICODE)
    tokens = [token for token in tokens if token not in {"fc", "cf", "afc"}]
    normalized = " ".join(tokens)
    normalized = DEFAULT_TEAM_ALIASES.get(normalized, normalized)
    if aliases:
        normalized = aliases.get(normalized, normalized)
    return normalized


def similar_participants(left: Quote, right: Quote) -> bool:
    pairs = (
        (normalize_team(left.home_team), normalize_team(right.home_team)),
        (normalize_team(left.away_team), normalize_team(right.away_team)),
    )
    # Exact normalized names are preferred. Conservative fuzzy matching handles
    # small provider typos without swapping home/away or matching another sport.
    for left_name, right_name in pairs:
        if not left_name or not right_name:
            return False
        if left_name == right_name:
            continue
        # Different squad numbers/years must never be merged by fuzzy matching.
        left_numbers = re.findall(r"\d+", left_name)
        right_numbers = re.findall(r"\d+", right_name)
        if left_numbers != right_numbers:
            return False
        if SequenceMatcher(None, left_name, right_name).ratio() < 0.97:
            return False
    return True


def group_events(quotes: list[Quote], start_tolerance_minutes: int = 10) -> list[EventGroup]:
    """Group quotes only when sport, both participants and start time agree."""
    by_sport: dict[str, list[Quote]] = defaultdict(list)
    for quote in quotes:
        by_sport[normalize_sport(quote.sport)].append(quote)

    groups: list[EventGroup] = []
    tolerance = timedelta(minutes=start_tolerance_minutes)
    for sport_quotes in by_sport.values():
        clusters: list[list[Quote]] = []
        for quote in sorted(sport_quotes, key=lambda item: item.starts_at):
            candidates: list[tuple[float, list[Quote]]] = []
            for cluster in clusters:
                reference = cluster[0]
                difference = abs(quote.starts_at - reference.starts_at)
                if difference <= tolerance and similar_participants(reference, quote):
                    candidates.append((difference.total_seconds(), cluster))
            if candidates:
                min(candidates, key=lambda item: item[0])[1].append(quote)
            else:
                clusters.append([quote])

        for cluster in clusters:
            representative = max(cluster, key=lambda item: item.collected_at)
            start = min(item.starts_at for item in cluster)
            identity = "|".join(
                (
                    representative.sport.casefold(),
                    normalize_team(representative.home_team),
                    normalize_team(representative.away_team),
                    start.isoformat(),
                )
            )
            key = hashlib.sha256(identity.encode()).hexdigest()[:20]
            groups.append(
                EventGroup(
                    key=key,
                    sport=representative.sport,
                    league=representative.league,
                    home_team=representative.home_team,
                    away_team=representative.away_team,
                    starts_at=start,
                    quotes=tuple(cluster),
                )
            )
    return groups
