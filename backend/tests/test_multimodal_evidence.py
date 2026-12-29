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



def test_visual_activity_uses_resolved_ffmpeg_and_detects_frame_change(monkeypatch):
    commands = []
    frame_size = 80 * 45
    raw = bytes([0]) * frame_size + bytes([255]) * frame_size

    def fake_run(command, timeout):
        commands.append(command)
        return raw

    monkeypatch.setattr(multimodal_evidence, "get_ffmpeg_path", lambda: "/bundled/ffmpeg")
    monkeypatch.setattr(multimodal_evidence, "_run", fake_run)

    motion, cuts = multimodal_evidence._visual_activity(
        tmp_path_video(), 0.0, 2.0
    )

    assert commands[0][0] == "/bundled/ffmpeg"
    assert motion > 0
    assert cuts > 0


def test_unreadable_media_degrades_to_semantic_ranking(monkeypatch):
    candidate = SimpleNamespace(id="candidate", start=0.0, end=5.0)

    def unavailable(*_args, **_kwargs):
        raise OSError("ffmpeg unavailable")

    monkeypatch.setattr(multimodal_evidence, "measure_candidate", unavailable)
    events, audit = multimodal_evidence.rank_candidates(
        tmp_path_video(), [candidate], [{"id": "candidate", "watch_score": 80}], "general"
    )

    assert events == [candidate]
    assert audit[0]["local_evidence"] == {"available": False}
    assert audit[0]["multimodal_score"] > 0
