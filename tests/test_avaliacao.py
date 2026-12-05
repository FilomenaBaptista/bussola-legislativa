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


# ------------------------------------------------------------ avaliação v1 vs v2


def _rot(i, tipo, correto):
    return {"id": i, "sigla_tipo": tipo, "ementa": f"e{i}", "correto": correto}


def _p(tema, margem, score=0.5):
    return {"tema": tema, "score": score, "margem": margem}


def test_comparar_acuracia_por_tipo_faixa_e_itens_que_mudaram():
    rot = [
        _rot(1, "PDL", "Com"),
        _rot(2, "PL", "Saúde"),
        _rot(3, "PL", "Saúde"),
        _rot(4, "PL", "Edu"),
    ]
    v1 = {
        1: _p("Com", 0.30),
        2: _p("Saúde", 0.01),
        3: _p("Edu", 0.03),
        4: _p("Saúde", 0.10),
    }
    v2 = {
        1: _p("Com", 0.30),
        2: _p("Saúde", 0.06),
        3: _p("Saúde", 0.04),
        4: _p("Saúde", 0.01),
    }
    r = av.comparar(rot, v1, v2)
    assert r["tabela"]["global"] == {"v1": (2, 4), "v2": (3, 4)}
    assert r["tabela"]["PDL"] == {"v1": (1, 1), "v2": (1, 1)}
    assert r["tabela"]["não-PDL"] == {"v1": (1, 3), "v2": (2, 3)}
    por = {ln["faixa"]: ln for ln in r["faixas"]["não-PDL"]}
    assert por[(0.0, 0.02)]["v1"] == (1, 1)  # item 2 na v1 (margem 0.01, certo)
    assert por[(0.0, 0.02)]["v2"] == (0, 1)  # item 4 na v2 (margem 0.01, errado)
    assert por[(0.05, float("inf"))]["v1"] == (0, 1) and por[(0.05, float("inf"))][
        "v2"
    ] == (1, 1)
    assert [x["id"] for x in r["mudaram"]] == [3]  # só o 3 trocou de tema
    assert r["confusoes"] == {("Edu", "Saúde"): 1}


def test_ler_rotulada_recusa_rotulo_vazio_ou_invalido(tmp_path):
    f = tmp_path / "r.csv"
    f.write_text(
        "id,sigla_tipo,ementa,tema,score,margem,tema_correto\n1,PL,x,A,0.5,0.1,A\n2,PL,y,A,0.5,0.1,\n3,PL,z,A,0.5,0.1,Inventado\n",
        encoding="utf-8-sig",
    )
    with pytest.raises(ValueError, match="id 2.*id 3"):
        av.ler_rotulada(f, {"A", "B"})
    f.write_text(
        "id,sigla_tipo,ementa,tema,score,margem,tema_correto,nota\n1,PL,x,A,0.5,0.1, B ,obs\n",
        encoding="utf-8-sig",
    )
    assert (
        av.ler_rotulada(f, {"A", "B"})[0]["correto"] == "B"
    )  # aparado; coluna extra ignorada


def test_ler_previsoes(tmp_path):
    f = tmp_path / "v1.csv"
    f.write_text(
        "id,tema,score,margem\n7,Saúde,0.412300,0.020000\n", encoding="utf-8-sig"
    )
    assert av.ler_previsoes(f) == {
        7: {"tema": "Saúde", "score": 0.4123, "margem": 0.02}
    }


def test_amostra_exclui_ids_ja_usados_e_e_reprodutivel():
    b = base()
    primeira = av.amostrar(b, 40, 10, seed=42)
    usados = {x["id"] for x in primeira}
    nova = av.amostrar(b, 30, 0, seed=7, excluir_ids=usados)
    assert len(nova) == 30 and not {x["id"] for x in nova} & usados
    assert all(x["sigla_tipo"] != "PDL" for x in nova)
    assert nova == av.amostrar(b, 30, 0, seed=7, excluir_ids=usados)


def test_ids_de_csv_le_varios_ficheiros(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text("id,x\n1,a\n2,b\n", encoding="utf-8-sig")
    b.write_text("id,x\n2,c\n9,d\n", encoding="utf-8-sig")
    assert av.ids_de_csv([a, b]) == {1, 2, 9}


def test_comparar_devolve_erros_com_nota_e_saldo_das_mudancas():
    rot = [
        {**_rot(1, "PL", "A"), "nota": "ambígua"},
        {**_rot(2, "PL", "A"), "nota": ""},
        {**_rot(3, "PL", "A"), "nota": ""},
        {**_rot(4, "PL", "A"), "nota": ""},
    ]
    v1 = {1: _p("B", 0.1), 2: _p("A", 0.1), 3: _p("B", 0.1), 4: _p("A", 0.1)}
    v2 = {1: _p("B", 0.1), 2: _p("C", 0.1), 3: _p("A", 0.1), 4: _p("A", 0.1)}
    r = av.comparar(rot, v1, v2)
    assert r["saldo"] == {
        "errado_para_certo": 1,
        "certo_para_errado": 1,
        "errado_para_outro_errado": 0,
    }
    assert [(e["id"], e["nota"]) for e in r["erros"]] == [(1, "ambígua"), (2, "")]


def test_ler_rotulada_guarda_a_nota(tmp_path):
    f = tmp_path / "r.csv"
    f.write_text(
        "id,sigla_tipo,ementa,tema,score,margem,tema_correto,nota\n1,PL,x,A,0.5,0.1,A,duvidoso\n",
        encoding="utf-8-sig",
    )
    assert av.ler_rotulada(f, {"A"})[0]["nota"] == "duvidoso"
