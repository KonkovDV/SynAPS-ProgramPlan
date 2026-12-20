from __future__ import annotations

from pathlib import Path

import pytest
from scripts import check_links


def test_a_heading_gets_the_anchor_github_gives_it() -> None:
    assert check_links.github_slug("Python на Astra Linux и РЕД ОС") == "python-на-astra-linux-и-ред-ос"
    assert check_links.github_slug("2. Офлайн-установка") == "2-офлайн-установка"
    assert check_links.github_slug("Вердикт плана (`outcome.claim`)") == "вердикт-плана-outcomeclaim"
    assert check_links.github_slug("[Пилот](pilot.md) и **сроки**") == "пилот-и-сроки"


def test_a_repeated_heading_and_an_explicit_id_are_anchors(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text('# Итог\n\n## Итог\n\n## <a id="setup"></a>Установка\n\n```\n# не заголовок\n```\n')
    assert check_links.anchors(page) == {"итог", "итог-1", "setup", "установка"}


def test_a_missing_file_and_a_missing_anchor_are_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_links, "ROOT", tmp_path)
    (tmp_path / "guide.md").write_text("# Python на Astra Linux и РЕД ОС\n", encoding="utf-8")
    page = tmp_path / "README.md"
    page.write_text(
        "[верно](guide.md#python-на-astra-linux-и-ред-ос) [нет файла](missing.md) "
        "[нет якоря](guide.md#python-на-astra) [внешняя](https://example.org/x.md) "
        "`[в коде](nowhere.md)`\n\n```\n[в блоке](nowhere.md)\n```\n",
        encoding="utf-8",
    )
    errors = check_links.check(page)
    assert errors == [
        "README.md:1: missing.md -> no such file",
        "README.md:1: guide.md#python-на-astra -> no anchor #python-на-astra in guide.md",
    ]


def test_every_relative_link_in_the_repository_leads_somewhere() -> None:
    errors = [error for path in check_links.markdown_files() for error in check_links.check(path)]
    assert errors == []
