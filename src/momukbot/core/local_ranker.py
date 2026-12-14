"""Explainable ranking over explicitly supplied restaurant data."""

from dataclasses import dataclass
from datetime import date
import math


@dataclass(frozen=True)
class Evidence:
    source_id: str
    branch_match: float
    checked_on: date
    reference: str = ""


@dataclass(frozen=True)
class Candidate:
    id: str
    name: str
    latitude: float
    longitude: float
    tags: tuple[str, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    preference: float = 0.5
    recent_exposures: int = 0


def distance_m(lat, lon, candidate_lat, candidate_lon):
    for latitude, longitude in ((lat, lon), (candidate_lat, candidate_lon)):
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError("Invalid coordinates")
    p, q = map(math.radians, (lat, candidate_lat))
    a = math.sin((q - p) / 2)**2 + math.cos(p) * math.cos(q) * math.sin(
        math.radians(candidate_lon - lon) / 2
    )**2
    return 2 * 6_371_000 * math.asin(math.sqrt(min(1.0, a)))


def evidence_quality(items, as_of):
    sources = {}
    for item in items:
        age = (as_of - item.checked_on).days
        if not 0 <= item.branch_match <= 1 or age < 0:
            raise ValueError("Invalid evidence match or checked date")
        if not item.source_id.strip() or item.branch_match < 0.5:
            continue
        value = item.branch_match * 2 ** (-age / 365)
        if item.source_id not in sources or value > sources[item.source_id][0]:
            sources[item.source_id] = value, item.reference
    best = sorted(sources.values(), reverse=True)[:3]
    weights = (0.7, 0.2, 0.1)
    return sum(weight * row[0] for weight, row in zip(weights, best)), [
        reference for _, reference in best if reference
    ]


def rank(candidates, *, latitude, longitude, radius_m, as_of, required_tags=(),
         preferred_tags=(), excluded_tags=(), requested_place_id="", limit=3):
    if not math.isfinite(radius_m) or radius_m <= 0 or limit < 1:
        raise ValueError("Radius and result limit must be positive")
    distance_m(latitude, longitude, latitude, longitude)
    required = _tags(required_tags)
    excluded = _tags(excluded_tags)
    preferred = _tags(preferred_tags)
    ranked = []
    for candidate in candidates:
        tags = _tags(candidate.tags)
        if not required <= tags or excluded & tags:
            continue
        distance = distance_m(latitude, longitude, candidate.latitude, candidate.longitude)
        if distance > radius_m:
            continue
        if not 0 <= candidate.preference <= 1 or candidate.recent_exposures < 0:
            raise ValueError("Invalid preference or exposure count")
        quality, references = evidence_quality(candidate.evidence, as_of)
        parts = {
            "request_fit": 40 * (len(preferred & tags) / len(preferred) if preferred else 0.5),
            "distance_fit": 25 * (1 - distance / radius_m),
            "evidence_quality": 25 * quality,
            "personal_preference": 10 * candidate.preference,
            "repetition_penalty": -10 * (0 if requested_place_id == candidate.id
                                         else min(candidate.recent_exposures / 3, 1)),
        }
        score = min(100, max(0, sum(parts.values())))
        ranked.append({
            "id": candidate.id, "name": candidate.name, "score": round(score, 2),
            "distance_m": round(distance), "score_parts": {key: round(val, 2) for key, val in parts.items()},
            "evidence_status": "linked" if quality else "unverified", "evidence_refs": references,
        })
    return sorted(ranked, key=lambda row: (-row["score"], row["distance_m"], row["id"]))[:limit]


def _tags(values):
    return {value.strip().casefold() for value in values if value.strip()}
