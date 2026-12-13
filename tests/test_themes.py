from __future__ import annotations

import pytest
import yaml

from paperscraper import settings, themes

SAMPLE = """# A comment at the top that must survive.

themes:
  first:
    label: First theme
    weight: 2
    terms:
      - alpha
      - beta   # an inline note

  second:
    label: Second theme
    terms: [gamma]

# A comment that belongs to the signals.
signals:
  named:
    label: Named
    rule: theme
    theme: first
    title: '"{term}" named'
    score: 10

priority:
  window_months: 6
"""


@pytest.fixture
def taxonomy(workspace, tmp_path, monkeypatch):
    path = tmp_path / "taxonomy.yaml"
    path.write_text(SAMPLE)
    monkeypatch.setattr(settings, "TAXONOMY_YAML", path)
    return path


def test_editing_one_theme_leaves_the_rest_of_the_file_alone(taxonomy):
    backup = themes.save_theme("second", {"label": "Second, renamed", "weight": 3.0, "terms": ["gamma", "delta"], "acronyms": ["GD"]})
    text = taxonomy.read_text()
    raw = yaml.safe_load(text)
    assert raw["themes"]["second"] == {"label": "Second, renamed", "weight": 3, "terms": ["gamma", "delta"], "acronyms": ["GD"]}
    assert list(raw["themes"]) == ["first", "second"]
    assert "# A comment at the top that must survive." in text
    assert "# an inline note" in text  # the untouched theme keeps its own notes
    assert "# A comment that belongs to the signals.\nsignals:" in text
    assert raw["signals"]["named"]["theme"] == "first" and raw["priority"] == {"window_months": 6}
    assert backup.read_text() == SAMPLE
    assert themes.pending_marker().exists()


def test_a_new_theme_goes_after_the_last_one(taxonomy):
    key = themes.slug("Peer support & recovery", themes.load_raw()["themes"])
    themes.save_theme(key, {"label": "Peer support & recovery", "terms": ["peer support"], "capture_money": False, "boost": {}})
    raw = themes.load_raw()
    assert key == "peer_support_recovery" and list(raw["themes"]) == ["first", "second", key]
    assert raw["themes"][key] == {"label": "Peer support & recovery", "terms": ["peer support"]}
    assert "# A comment that belongs to the signals.\nsignals:" in taxonomy.read_text()
    assert themes.slug("First", {"first": 1}) == "first_2"


def test_a_theme_used_by_a_signal_cannot_be_removed(taxonomy):
    with pytest.raises(ValueError, match="signal rule 'Named'"):
        themes.remove_theme("first")
    themes.remove_theme("second")
    assert list(themes.load_raw()["themes"]) == ["first"]
    assert "gamma" not in taxonomy.read_text()


def test_a_bad_pattern_is_refused_and_nothing_is_written(taxonomy):
    with pytest.raises(Exception):  # noqa: B017
        themes.save_theme("second", {"label": "Second", "patterns": {"broken": "(unclosed"}})
    assert taxonomy.read_text() == SAMPLE
