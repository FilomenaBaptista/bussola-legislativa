"""Regras de qualidade (spec.md §5.2) e quarentena de registos inválidos.

Cada regra devolve, para cada linha, o motivo da falha (ou nulo). As regras
aplicam-se por ordem e cada linha fica com o *primeiro* motivo que falhar, de
modo que `lidos = válidos + quarentena + duplicados`. Nada é descartado em
silêncio: o que falha vai para a quarentena com o motivo e o registo original.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from src.transform.normalize import COLUNAS_AUXILIARES, FUSO

log = logging.getLogger(__name__)

DATA_MINIMA = date(2019, 1, 1)

Regra = Callable[[pd.DataFrame], pd.Series]


@dataclass
class Resumo:
    """Contagens de uma validação (vão para `ingestao_log`)."""

    recurso: str
    lidos: int = 0
    validos: int = 0
    quarentena: int = 0
    duplicados: int = 0
    motivos: dict[str, int] = field(default_factory=dict)


@dataclass
class Resultado:
    validos: pd.DataFrame
    quarentena: pd.DataFrame  # colunas das linhas + `_motivo`
    resumo: Resumo


def hoje_sp() -> date:
    return pd.Timestamp.now(tz=FUSO).date()


# ---------------------------------------------------------------- regras


def chave_nao_nula(*campos: str) -> Regra:
    def regra(df: pd.DataFrame) -> pd.Series:
        motivo = pd.Series(pd.NA, index=df.index, dtype="object")
        for campo in campos:
            motivo = motivo.mask(
                motivo.isna() & df[campo].isna(), f"chave_nula:{campo}"
            )
        return motivo

    return regra


def obrigatorio(*campos: str) -> Regra:
    """Campo obrigatório: nulo, vazio ou só espaços falha (texto já vem aparado)."""

    def regra(df: pd.DataFrame) -> pd.Series:
        motivo = pd.Series(pd.NA, index=df.index, dtype="object")
        for campo in campos:
            motivo = motivo.mask(
                motivo.isna() & df[campo].isna(), f"campo_obrigatorio_nulo:{campo}"
            )
        return motivo

    return regra


def data_no_intervalo(campo: str, hoje: date) -> Regra:
    """`2019-01-01 <= data <= hoje`. Nulos passam (use `obrigatorio` se for exigida)."""
    minimo = pd.Timestamp(DATA_MINIMA, tz=FUSO)
    maximo = pd.Timestamp(hoje, tz=FUSO) + pd.Timedelta(days=1)  # fim do dia `hoje`

    def regra(df: pd.DataFrame) -> pd.Series:
        s = df[campo]
        fora = s.notna() & ((s < minimo) | (s >= maximo))
        return pd.Series(pd.NA, index=df.index, dtype="object").mask(
            fora, f"data_fora_intervalo:{campo}"
        )

    return regra


def valor_positivo(campo: str) -> Regra:
    """`valor_documento > 0`. Nulo falha também (campo monetário obrigatório)."""

    def regra(df: pd.DataFrame) -> pd.Series:
        s = df[campo]
        motivo = pd.Series(pd.NA, index=df.index, dtype="object")
        motivo = motivo.mask(s.isna(), f"campo_obrigatorio_nulo:{campo}")
        return motivo.mask(s.notna() & (s <= 0), f"valor_nao_positivo:{campo}")

    return regra


def cod_documento_utilizavel(df: pd.DataFrame) -> pd.Series:
    """`cod_documento` não vazio e diferente de '0'."""
    cod = df["cod_documento"]
    invalido = cod.isna() | (cod == "0")
    return pd.Series(pd.NA, index=df.index, dtype="object").mask(
        invalido, "cod_documento_invalido"
    )


def existe_na_dimensao(campo: str, ids: Collection, *, nulo_ok: bool = False) -> Regra:
    """Integridade referencial: o valor tem de existir na dimensão."""
    conjunto = set(ids)

    def regra(df: pd.DataFrame) -> pd.Series:
        s = df[campo]
        ausente = ~s.isin(conjunto)
        ausente = ausente & s.notna() if nulo_ok else ausente
        return pd.Series(pd.NA, index=df.index, dtype="object").mask(
            ausente, f"integridade_referencial:{campo}"
        )

    return regra


# ---------------------------------------------------------------- motor


def deduplicar(df: pd.DataFrame, chave: list[str]) -> tuple[pd.DataFrame, int]:
    """Mantém o registo mais recente (por `_extraido_em`; empate: o último lido)."""
    if df.empty:
        return df, 0
    ordem = df.sort_values("_extraido_em", kind="stable")
    mantidos = ordem.drop_duplicates(subset=chave, keep="last").index
    resultado = df.loc[df.index.isin(mantidos)]
    return resultado, len(df) - len(resultado)


def validar(
    df: pd.DataFrame, recurso: str, regras: list[Regra], chave_dedup: list[str]
) -> Resultado:
    """Aplica as regras por ordem e depois deduplica os válidos pela chave."""
    resumo = Resumo(recurso, lidos=len(df))
    restantes = df
    rejeitados: list[pd.DataFrame] = []
    for regra in regras:
        if restantes.empty:
            break
        motivo = regra(restantes)
        falhou = motivo.notna()
        if falhou.any():
            lote = restantes[falhou].copy()
            lote["_motivo"] = motivo[falhou]
            rejeitados.append(lote)
            restantes = restantes[~falhou]
    validos, resumo.duplicados = deduplicar(restantes, chave_dedup)
    quarentena = (
        pd.concat(rejeitados).sort_index()
        if rejeitados
        else df.iloc[0:0].assign(_motivo=pd.Series(dtype="object"))
    )
    resumo.validos = len(validos)
    resumo.quarentena = len(quarentena)
    resumo.motivos = quarentena["_motivo"].value_counts().to_dict()
    assert resumo.lidos == resumo.validos + resumo.quarentena + resumo.duplicados
    return Resultado(validos.reset_index(drop=True), quarentena, resumo)


# ---------------------------------------------------------------- por recurso


def validar_partidos(df: pd.DataFrame) -> Resultado:
    return validar(
        df,
        "partidos",
        [chave_nao_nula("id"), obrigatorio("sigla")],
        ["id"],
    )


def validar_deputados(df: pd.DataFrame, partidos_ids: Collection[int]) -> Resultado:
    return validar(
        df,
        "deputados",
        [
            chave_nao_nula("id"),
            obrigatorio("nome"),
            existe_na_dimensao("partido_id", partidos_ids, nulo_ok=True),
        ],
        ["id"],
    )


def validar_proposicoes(df: pd.DataFrame, hoje: date | None = None) -> Resultado:
    hoje = hoje or hoje_sp()
    return validar(
        df,
        "proposicoes",
        [
            chave_nao_nula("id"),
            obrigatorio("sigla_tipo", "ementa", "data_apresentacao"),
            data_no_intervalo("data_apresentacao", hoje),
        ],
        ["id"],
    )


def validar_votacoes(df: pd.DataFrame, hoje: date | None = None) -> Resultado:
    hoje = hoje or hoje_sp()
    return validar(
        df,
        "votacoes",
        [
            chave_nao_nula("id"),
            obrigatorio("data"),
            data_no_intervalo("data", hoje),
        ],
        ["id"],
    )


def validar_votacoes_proposicoes(
    df: pd.DataFrame, votacoes_ids: Collection[str]
) -> Resultado:
    return validar(
        df,
        "votacoes_proposicoes",
        [
            chave_nao_nula("votacao_id", "proposicao_id"),
            existe_na_dimensao("votacao_id", votacoes_ids),
        ],
        ["votacao_id", "proposicao_id"],
    )


def validar_despesas(
    df: pd.DataFrame, deputados_ids: Collection[int], hoje: date | None = None
) -> Resultado:
    hoje = hoje or hoje_sp()
    return validar(
        df,
        "despesas",
        [
            chave_nao_nula("deputado_id"),
            obrigatorio("ano", "mes"),
            cod_documento_utilizavel,
            valor_positivo("valor_documento"),
            data_no_intervalo("data_documento", hoje),
            existe_na_dimensao("deputado_id", deputados_ids),
        ],
        ["deputado_id", "cod_documento"],
    )


# ---------------------------------------------------------------- saída


def _json_seguro(valor):
    """Converte tipos do pandas para algo que o json aceita."""
    if valor is None or valor is pd.NA:
        return None
    if isinstance(valor, pd.Timestamp):
        return valor.isoformat()
    return str(valor)


def gravar_quarentena(
    resultado: Resultado, pasta: Path, inicio: date, fim: date
) -> Path | None:
    """Grava `{recurso}_{inicio}_{fim}.jsonl`: motivo + registo original.

    O nome inclui a janela, por isso re-executar a mesma janela reescreve o
    mesmo ficheiro (idempotente) sem apagar a quarentena de outras janelas.
    Sem registos em quarentena não grava nada (e remove um ficheiro antigo da
    mesma janela, que já não reflete a realidade).
    """
    nome = f"{resultado.resumo.recurso}_{inicio.isoformat()}_{fim.isoformat()}.jsonl"
    destino = Path(pasta) / nome
    q = resultado.quarentena
    if q.empty:
        destino.unlink(missing_ok=True)
        return None
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for linha in q.to_dict("records"):
            f.write(
                json.dumps(
                    {
                        "motivo": linha["_motivo"],
                        "origem": linha["_origem"],
                        "extraido_em": linha["_extraido_em"],
                        "registro": linha["_bruto"],
                    },
                    ensure_ascii=False,
                    default=_json_seguro,
                )
                + "\n"
            )
    tmp.replace(destino)
    return destino


def para_carga(df: pd.DataFrame) -> pd.DataFrame:
    """Tira as colunas auxiliares antes de gravar o processado."""
    return df.drop(columns=[c for c in COLUNAS_AUXILIARES if c in df.columns])
