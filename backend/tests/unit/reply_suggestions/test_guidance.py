import pytest

from app.core.config import ReplyGuidanceSettings
from app.reply_suggestions import guidance
from app.reply_suggestions.guidance import MAX_GUIDANCE_BYTES, GuidanceUnavailable, load_guidance


def test_loads_only_provided_guidance_without_replacements(tmp_path):
    playbook = tmp_path / "playbook.md"
    examples = tmp_path / "examples.txt"
    playbook.write_text("Approved playbook fixture", encoding="utf-8")
    settings = ReplyGuidanceSettings(
        _env_file=None, sales_playbook_path=playbook, darija_examples_path=examples
    )
    assert load_guidance(settings) == {"sales_playbook": "Approved playbook fixture"}
    examples.write_text("مرحبا", encoding="utf-8")
    assert load_guidance(settings) == {
        "sales_playbook": "Approved playbook fixture",
        "darija_examples": "مرحبا",
    }
    assert load_guidance(
        ReplyGuidanceSettings(
            _env_file=None, sales_playbook_path=tmp_path / "missing", darija_examples_path=examples
        )
    ) == {"darija_examples": "مرحبا"}


def test_bundled_guidance_uses_behavior_and_both_scripts_without_evaluation_data(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(guidance, "DEFAULT_GUIDANCE_DIR", tmp_path)
    (tmp_path / "sales-playbook.md").write_text(
        "# Playbook\n## 1. Introduction\nSkip me.\n## 2. How to speak\nBe concise.\n"
        "## 8. Evaluation\nDo not put this in a prompt.",
        encoding="utf-8",
    )
    (tmp_path / "conversation-examples.md").write_text(
        "## 1. Individual\n| Customer | Seller |\n|---|---|\n| Salam | Marhba |\n"
        "| Extra example | Not selected |\n### A1. Individual\n| Customer | Seller |\n"
        "|---|---|\n| سلام | مرحبا |\n",
        encoding="utf-8",
    )
    (tmp_path / "reply-evaluation.json").write_text('{"expected":"private rubric"}')

    assert load_guidance(ReplyGuidanceSettings(_env_file=None)) == {
        "sales_playbook": "## 2. How to speak\nBe concise.",
        "darija_examples": "| Salam | Marhba |\n| سلام | مرحبا |",
    }


@pytest.mark.parametrize("data", [b"x" * (MAX_GUIDANCE_BYTES + 1), b"\xff", b"\0"])
def test_invalid_guidance_fails_without_truncating_or_inventing_content(tmp_path, data):
    path = tmp_path / "playbook.md"
    path.write_bytes(data)
    with pytest.raises(GuidanceUnavailable):
        load_guidance(ReplyGuidanceSettings(_env_file=None, sales_playbook_path=path))
