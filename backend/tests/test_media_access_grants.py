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
