from types import SimpleNamespace

from backend.services.studio import multimodal_evidence
from backend.services.studio.media_categories import Evidence


def test_category_weights_change_local_candidate_order(monkeypatch, tmp_path):
    candidates = [
        SimpleNamespace(id="semantic", start=0.0, end=8.0),
        SimpleNamespace(id="motion", start=10.0, end=18.0),
    ]

    def measure(_video, start, _end):
        if start == 0.0:
            return Evidence()
        return Evidence(motion=1.0)

    monkeypatch.setattr(multimodal_evidence, "measure_candidate", measure)
    audit = [
        {"id": "semantic", "watch_score": 100},
        {"id": "motion", "watch_score": 50},
    ]
    sports, sports_audit = multimodal_evidence.rank_candidates(
        tmp_path / "unused.mp4", candidates, [dict(row) for row in audit], "sports"
    )
    podcast, _ = multimodal_evidence.rank_candidates(
        tmp_path / "unused.mp4", candidates, [dict(row) for row in audit], "podcast"
    )

    assert [item.id for item in sports] == ["motion", "semantic"]
    assert [item.id for item in podcast] == ["semantic", "motion"]
    assert sports_audit[1]["multimodal_score"] > sports_audit[0]["multimodal_score"]


def test_candidate_media_bounds_are_validated():
    import pytest

    with pytest.raises(ValueError):
        multimodal_evidence.measure_candidate(tmp_path_video(), -1, 2)


def tmp_path_video():
    # Bounds validation happens before FFmpeg is invoked, so this path need not exist.
    from pathlib import Path
    return Path("not-opened.mp4")
