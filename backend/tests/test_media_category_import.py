"""Import contract tests for category-aware video analysis."""
import pytest

from backend.services.studio.models import ImportOptions
from backend.services.studio.media_categories import resolve_category


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        ("general", "general"),
        ("sports", "sports"),
        ("podcast", "podcast"),
        ("interview", "interview"),
        ("gaming", "gaming"),
        ("music", "music"),
        ("travel", "travel"),
        ("education", "education"),
    ],
)
def test_import_options_preserve_media_category(category, expected):
    options = ImportOptions(media_category=category)
    assert options.media_category == expected
    assert resolve_category(options.media_category).key == expected


def test_import_options_default_to_general_category():
    assert ImportOptions().media_category == "general"


def test_import_options_reject_unknown_media_category():
    with pytest.raises(ValueError):
        ImportOptions(media_category="unlisted")
