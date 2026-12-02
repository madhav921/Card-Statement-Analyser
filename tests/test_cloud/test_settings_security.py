"""Fail-closed configuration and input limits."""

import os

import pytest

from stmtforge.cloud import settings as S


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("STMTFORGE_ENV", "STMTFORGE_DEV_LOGIN", "STMTFORGE_SECRET_KEY", "STMTFORGE_DATA_KEY"):
        monkeypatch.delenv(k, raising=False)
    S.get_settings.cache_clear()
    yield
    S.get_settings.cache_clear()


def test_public_hostname_is_forced_to_prod_and_needs_keys(monkeypatch):
    monkeypatch.setenv("STMTFORGE_BASE_URL", "https://stmtforge.vercel.app")
    with pytest.raises(RuntimeError, match="STMTFORGE_SECRET_KEY"):
        S.get_settings()


def test_dev_login_refused_on_public_hostname(monkeypatch):
    monkeypatch.setenv("STMTFORGE_BASE_URL", "https://stmtforge.vercel.app")
    monkeypatch.setenv("STMTFORGE_DEV_LOGIN", "1")
    with pytest.raises(RuntimeError, match="DEV_LOGIN"):
        S.get_settings()


def test_localhost_allows_dev(monkeypatch):
    monkeypatch.setenv("STMTFORGE_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("STMTFORGE_DEV_LOGIN", "1")
    assert S.get_settings().dev_login is True


def test_pdf_page_limit(tmp_path, monkeypatch):
    import pikepdf
    from stmtforge.mcp import service
    pdf = pikepdf.new()
    for _ in range(service.MAX_PDF_PAGES + 1):
        pdf.add_blank_page()
    path = tmp_path / "big.pdf"
    pdf.save(path)
    with pytest.raises(service.StmtForgeError, match="pages"):
        service.parse_statement_file(path)
