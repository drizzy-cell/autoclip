import pytest

from backend.services.studio.media_categories import (
    CategoryProfile,
    Evidence,
    available_categories,
    resolve_category,
    score_evidence,
)


def test_category_aliases_resolve_to_shared_profiles():
    assert resolve_category("football") == resolve_category("sports")
    assert resolve_category("lecture") == resolve_category("education")
    assert resolve_category("not-a-category").key == "general"


def test_sports_weights_motion_and_audio_more_than_speech():
    evidence = Evidence(speech=1, audio_energy=0, motion=0, scene_change=0, semantic=0)
    speech_score = score_evidence(evidence, "sports")
    evidence = Evidence(speech=0, audio_energy=0, motion=1, scene_change=0, semantic=0)
    motion_score = score_evidence(evidence, "sports")
    assert motion_score > speech_score


def test_podcast_weights_speech_and_semantics_more_than_motion():
    speech = score_evidence(Evidence(speech=1), "podcast")
    motion = score_evidence(Evidence(motion=1), "podcast")
    assert speech > motion


def test_evidence_rejects_non_normalized_or_non_finite_values():
    with pytest.raises(ValueError):
        Evidence(motion=1.01)
    with pytest.raises(ValueError):
        Evidence(audio_energy=float("nan"))
    with pytest.raises(ValueError):
        Evidence(speech=True)


def test_profiles_validate_weights_and_padding():
    with pytest.raises(ValueError):
        CategoryProfile("bad", (1, 1, 1, 1, 1))
    with pytest.raises(ValueError):
        CategoryProfile("bad", (0.2, 0.2, 0.2, 0.2, 0.2), -1, 0)


def test_unknown_evidence_fields_are_rejected():
    with pytest.raises(ValueError):
        score_evidence({"motion": 0.8, "invented_signal": 1}, "general")


def test_category_catalog_is_stable_and_includes_general():
    assert available_categories() == (
        "general", "podcast", "interview", "gaming",
        "sports", "music", "travel", "education",
    )
