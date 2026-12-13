from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def fixed_cutoff(monkeypatch):
    """The real cut-off rolls with today's date; tests pin it so their sample dates stay inside it."""
    from datetime import date

    from paperscraper import settings

    monkeypatch.setattr(settings, "SINCE", date(2026, 8, 16))
    # Tests always use the shared example themes, never a private config/taxonomy.local.yaml.
    monkeypatch.setattr(settings, "TAXONOMY_YAML", settings.CONFIG_DIR / "taxonomy.yaml")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Point every data path at a temporary folder."""
    from paperscraper import settings

    data = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data)
    monkeypatch.setattr(settings, "CORPUS_DIR", data / "corpus")
    monkeypatch.setattr(settings, "INBOX_DIR", data / "inbox")
    monkeypatch.setattr(settings, "PACKS_DIR", data / "packs")
    monkeypatch.setattr(settings, "EXPORT_DIR", data / "exports")
    monkeypatch.setattr(settings, "LOG_DIR", data / "logs")
    monkeypatch.setattr(settings, "NATIONAL_DIR", data / "national")
    monkeypatch.setattr(settings, "DIGEST_DIR", data / "digests")
    monkeypatch.setattr(settings, "DB_PATH", data / "test.db")
    settings.ensure_dirs()
    return data


@pytest.fixture
def config(tmp_path, monkeypatch):
    """Empty organisation and listing files in a temporary folder, so tests can edit them."""
    from paperscraper import settings

    cfg = tmp_path / "config"
    cfg.mkdir()
    monkeypatch.setattr(settings, "ORGS_CSV", cfg / "organisations.csv")
    monkeypatch.setattr(settings, "SOURCES_YAML", cfg / "sources.yaml")
    (cfg / "organisations.csv").write_text("ods_code,name,org_type,website,icb_name,status,successor_code\n")
    return cfg


def make_pdf(path, pages: list[str], toc: list | None = None):
    import pymupdf

    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 545, 800), text, fontsize=10)
    if toc:
        doc.set_toc(toc)
    doc.save(path)
    doc.close()
    return path
