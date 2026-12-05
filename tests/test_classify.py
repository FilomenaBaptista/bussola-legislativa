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
