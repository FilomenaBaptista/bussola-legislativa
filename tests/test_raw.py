"""Testes do armazém raw."""

import json
from datetime import date

import pytest

from src.extract.raw import ArmazemRaw
from tests.fakes import fixture


def test_caminho_segue_o_spec(tmp_path):
    a = ArmazemRaw(tmp_path)
    c = a.caminho("proposicoes", date(2026, 11, 27), "PL_2026-11-27_2026-12-03", 2)
    assert (
        c
        == tmp_path
        / "proposicoes"
        / "2026-11-27"
        / "proposicoes_PL_2026-11-27_2026-12-03_p2.json"
    )


@pytest.mark.parametrize("janela", ["../x", "a/b", "a b", ""])
def test_rejeita_nomes_inseguros(tmp_path, janela):
    with pytest.raises(ValueError):
        ArmazemRaw(tmp_path).caminho("partidos", date(2026, 1, 1), janela, 1)


def test_grava_com_metadados_e_le_de_volta(tmp_path):
    a = ArmazemRaw(tmp_path)
    c = a.caminho("partidos", date(2026, 12, 3), "snapshot", 1)
    corpo = fixture("paginado_p1.json")
    a.gravar(
        c,
        recurso="partidos",
        url="http://x/p?pagina=1",
        parametros={"pagina": 1},
        pagina=1,
        corpo=corpo,
    )
    doc = json.loads(c.read_text(encoding="utf-8"))
    assert doc["meta"]["url"] == "http://x/p?pagina=1"
    assert doc["meta"]["parametros"] == {"pagina": 1}
    assert doc["meta"]["extraido_em"].endswith("+00:00")
    assert a.ler_corpo(c) == {"dados": corpo["dados"], "links": corpo["links"]}
    assert not list(tmp_path.rglob("*.tmp"))


def test_ficheiro_ausente_ou_corrompido_devolve_none(tmp_path):
    a = ArmazemRaw(tmp_path)
    c = a.caminho("partidos", date(2026, 12, 3), "snapshot", 1)
    assert a.ler_corpo(c) is None
    c.parent.mkdir(parents=True)
    c.write_text("{truncado", encoding="utf-8")
    assert a.ler_corpo(c) is None
