"""The claims linter reads decks too, and a no-break space does not hide a phrase."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _lint():
    spec = importlib.util.spec_from_file_location("lint_claims", ROOT / "scripts" / "lint_claims.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _deck(path: Path, slide: str, notes: str) -> None:
    with zipfile.ZipFile(path, "w") as deck:
        deck.writestr("ppt/slides/slide1.xml", f"<p:sld><p:txBody>{slide}</p:txBody></p:sld>")
        deck.writestr("ppt/notesSlides/notesSlide1.xml", f"<p:notes><p:txBody>{notes}</p:txBody></p:notes>")
        deck.writestr("ppt/slideLayouts/slideLayout1.xml", "<a:p><a:r><a:t>макет</a:t></a:r></a:p>")


def test_a_deck_is_read_from_its_slides_and_notes(tmp_path: Path) -> None:
    deck = tmp_path / "deck.pptx"
    _deck(
        deck,
        "<a:p><a:pPr/><a:r><a:t>Уровень</a:t></a:r><a:r><a:t>\u00a04</a:t></a:r></a:p>",
        '<a:p><a:r><a:t xml:space="preserve">Риск &amp; резерв</a:t></a:r></a:p>',
    )
    text = _lint().text_of(deck)
    assert text.split("\n") == ["Риск & резерв", "Уровень 4"]


def test_a_banned_phrase_split_across_runs_of_a_deck_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lint = _lint()
    (tmp_path / "BANNED_CLAIMS.txt").write_text("# test\nзапретная фраза\n", encoding="utf-8")
    _deck(
        tmp_path / "deck.pptx",
        "<a:p><a:r><a:t>запретная</a:t></a:r><a:r><a:t>\u00a0фраза</a:t></a:r></a:p>",
        "",
    )
    monkeypatch.setattr(lint, "ROOT", tmp_path)
    assert lint.main() == 1


def test_the_repository_has_no_banned_claims() -> None:
    assert _lint().main() == 0


def test_only_the_quoted_card_condition_may_name_trl_6(tmp_path: Path) -> None:
    lint = _lint()
    six = "TRL " + "6"  # built here, so this file does not carry the phrase it tests
    quoted = tmp_path / "quoted.md"
    quoted.write_text(f"Условие карточки — {six.replace(' ', '&nbsp;')}+, наш уровень — 4.", encoding="utf-8")
    claimed = tmp_path / "claimed.md"
    claimed.write_text(f"Условие карточки — {six}+, и мы его выполняем: {six} подтверждён.", encoding="utf-8")
    banned = [line.strip() for line in (ROOT / "BANNED_CLAIMS.txt").read_text(encoding="utf-8").splitlines()]
    assert not [phrase for phrase in banned if phrase and phrase in lint.text_of(quoted)]
    assert six in [phrase for phrase in banned if phrase and phrase in lint.text_of(claimed)]
