"""Classificação por similaridade de cosseno (spec §8.2). Sem rede e sem SQL."""

from __future__ import annotations

import numpy as np


def normalizar_linhas(matriz: np.ndarray) -> np.ndarray:
    """Cada linha com norma 1 (o cosseno passa a ser um produto interno)."""
    m = np.asarray(matriz, dtype=np.float64)
    if m.ndim != 2:
        raise ValueError(f"esperava uma matriz 2D, recebi {m.ndim}D")
    normas = np.linalg.norm(m, axis=1, keepdims=True)
    if np.any(normas == 0):
        raise ValueError("vetor nulo: não há cosseno definido")
    return m / normas


def similaridades(emb_props: np.ndarray, emb_temas: np.ndarray) -> np.ndarray:
    """Matriz (n_proposicoes, n_temas) de cosseno."""
    a, b = normalizar_linhas(emb_props), normalizar_linhas(emb_temas)
    if a.shape[1] != b.shape[1]:
        raise ValueError(f"dimensões diferentes: {a.shape[1]} vs {b.shape[1]}")
    return a @ b.T


def top_k(sim: np.ndarray, k: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """Índices e scores dos `k` temas mais parecidos, do melhor para o pior.
    Empates ficam pela ordem dos temas (estável)."""
    k = min(k, sim.shape[1])
    idx = np.argsort(-sim, axis=1, kind="stable")[:, :k]
    return idx, np.take_along_axis(sim, idx, axis=1)


def classificar(
    emb_props: np.ndarray, emb_temas: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Tema de maior similaridade e o respetivo score, por proposição.
    O limiar (abaixo dele -> "Outros") é aplicado à parte."""
    sim = similaridades(emb_props, emb_temas)
    return sim.argmax(axis=1), sim.max(axis=1)


def classificar_com_margem(
    emb_props: np.ndarray, emb_temas: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(tema, score, margem) por proposição; margem = score do 1.º menos o do 2.º."""
    sim = similaridades(emb_props, emb_temas)
    _, scores = top_k(sim, 2)
    margem = scores[:, 0] - scores[:, 1] if scores.shape[1] > 1 else scores[:, 0]
    return sim.argmax(axis=1), sim.max(axis=1), margem


PERCENTIS = (0, 5, 10, 25, 50, 75, 90, 95, 100)


def percentis(valores, pontos: tuple[int, ...] = PERCENTIS) -> dict[int, float]:
    """Percentis de uma amostra (interpolação linear). Vazia -> {}."""
    v = np.asarray(list(valores), dtype=np.float64)
    if v.size == 0:
        return {}
    return {p: float(np.percentile(v, p)) for p in pontos}
