"""Amostra estratificada e CSV de avaliação."""

import csv

import pytest

from src.ai import avaliacao as av


def base():
    linhas = []
    for i in range(300):  # 300 PDL
        linhas.append(
            {
                "id": i,
                "sigla_tipo": "PDL",
                "ementa": f"pdl {i}",
                "tema": "Comunicações",
                "score": 0.6,
                "margem": 0.3,
            }
        )
    for i in range(300, 700):
        tipo = ["PL", "PLP", "MPV", "PEC"][i % 4]
        linhas.append(
            {
                "id": i,
                "sigla_tipo": tipo,
                "ementa": f"{tipo} {i}",
                "tema": "Saúde",
                "score": 0.4,
                "margem": 0.02,
            }
        )
    return linhas


def test_amostra_estratificada_40_mais_10_sem_repeticoes():
    a = av.amostrar(base(), 40, 10, seed=1)
    assert len(a) == 50 and len({x["id"] for x in a}) == 50
    assert sum(x["sigla_tipo"] == "PDL" for x in a) == 10
    assert sum(x["sigla_tipo"] != "PDL" for x in a) == 40


def test_mesma_seed_mesma_amostra_e_independente_da_ordem_de_entrada():
    b = base()
    a1 = [x["id"] for x in av.amostrar(b, 40, 10, seed=42)]
    a2 = [x["id"] for x in av.amostrar(list(reversed(b)), 40, 10, seed=42)]
    a3 = [x["id"] for x in av.amostrar(b, 40, 10, seed=43)]
    assert a1 == a2 and a1 != a3


def test_amostra_impossivel_levanta_erro():
    with pytest.raises(ValueError, match="impossível"):
        av.amostrar(base()[:5], 40, 10)


def test_csv_tem_colunas_ementa_completa_e_tema_correto_vazio(tmp_path):
    longa = 'Altera a Lei, "entre aspas", com vírgulas;\nquebra de linha e ' + "x" * 600
    linhas = [
        {
            "id": 7,
            "sigla_tipo": "PL",
            "ementa": longa,
            "tema": "Saúde",
            "score": 0.41234,
            "margem": 0.0123,
        }
    ]
    destino = av.gravar_csv(tmp_path / "a" / "amostra.csv", linhas)
    with destino.open(encoding="utf-8-sig", newline="") as f:
        lidas = list(csv.DictReader(f))
    assert list(lidas[0]) == [
        "id",
        "sigla_tipo",
        "ementa",
        "tema",
        "score",
        "margem",
        "tema_correto",
    ]
    assert lidas[0]["ementa"] == longa and lidas[0]["tema_correto"] == ""
    assert lidas[0]["score"] == "0.4123" and lidas[0]["margem"] == "0.0123"


def test_csv_existente_nao_e_sobrescrito_sem_pedido_explicito(tmp_path):
    destino = tmp_path / "amostra.csv"
    destino.write_text("já preenchido", encoding="utf-8")
    linhas = [
        {
            "id": 1,
            "sigla_tipo": "PL",
            "ementa": "x",
            "tema": "t",
            "score": 0.1,
            "margem": 0.1,
        }
    ]
    with pytest.raises(FileExistsError, match="--sobrescrever"):
        av.gravar_csv(destino, linhas)
    assert destino.read_text(encoding="utf-8") == "já preenchido"
    av.gravar_csv(destino, linhas, sobrescrever=True)
    assert "sigla_tipo" in destino.read_text(encoding="utf-8-sig")
