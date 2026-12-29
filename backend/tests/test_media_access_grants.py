"""Security tests for short-lived native-browser media grants."""

from urllib.parse import urlencode

from backend.core import api_auth


def _scope(path: str, token: str, method: str = "GET"):
    return {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": urlencode({"media_grant": token}).encode("ascii"),
    }


def test_media_grant_is_valid_only_for_its_exact_path():
    secret = "test-secret-with-enough-entropy"
    path = "/api/v1/studio/12345678-1234-1234-1234-123456789abc/source"
    grant = api_auth.create_media_grant(path, secret, ttl_seconds=60)

    assert api_auth._valid_media_grant(_scope(path, grant), path, secret)
    assert not api_auth._valid_media_grant(
        _scope(path + "-other", grant), path + "-other", secret
    )


def test_media_grant_is_read_only():
    secret = "test-secret-with-enough-entropy"
    path = "/api/v1/studio/12345678-1234-1234-1234-123456789abc/source"
    grant = api_auth.create_media_grant(path, secret, ttl_seconds=60)

    assert not api_auth._valid_media_grant(_scope(path, grant, method="POST"), path, secret)


def test_media_grant_rejects_tampering_and_wrong_secret():
    secret = "test-secret-with-enough-entropy"
    path = "/api/v1/studio/12345678-1234-1234-1234-123456789abc/source"
    grant = api_auth.create_media_grant(path, secret, ttl_seconds=60)
    encoded, signature = grant.split(".", 1)
    tampered = encoded + "." + ("A" if signature[0] != "A" else "B") + signature[1:]

    assert not api_auth._valid_media_grant(_scope(path, tampered), path, secret)
    assert not api_auth._valid_media_grant(_scope(path, grant), path, "different-secret")


def test_media_grant_rejects_expired_grant(monkeypatch):
    secret = "test-secret-with-enough-entropy"
    path = "/api/v1/studio/12345678-1234-1234-1234-123456789abc/source"
    now = 1_900_000_000
    monkeypatch.setattr(api_auth.time, "time", lambda: now)
    grant = api_auth.create_media_grant(path, secret, ttl_seconds=10)
    monkeypatch.setattr(api_auth.time, "time", lambda: now + 11)

    assert not api_auth._valid_media_grant(_scope(path, grant), path, secret)


def test_media_grant_lifetime_and_path_are_bounded():
    secret = "test-secret-with-enough-entropy"
    path = "/api/v1/studio/12345678-1234-1234-1234-123456789abc/source"

    import pytest

    with pytest.raises(ValueError):
        api_auth.create_media_grant(path, secret, ttl_seconds=301)
    with pytest.raises(ValueError):
        api_auth.create_media_grant("https://example.com/video.mp4", secret)



def test_subtitle_download_route_is_allowlisted(monkeypatch):
    from backend.api.v1.studio_routes.workspace import (
        MediaAccessGrantRequest,
        create_media_access_grant,
    )

    monkeypatch.setenv("AUTOCLIP_API_TOKEN", "test-secret-with-enough-entropy")
    path = (
        "/api/v1/studio/12345678-1234-1234-1234-123456789abc/"
        "drafts/draft_123/subtitles.srt"
    )
    response = create_media_access_grant(
        MediaAccessGrantRequest(path=path, ttl_seconds=60)
    )

    assert response["expires_in"] == 60
    assert response["url"].startswith(path + "?media_grant=")



def test_local_preview_export_video_route_is_allowlisted(monkeypatch):
    from backend.api.v1.studio_routes.workspace import (
        MediaAccessGrantRequest,
        create_media_access_grant,
    )

    monkeypatch.setenv("AUTOCLIP_API_TOKEN", "test-secret-with-enough-entropy")
    path = "/api/v1/studio/preview-c498bf1d54/exports/preview-job-001/video"
    response = create_media_access_grant(
        MediaAccessGrantRequest(path=path, ttl_seconds=60)
    )

    assert response["expires_in"] == 60
    assert response["url"].startswith(path + "?media_grant=")


def test_local_preview_media_grant_rejects_malformed_project_id(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from backend.api.v1.studio_routes.workspace import (
        MediaAccessGrantRequest,
        create_media_access_grant,
    )

    monkeypatch.setenv("AUTOCLIP_API_TOKEN", "test-secret-with-enough-entropy")
    with pytest.raises(HTTPException) as exc:
        create_media_access_grant(
            MediaAccessGrantRequest(
                path="/api/v1/studio/preview-nothex123/exports/job-1/video"
            )
        )
    assert exc.value.status_code == 422


def test_media_grant_route_rejects_unlisted_resource(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from backend.api.v1.studio_routes.workspace import (
        MediaAccessGrantRequest,
        create_media_access_grant,
    )

    monkeypatch.setenv("AUTOCLIP_API_TOKEN", "test-secret-with-enough-entropy")
    with pytest.raises(HTTPException) as exc:
        create_media_access_grant(
            MediaAccessGrantRequest(
                path="/api/v1/studio/12345678-1234-1234-1234-123456789abc/admin"
            )
        )
    assert exc.value.status_code == 422


def test_media_grant_rejects_non_canonical_base64_and_extra_segments():
    secret = "test-secret-with-enough-entropy"
    path = "/api/v1/studio/12345678-1234-1234-1234-123456789abc/source"
    grant = api_auth.create_media_grant(path, secret, ttl_seconds=60)
    encoded, signature = grant.split(".", 1)

    assert not api_auth._valid_media_grant(
        _scope(path, encoded + "." + signature + "!"), path, secret
    )
    assert not api_auth._valid_media_grant(
        _scope(path, grant + ".extra"), path, secret
    )
