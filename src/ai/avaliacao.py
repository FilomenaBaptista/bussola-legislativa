"""Amostra estratificada para avaliação manual da classificação (spec §8.4)."""

from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Any

SEED_PADRAO = 42
COLUNAS = ["id", "sigla_tipo", "ementa", "tema", "score", "margem", "tema_correto"]


def ids_de_csv(caminhos: list[Path]) -> set[int]:
    """Ids já usados noutras amostras (coluna `id`), para não os repetir."""
    ids: set[int] = set()
    for c in caminhos:
        with Path(c).open(encoding="utf-8-sig", newline="") as f:
            ids |= {int(r["id"]) for r in csv.DictReader(f)}
    return ids


def amostrar(
    linhas: list[dict[str, Any]],
    n_nao_pdl: int,
    n_pdl: int,
    seed: int = SEED_PADRAO,
    excluir_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """`n_nao_pdl` de PL/PLP/PEC/MPV + `n_pdl` de PDL, sem repetição. A seed fixa torna
    o resultado reprodutível; a ordem final é embaralhada para não revelar o tipo."""
    rng = random.Random(seed)
    excluir_ids = excluir_ids or set()
    ordenadas = sorted(
        (x for x in linhas if x["id"] not in excluir_ids), key=lambda x: x["id"]
    )
    pdl = [x for x in ordenadas if x["sigla_tipo"] == "PDL"]
    outras = [x for x in ordenadas if x["sigla_tipo"] != "PDL"]
    if len(pdl) < n_pdl or len(outras) < n_nao_pdl:
        raise ValueError(
            f"amostra impossível: pedi {n_nao_pdl} não-PDL e {n_pdl} PDL, "
            f"há {len(outras)} e {len(pdl)}"
        )
    escolhidas = rng.sample(outras, n_nao_pdl) + rng.sample(pdl, n_pdl)
    rng.shuffle(escolhidas)
    return escolhidas


def gravar_csv(
    caminho: Path, linhas: list[dict[str, Any]], sobrescrever: bool = False
) -> Path:
    """CSV em UTF-8 com BOM (abre bem no Excel). Nunca apaga um ficheiro que já
    existe sem `sobrescrever`: pode já ter o `tema_correto` preenchido à mão."""
    caminho = Path(caminho)
    if caminho.exists() and not sobrescrever:
        raise FileExistsError(
            f"{caminho} já existe (pode ter avaliação preenchida); use --sobrescrever"
        )
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUNAS)
        w.writeheader()
        for x in linhas:
            w.writerow(
                {
                    "id": x["id"],
                    "sigla_tipo": x["sigla_tipo"],
                    "ementa": x["ementa"],
                    "tema": x["tema"],
                    "score": f"{x['score']:.4f}",
                    "margem": f"{x['margem']:.4f}",
                    "tema_correto": "",
                }
            )
    return caminho


# ---------------------------------------------------------------- avaliação v1 vs v2

FAIXAS_MARGEM = ((0.0, 0.02), (0.02, 0.05), (0.05, float("inf")))


def ler_rotulada(caminho: Path, temas_validos: set[str]) -> list[dict[str, Any]]:
    """Lê a amostra preenchida. Recusa linhas sem rótulo ou com tema inexistente."""
    with Path(caminho).open(encoding="utf-8-sig", newline="") as f:
        linhas = list(csv.DictReader(f))
    erros = [
        f"id {r['id']}: {r['tema_correto']!r}"
        for r in linhas
        if r["tema_correto"].strip() not in temas_validos
    ]
    if erros:
        raise ValueError("tema_correto vazio ou inválido: " + "; ".join(erros[:5]))
    return [
        {
            "id": int(r["id"]),
            "sigla_tipo": r["sigla_tipo"],
            "ementa": r["ementa"],
            "correto": r["tema_correto"].strip(),
            "nota": (r.get("nota") or "").strip(),
        }
        for r in linhas
    ]


def ler_previsoes(caminho: Path) -> dict[int, dict[str, Any]]:
    """`id, tema, score, margem` -> {id: {...}} (CSV das previsões v1)."""
    with Path(caminho).open(encoding="utf-8-sig", newline="") as f:
        return {
            int(r["id"]): {
                "tema": r["tema"],
                "score": float(r["score"]),
                "margem": float(r["margem"]),
            }
            for r in csv.DictReader(f)
        }


def _acc(itens: list[dict[str, Any]], versao: str) -> tuple[int, int]:
    return sum(1 for x in itens if x[versao]["tema"] == x["correto"]), len(itens)


def comparar(
    rotuladas: list[dict[str, Any]],
    v1: dict[int, dict[str, Any]],
    v2: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Acurácia global, por tipo e por faixa de margem, para v1 e v2, mais os itens
    que mudaram de tema e as confusões que sobram na v2."""
    itens = [{**r, "v1": v1[r["id"]], "v2": v2[r["id"]]} for r in rotuladas]
    pdl = [x for x in itens if x["sigla_tipo"] == "PDL"]
    nao = [x for x in itens if x["sigla_tipo"] != "PDL"]
    grupos = {"global": itens, "PDL": pdl, "não-PDL": nao}
    tabela = {nome: {v: _acc(g, v) for v in ("v1", "v2")} for nome, g in grupos.items()}

    faixas = {}
    for nome, g in (("não-PDL", nao), ("global", itens)):
        faixas[nome] = []
        for lo, hi in FAIXAS_MARGEM:
            linha = {"faixa": (lo, hi)}
            for v in ("v1", "v2"):
                sel = [
                    x for x in g if lo <= x[v]["margem"] < hi
                ]  # faixa da margem DESSA versão
                linha[v] = _acc(sel, v)
            faixas[nome].append(linha)
    mudaram = [x for x in itens if x["v1"]["tema"] != x["v2"]["tema"]]
    confusoes: dict[tuple[str, str], int] = {}
    for x in itens:
        if x["v2"]["tema"] != x["correto"]:
            chave = (x["correto"], x["v2"]["tema"])
            confusoes[chave] = confusoes.get(chave, 0) + 1
    erros = [x for x in itens if x["v2"]["tema"] != x["correto"]]
    saldo = {
        "errado_para_certo": 0,
        "certo_para_errado": 0,
        "errado_para_outro_errado": 0,
    }
    for x in mudaram:
        antes, depois = x["v1"]["tema"] == x["correto"], x["v2"]["tema"] == x["correto"]
        if not antes and depois:
            saldo["errado_para_certo"] += 1
        elif antes and not depois:
            saldo["certo_para_errado"] += 1
        else:
            saldo["errado_para_outro_errado"] += 1
    return {
        "tabela": tabela,
        "faixas": faixas,
        "mudaram": mudaram,
        "confusoes": confusoes,
        "erros": erros,
        "saldo": saldo,
    }
