"""Orquestra a transformação: raw -> validação -> processado + quarentena.

Lê só do raw (nunca da API). Grava em `data/processado/{recurso}.jsonl` o que
a carga vai ler e em `data/quarentena/` o que falhou, com o motivo.
"""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import date
from pathlib import Path

import pandas as pd

from src.config import Config
from src.transform import normalize as nz
from src.transform import validate as vd

log = logging.getLogger(__name__)

# ordem de dependência: dimensões antes dos factos
RECURSOS_PROCESSADOS = (
    "partidos",
    "deputados",
    "proposicoes",
    "votacoes",
    "votacoes_proposicoes",
    "despesas",
)


def _celula(valor):
    """Valor do pandas -> valor JSON (None, int, float, str)."""
    if valor is None or valor is pd.NA or valor is pd.NaT:
        return None
    if isinstance(valor, float) and math.isnan(valor):
        return None
    if isinstance(valor, pd.Timestamp):
        return valor.isoformat()
    if hasattr(valor, "item"):  # escalares numpy
        return valor.item()
    return valor


def gravar_processado(df: pd.DataFrame, pasta: Path, recurso: str) -> Path:
    """JSON Lines, uma linha por registo, escrita atómica."""
    df = vd.para_carga(df)
    destino = Path(pasta) / f"{recurso}.jsonl"
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for linha in df.astype(object).to_dict("records"):
            f.write(
                json.dumps(
                    {k: _celula(v) for k, v in linha.items()}, ensure_ascii=False
                )
                + "\n"
            )
    os.replace(tmp, destino)
    return destino


def _ler(cfg: Config, recurso: str, inicio: date, fim: date) -> list[nz.Registo]:
    pastas = nz.selecionar_pastas(cfg.raw_dir, recurso, inicio, fim)
    if not pastas:
        log.warning("raw sem pastas para %s na janela %s -> %s", recurso, inicio, fim)
    registos = list(nz.ler_registos(pastas))
    log.info(
        "%s: %d registos lidos de %d pasta(s)", recurso, len(registos), len(pastas)
    )
    return registos


def executar_transform(
    cfg: Config, inicio: date, fim: date, hoje: date | None = None
) -> list[vd.Resumo]:
    """Normaliza e valida todos os recursos; devolve um resumo por recurso."""
    hoje = hoje or vd.hoje_sp()
    resultados: list[vd.Resultado] = []

    r = vd.validar_partidos(nz.normalizar_partidos(_ler(cfg, "partidos", inicio, fim)))
    resultados.append(r)
    partidos_ids = set(r.validos["id"].dropna())

    r = vd.validar_deputados(
        nz.normalizar_deputados(_ler(cfg, "deputados", inicio, fim)), partidos_ids
    )
    resultados.append(r)
    deputados_ids = set(r.validos["id"].dropna())

    resultados.append(
        vd.validar_proposicoes(
            nz.normalizar_proposicoes(_ler(cfg, "proposicoes", inicio, fim)), hoje
        )
    )

    r = vd.validar_votacoes(
        nz.normalizar_votacoes(_ler(cfg, "votacoes", inicio, fim)), hoje
    )
    resultados.append(r)
    votacoes_ids = set(r.validos["id"].dropna())

    resultados.append(
        vd.validar_votacoes_proposicoes(
            nz.normalizar_votacoes_proposicoes(
                _ler(cfg, "votacoes_detalhe", inicio, fim)
            ),
            votacoes_ids,
        )
    )

    r = vd.validar_despesas(
        nz.normalizar_despesas(_ler(cfg, "despesas", inicio, fim)), deputados_ids, hoje
    )
    if not r.validos.empty:  # DATE na base: só o dia, já no fuso de São Paulo
        r.validos["data_documento"] = r.validos["data_documento"].dt.strftime(
            "%Y-%m-%d"
        )
    resultados.append(r)

    for res in resultados:
        recurso = res.resumo.recurso
        gravar_processado(res.validos, cfg.processado_dir, recurso)
        vd.gravar_quarentena(res, cfg.quarentena_dir, inicio, fim)
    gravar_resumo(cfg.processado_dir, inicio, fim, [x.resumo for x in resultados])
    return [x.resumo for x in resultados]


def gravar_resumo(
    pasta: Path, inicio: date, fim: date, resumos: list[vd.Resumo]
) -> None:
    doc = {
        "janela_inicio": inicio.isoformat(),
        "janela_fim": fim.isoformat(),
        "recursos": {
            r.recurso: {
                "lidos": r.lidos,
                "validos": r.validos,
                "quarentena": r.quarentena,
                "duplicados": r.duplicados,
                "motivos": r.motivos,
            }
            for r in resumos
        },
    }
    Path(pasta).mkdir(parents=True, exist_ok=True)
    (Path(pasta) / "resumo_transform.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )
