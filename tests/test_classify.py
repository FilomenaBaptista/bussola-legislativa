"""Cosseno, top-k e atribuição com vetores sintéticos (sem rede, sem base)."""

import numpy as np
import pytest

from src.ai import classify as cls
from src.load import postgres as pg

TEMAS = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])


def test_cosseno_de_vetores_conhecidos():
    props = np.array([[1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [-1.0, 0.0, 0.0]])
    sim = cls.similaridades(props, TEMAS)
    assert sim.shape == (3, 3)
    assert sim[0, 0] == pytest.approx(1.0) and sim[0, 1] == pytest.approx(0.0)
    assert sim[1, 0] == pytest.approx(1 / np.sqrt(2))
    assert sim[2, 0] == pytest.approx(-1.0)


def test_cosseno_ignora_a_norma_dos_vetores():
    a = cls.similaridades(np.array([[0.2, 0.1, 0.0]]), TEMAS)
    b = cls.similaridades(np.array([[200.0, 100.0, 0.0]]), TEMAS * 7)
    assert np.allclose(a, b)


def test_classificar_atribui_o_tema_de_maior_similaridade():
    props = np.array([[0.9, 0.1, 0.0], [0.1, 0.2, 0.95], [0.0, 1.0, 0.1]])
    idx, score = cls.classificar(props, TEMAS)
    assert idx.tolist() == [0, 2, 1]
    assert score[1] == pytest.approx(0.95 / np.linalg.norm([0.1, 0.2, 0.95]))
    assert (score <= 1.0 + 1e-12).all()


def test_empate_fica_com_o_primeiro_tema():
    idx, score = cls.classificar(np.array([[1.0, 1.0, 0.0]]), TEMAS)
    assert idx.tolist() == [0] and score[0] == pytest.approx(1 / np.sqrt(2))


def test_top_k_ordenado_do_melhor_para_o_pior_e_coerente_com_classificar():
    props = np.array([[0.5, 0.3, 0.8], [0.9, 0.0, 0.1]])
    sim = cls.similaridades(props, TEMAS)
    idx, scores = cls.top_k(sim, 3)
    assert idx.tolist() == [[2, 0, 1], [0, 2, 1]]
    assert (np.diff(scores, axis=1) <= 0).all()
    assert idx[:, 0].tolist() == cls.classificar(props, TEMAS)[0].tolist()


def test_top_k_com_k_maior_que_o_numero_de_temas():
    idx, _ = cls.top_k(cls.similaridades(np.array([[1.0, 0, 0]]), TEMAS), 10)
    assert idx.shape == (1, 3)


def test_vetor_nulo_e_dimensoes_diferentes_sao_recusados():
    with pytest.raises(ValueError, match="nulo"):
        cls.similaridades(np.array([[0.0, 0.0, 0.0]]), TEMAS)
    with pytest.raises(ValueError, match="dimensões"):
        cls.similaridades(np.array([[1.0, 0.0]]), TEMAS)


def test_parse_vetor_do_formato_pgvector():
    assert pg.parse_vetor("[0.5,-1,2.25e-3]") == [0.5, -1.0, 0.00225]
    assert pg.parse_vetor(" [1] ") == [1.0]


def test_margem_e_a_diferenca_entre_o_1_e_o_2_tema():
    props = np.array([[1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.9, 1.0, 0.0]])
    idx, score, margem = cls.classificar_com_margem(props, TEMAS)
    assert idx.tolist() == [0, 0, 1]  # empate exato vai para o primeiro
    assert margem[0] == pytest.approx(1.0)  # 1.0 - 0.0
    assert margem[1] == pytest.approx(0.0)  # empate
    assert 0 < margem[2] < 0.1  # quase empate
    assert (margem >= 0).all() and (margem <= score + 1e-12).all()


def test_margem_com_um_so_tema_e_o_proprio_score():
    _, score, margem = cls.classificar_com_margem(
        np.array([[1.0, 1.0]]), np.array([[1.0, 0.0]])
    )
    assert margem[0] == pytest.approx(score[0])


def test_percentis():
    p = cls.percentis(range(101))
    assert p[0] == 0 and p[50] == 50 and p[100] == 100 and p[95] == pytest.approx(95)
    assert cls.percentis([]) == {}


def test_sql_de_gravacao_so_toca_em_proposicoes_sem_tema():
    sql = pg.SQL_GRAVAR_CLASSIFICACAO
    assert "WHERE p.id = v.id AND p.tema_id IS NULL" in sql  # nunca sobrescreve
    assert "VALUES %s" in sql and "RETURNING p.id" in sql
    assert not any(p in sql.upper() for p in ("DROP", "TRUNCATE", "DELETE"))
    for col in (
        "tema_id",
        "tema_score",
        "tema_margem",
        "embedding",
        "classificado_em",
        "modelo_embedding",
    ):
        assert col in sql


def test_gravar_classificacoes_conta_as_linhas_realmente_gravadas(monkeypatch):
    import contextlib

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return contextlib.nullcontext()

    chamadas = {}

    def falso(cur, sql, linhas, template, page_size, fetch):
        chamadas.update(sql=sql, template=template, page_size=page_size, fetch=fetch)
        return [
            (l[0],) for l in linhas[:2]
        ]  # a base só aceitou 2 (as outras já tinham tema)

    monkeypatch.setattr(pg, "execute_values", falso)
    linhas = [(i, 1, 0.5, 0.1, "[0.1]", "m") for i in range(3)]
    assert pg.gravar_classificacoes(Conn(), linhas) == 2
    assert chamadas["page_size"] == 3 and chamadas["fetch"] is True
    assert pg.gravar_classificacoes(Conn(), []) == 0
