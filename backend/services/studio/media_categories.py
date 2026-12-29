"""Category-aware evidence scoring for the modular video highlight pipeline.

This module deliberately contains no media I/O and makes no model/API calls.
Detectors produce normalized evidence (0..1); category profiles decide how
strongly each evidence family contributes to a candidate's priority.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping


_SIGNAL_NAMES = ("speech", "audio_energy", "motion", "scene_change", "semantic")


@dataclass(frozen=True, slots=True)
class CategoryProfile:
    """Weights for normalized, independent evidence families."""

    key: str
    weights: tuple[float, float, float, float, float]
    pre_roll_seconds: float = 8.0
    post_roll_seconds: float = 8.0

    def __post_init__(self) -> None:
        if len(self.weights) != len(_SIGNAL_NAMES):
            raise ValueError("A category profile must define every evidence weight")
        if any(not math.isfinite(weight) or weight < 0 for weight in self.weights):
            raise ValueError("Evidence weights must be finite and non-negative")
        if not math.isclose(sum(self.weights), 1.0, abs_tol=1e-9):
            raise ValueError("Evidence weights must sum to 1")
        if (not math.isfinite(self.pre_roll_seconds) or self.pre_roll_seconds < 0
                or not math.isfinite(self.post_roll_seconds) or self.post_roll_seconds < 0):
            raise ValueError("Clip padding must be finite and non-negative")


# Weights are starting priors, not claims that a signal alone proves a highlight.
# Semantic evidence is intended to represent a later verifier, not raw model confidence.
_PROFILES = {
    "general": CategoryProfile("general", (0.20, 0.15, 0.20, 0.15, 0.30)),
    "podcast": CategoryProfile("podcast", (0.38, 0.08, 0.04, 0.05, 0.45), 5, 7),
    "interview": CategoryProfile("interview", (0.32, 0.08, 0.08, 0.12, 0.40), 6, 8),
    "gaming": CategoryProfile("gaming", (0.18, 0.22, 0.25, 0.15, 0.20), 10, 10),
    "sports": CategoryProfile("sports", (0.08, 0.24, 0.32, 0.16, 0.20), 12, 10),
    "music": CategoryProfile("music", (0.02, 0.38, 0.20, 0.20, 0.20), 5, 8),
    "travel": CategoryProfile("travel", (0.10, 0.12, 0.24, 0.24, 0.30), 7, 8),
    "education": CategoryProfile("education", (0.30, 0.05, 0.08, 0.07, 0.50), 5, 8),
}

_ALIASES = {
    "football": "sports",
    "soccer": "sports",
    "basketball": "sports",
    "match": "sports",
    "stream": "gaming",
    "let's play": "gaming",
    "talk": "podcast",
    "lecture": "education",
    "tutorial": "education",
    "vlog": "travel",
}


@dataclass(frozen=True, slots=True)
class Evidence:
    """Normalized evidence values emitted by independent detector modules."""

    speech: float = 0.0
    audio_energy: float = 0.0
    motion: float = 0.0
    scene_change: float = 0.0
    semantic: float = 0.0

    def __post_init__(self) -> None:
        for name in _SIGNAL_NAMES:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} evidence must be a number between 0 and 1")
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"{name} evidence must be between 0 and 1")


def resolve_category(category: str | None) -> CategoryProfile:
    """Resolve a user-facing category or alias; unknown input safely uses general."""
    key = category.strip().lower().replace("_", " ") if isinstance(category, str) else ""
    key = _ALIASES.get(key, key)
    return _PROFILES.get(key, _PROFILES["general"])


def score_evidence(evidence: Evidence | Mapping[str, float], category: str | CategoryProfile = "general") -> float:
    """Return a deterministic 0..1 weighted score for one time window."""
    profile = category if isinstance(category, CategoryProfile) else resolve_category(category)
    if isinstance(evidence, Mapping):
        unknown = set(evidence) - set(_SIGNAL_NAMES)
        if unknown:
            raise ValueError(f"Unknown evidence fields: {', '.join(sorted(unknown))}")
        values = Evidence(**evidence)
    elif isinstance(evidence, Evidence):
        values = evidence
    else:
        raise TypeError("evidence must be Evidence or a mapping")
    return round(sum(getattr(values, name) * weight
                     for name, weight in zip(_SIGNAL_NAMES, profile.weights)), 6)


def available_categories() -> tuple[str, ...]:
    """Return stable category keys for UI/API discovery."""
    return tuple(_PROFILES)
