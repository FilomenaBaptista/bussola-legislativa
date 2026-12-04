"""Testes da configuração."""

import pytest

from src import config


@pytest.fixture(autouse=True)
def _sem_dotenv(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)
    for nome in (
        "TIPOS_PROPOSICAO",
        "MESES_DESPESAS",
        "JANELA_DIAS",
        "API_PAUSA_S",
        "CAMARA_API_BASE",
    ):
        monkeypatch.delenv(nome, raising=False)


def test_valores_por_defeito():
    cfg = config.carregar_config()
    assert cfg.tipos_proposicao == ("PL", "PLP", "PEC", "PDL", "MPV")
    assert cfg.meses_despesas == 2
    assert cfg.janela_dias == 7
    assert cfg.api_base.endswith("/api/v2")


def test_le_do_ambiente_e_normaliza(monkeypatch):
    monkeypatch.setenv("TIPOS_PROPOSICAO", " pl , pec ")
    monkeypatch.setenv("MESES_DESPESAS", "1")
    monkeypatch.setenv("CAMARA_API_BASE", "http://x/api/v2/")
    cfg = config.carregar_config()
    assert cfg.tipos_proposicao == ("PL", "PEC")
    assert cfg.meses_despesas == 1
    assert cfg.api_base == "http://x/api/v2"


@pytest.mark.parametrize(
    "nome,valor", [("MESES_DESPESAS", "abc"), ("JANELA_DIAS", "0")]
)
def test_inteiro_invalido(monkeypatch, nome, valor):
    monkeypatch.setenv(nome, valor)
    with pytest.raises(ValueError, match=nome):
        config.carregar_config()
