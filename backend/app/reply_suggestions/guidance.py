import re
from pathlib import Path
from stat import S_ISREG

from app.core.config import ENV_FILE, ReplyGuidanceSettings

MAX_GUIDANCE_BYTES = 16 * 1024
MAX_SOURCE_BYTES = 24 * 1024
DEFAULT_GUIDANCE_DIR = ENV_FILE.parent.parent / "docs" / "ai"

# Fixed excerpts for every request; neither customer text nor evaluation fixtures
# select the guidance. Keep the same sales situations in both scripts.
STYLE_SECTIONS = ("1.", "2.", "6.", "A1.", "A2.", "A6.")


class GuidanceUnavailable(Exception):
    """A configured guidance file could not be used safely."""


def load_guidance(settings: ReplyGuidanceSettings) -> dict[str, str]:
    guidance: dict[str, str] = {}
    for key, path, filename, excerpt in (
        ("sales_playbook", settings.sales_playbook_path, "sales-playbook.md", _playbook_excerpt),
        (
            "darija_examples",
            settings.darija_examples_path,
            "conversation-examples.md",
            _examples_excerpt,
        ),
    ):
        if path is not None:
            content = _load_file(ENV_FILE.parent / path, MAX_GUIDANCE_BYTES)
        else:
            source = _load_file(DEFAULT_GUIDANCE_DIR / filename, MAX_SOURCE_BYTES)
            content = excerpt(source) if source else None
        if content:
            guidance[key] = content
    return guidance


def _playbook_excerpt(source: str) -> str:
    # Skip the historical introduction and evaluation instructions.
    sections = re.split(r"(?m)(?=^## )", source)
    return "\n".join(
        section.strip()
        for section in sections
        if section.startswith(("## 2.", "## 3.", "## 4.", "## 5.", "## 6."))
    )


def _examples_excerpt(source: str) -> str:
    examples = []
    for section in re.split(r"(?m)(?=^#{2,3} )", source):
        heading, _, body = section.partition("\n")
        if not heading.lstrip("# ").startswith(STYLE_SECTIONS):
            continue
        rows = [line for line in body.splitlines() if line.startswith("|")]
        # Keep each table's first dialogue pair for tone, without its commercial narrative.
        if len(rows) >= 3:
            examples.append(rows[2])
    return "\n".join(examples)


def _load_file(path: Path, max_bytes: int) -> str | None:
    try:
        if not S_ISREG(path.stat().st_mode):
            raise GuidanceUnavailable("Reply guidance must be a regular file.")
        with path.open("rb") as file:
            data = file.read(max_bytes + 1)
        if len(data) > max_bytes or b"\0" in data:
            raise GuidanceUnavailable("Invalid or oversized reply guidance.")
        return data.decode("utf-8-sig").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise GuidanceUnavailable("Reply guidance unavailable.") from None
