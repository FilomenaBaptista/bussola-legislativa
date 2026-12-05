"""Normalização do raw JSON em DataFrames (lê só do raw, nunca da API).

Cada `normalizar_*` recebe os registos já lidos do raw e devolve um DataFrame
com colunas em `snake_case` português. As colunas `_origem`, `_extraido_em` e
`_bruto` acompanham cada linha (ficheiro de origem, momento da extração e
registo original) para dedup e quarentena; saem antes da carga.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

log = logging.getLogger(__name__)

FUSO = "America/Sao_Paulo"

_RE_PARTIDO = re.compile(r"/partidos/(\d+)")
_RE_DEPUTADO = re.compile(r"/deputados/(\d+)/despesas")

COLUNAS_AUXILIARES = ("_origem", "_extraido_em", "_bruto")

# recursos de "retrato" (um snapshot): usa-se a pasta mais recente
SNAPSHOTS = ("partidos", "deputados")


@dataclass(frozen=True)
class Registo:
    """Um registo do raw com a sua proveniência."""

    dados: dict[str, Any]
    origem: str
    extraido_em: str
    meta: dict[str, Any]


# ---------------------------------------------------------------- leitura do raw


def _pastas(base: Path) -> list[tuple[date, Path]]:
    pastas = []
    if base.is_dir():
        for p in base.iterdir():
            try:
                pastas.append((date.fromisoformat(p.name), p))
            except ValueError:
                log.warning("pasta ignorada no raw (nome não é uma data): %s", p)
    return sorted(pastas)


def selecionar_pastas(
    raw_dir: Path, recurso: str, inicio: date, fim: date
) -> list[Path]:
    """Pastas do raw a ler para a janela [inicio, fim].

    - partidos/deputados: só o snapshot mais recente;
    - despesas: pastas mensais desde o 1.º dia do mês de `inicio` até `fim`;
    - restantes: pastas cujo início de janela cai em [inicio, fim].
    """
    pastas = _pastas(Path(raw_dir) / recurso)
    if recurso in SNAPSHOTS:
        return [p for _, p in pastas[-1:]]
    if recurso == "despesas":
        minimo = inicio.replace(day=1)
        return [p for d, p in pastas if minimo <= d <= fim]
    return [p for d, p in pastas if inicio <= d <= fim]


def ler_registos(pastas: list[Path]) -> Iterator[Registo]:
    """Lê os ficheiros .json das pastas, em ordem estável (nome do ficheiro)."""
    for pasta in pastas:
        for ficheiro in sorted(pasta.glob("*.json")):
            try:
                doc = json.loads(ficheiro.read_text(encoding="utf-8"))
                dados = doc["dados"]
            except (json.JSONDecodeError, KeyError, OSError) as erro:
                log.error(
                    "raw ilegível, ignorado: %s (%s)", ficheiro, type(erro).__name__
                )
                continue
            meta = doc.get("meta", {})
            itens = dados if isinstance(dados, list) else [dados]
            for item in itens:
                yield Registo(item, ficheiro.name, meta.get("extraido_em", ""), meta)


# ---------------------------------------------------------------- utilitários


def _texto(serie: pd.Series) -> pd.Series:
    """Texto aparado; vazio ou só espaços vira nulo."""
    s = serie.astype("string").str.strip()
    return s.mask(s == "")


def _inteiro(serie: pd.Series) -> pd.Series:
    return pd.to_numeric(serie, errors="coerce").astype("Int64")


def _data_hora(serie: pd.Series) -> pd.Series:
    """Texto sem fuso -> timestamp em America/Sao_Paulo (inválido vira NaT)."""
    dt = pd.to_datetime(serie, errors="coerce", format="ISO8601")
    return dt.dt.tz_localize(FUSO, ambiguous="NaT", nonexistent="shift_forward")


def _base(registos: list[Registo], colunas: dict[str, str]) -> pd.DataFrame:
    """json_normalize dos registos + colunas auxiliares; só as colunas pedidas."""
    if not registos:
        return pd.DataFrame(columns=[*colunas.values(), *COLUNAS_AUXILIARES])
    df = pd.json_normalize([r.dados for r in registos], sep="_")
    for original in colunas:
        if original not in df.columns:
            df[original] = None
    df = df[list(colunas)].rename(columns=colunas)
    df["_origem"] = [r.origem for r in registos]
    df["_extraido_em"] = [r.extraido_em for r in registos]
    df["_bruto"] = [r.dados for r in registos]
    return df


# ---------------------------------------------------------------- por recurso


def normalizar_partidos(registos: list[Registo]) -> pd.DataFrame:
    df = _base(registos, {"id": "id", "sigla": "sigla", "nome": "nome", "uri": "uri"})
    df["id"] = _inteiro(df["id"])
    for c in ("sigla", "nome", "uri"):
        df[c] = _texto(df[c])
    return df


def normalizar_deputados(registos: list[Registo]) -> pd.DataFrame:
    df = _base(
        registos,
        {
            "id": "id",
            "nome": "nome",
            "uriPartido": "uri_partido",
            "siglaUf": "sigla_uf",
            "idLegislatura": "id_legislatura",
            "email": "email",
            "uri": "uri",
        },
    )
    df["id"] = _inteiro(df["id"])
    df["id_legislatura"] = _inteiro(df["id_legislatura"])
    # a API não devolve o id do partido: vem na URI (.../partidos/36899)
    df["partido_id"] = _inteiro(
        df["uri_partido"].astype("string").str.extract(_RE_PARTIDO, expand=False)
    )
    for c in ("nome", "sigla_uf", "email", "uri"):
        df[c] = _texto(df[c])
    return df.drop(columns="uri_partido")


def normalizar_proposicoes(registos: list[Registo]) -> pd.DataFrame:
    df = _base(
        registos,
        {
            "id": "id",
            "siglaTipo": "sigla_tipo",
            "numero": "numero",
            "ano": "ano",
            "ementa": "ementa",
            "dataApresentacao": "data_apresentacao",
            "uri": "uri",
        },
    )
    for c in ("id", "numero", "ano"):
        df[c] = _inteiro(df[c])
    for c in ("sigla_tipo", "ementa", "uri"):
        df[c] = _texto(df[c])
    df["data_apresentacao"] = _data_hora(df["data_apresentacao"])
    return df


def normalizar_votacoes(registos: list[Registo]) -> pd.DataFrame:
    df = _base(
        registos,
        {
            "id": "id",
            "data": "data",
            "descricao": "descricao",
            "aprovacao": "aprovacao",
            "siglaOrgao": "sigla_orgao",
            "uri": "uri",
        },
    )
    for c in ("id", "descricao", "sigla_orgao", "uri"):
        df[c] = _texto(df[c])
    df["data"] = _data_hora(df["data"])  # só data na API: meia-noite de São Paulo
    df["aprovacao"] = _inteiro(df["aprovacao"])  # float com NaN -> Int64
    return df


def normalizar_votacoes_proposicoes(registos: list[Registo]) -> pd.DataFrame:
    """Uma linha por (votação, proposição afetada), a partir do detalhe."""
    linhas = []
    for r in registos:
        afetadas = r.dados.get("proposicoesAfetadas") or []
        for prop in afetadas:
            linhas.append(
                {
                    "votacao_id": r.dados.get("id"),
                    "proposicao_id": prop.get("id"),
                    "_origem": r.origem,
                    "_extraido_em": r.extraido_em,
                    "_bruto": {"votacao_id": r.dados.get("id"), "proposicao": prop},
                }
            )
    df = pd.DataFrame(
        linhas, columns=["votacao_id", "proposicao_id", *COLUNAS_AUXILIARES]
    )
    df["votacao_id"] = _texto(df["votacao_id"])
    df["proposicao_id"] = _inteiro(df["proposicao_id"])
    return df


def normalizar_despesas(registos: list[Registo]) -> pd.DataFrame:
    """`deputado_id`, `ano` e `mes` vêm do pedido (meta), não do documento."""
    df = _base(
        registos,
        {
            "tipoDespesa": "tipo_despesa",
            "nomeFornecedor": "fornecedor",
            "cnpjCpfFornecedor": "cnpj_cpf",
            "dataDocumento": "data_documento",
            "valorDocumento": "valor_documento",
            "valorGlosa": "valor_glosa",
            "valorLiquido": "valor_liquido",
            "codDocumento": "cod_documento",
        },
    )
    achados = [_RE_DEPUTADO.search(r.meta.get("url") or "") for r in registos]
    df["deputado_id"] = _inteiro(
        pd.Series([m.group(1) if m else None for m in achados], index=df.index)
    )
    df["ano"] = _inteiro(
        pd.Series(
            [r.meta.get("parametros", {}).get("ano") for r in registos], index=df.index
        )
    )
    df["mes"] = _inteiro(
        pd.Series(
            [r.meta.get("parametros", {}).get("mes") for r in registos], index=df.index
        )
    )
    for c in ("tipo_despesa", "fornecedor", "cnpj_cpf", "cod_documento"):
        df[c] = _texto(df[c])
    for c in ("valor_documento", "valor_glosa", "valor_liquido"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["data_documento"] = _data_hora(df["data_documento"])
    return df
