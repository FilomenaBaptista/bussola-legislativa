"""Amostra estratificada para avaliação manual da classificação (spec §8.4)."""

from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Any

SEED_PADRAO = 42
COLUNAS = ["id", "sigla_tipo", "ementa", "tema", "score", "margem", "tema_correto"]


def amostrar(
    linhas: list[dict[str, Any]], n_nao_pdl: int, n_pdl: int, seed: int = SEED_PADRAO
) -> list[dict[str, Any]]:
    """`n_nao_pdl` de PL/PLP/PEC/MPV + `n_pdl` de PDL, sem repetição. A seed fixa torna
    o resultado reprodutível; a ordem final é embaralhada para não revelar o tipo."""
    rng = random.Random(seed)
    ordenadas = sorted(linhas, key=lambda x: x["id"])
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
