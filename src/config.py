"""Configuração central: lê variáveis de ambiente (.env) via python-dotenv."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[1]

API_BASE_PADRAO = "https://dadosabertos.camara.leg.br/api/v2"
TIPOS_PROPOSICAO_PADRAO = "PL,PLP,PEC,PDL,MPV"


@dataclass(frozen=True)
class Config:
    """Parâmetros do pipeline (todos vêm do ambiente, com valores por defeito)."""

    api_base: str
    janela_dias: int
    tipos_proposicao: tuple[str, ...]
    meses_despesas: int
    pausa_s: float
    raw_dir: Path
    log_dir: Path
    log_nivel: str
    processado_dir: Path = RAIZ / "data" / "processado"
    quarentena_dir: Path = RAIZ / "data" / "quarentena"
    temas_yaml: Path = RAIZ / "config" / "temas.yaml"
    sql_dir: Path = RAIZ / "sql"
    avaliacao_dir: Path = RAIZ / "data" / "avaliacao"
    # segredo: fora do repr para nunca aparecer em logs nem tracebacks
    database_url: str | None = field(default=None, repr=False)
    openai_api_key: str | None = field(default=None, repr=False)
    modelo_embedding: str = "text-embedding-3-small"
    # US$ por milhão de tokens (confirmar em platform.openai.com; spec §8.3)
    preco_embedding_usd_milhao: float = 0.02
    # tema_confianca (por margem 1.º-2.º tema): alta >= alta; media >= media; senão baixa
    confianca_alta_margem: float = 0.05
    confianca_media_margem: float = 0.02


def _inteiro(nome: str, padrao: int) -> int:
    """Lê um inteiro positivo do ambiente."""
    bruto = os.getenv(nome, str(padrao)).strip()
    try:
        valor = int(bruto)
    except ValueError as erro:
        raise ValueError(f"{nome} tem de ser um inteiro, recebido {bruto!r}") from erro
    if valor < 1:
        raise ValueError(f"{nome} tem de ser >= 1, recebido {valor}")
    return valor


def _preco() -> float:
    bruto = os.getenv("EMBEDDING_PRECO_USD_POR_MILHAO", "0.02").strip()
    try:
        valor = float(bruto)
    except ValueError as erro:
        raise ValueError(
            "EMBEDDING_PRECO_USD_POR_MILHAO tem de ser um número"
        ) from erro
    if valor <= 0:
        raise ValueError("EMBEDDING_PRECO_USD_POR_MILHAO tem de ser > 0")
    return valor


def _limiares_confianca() -> dict[str, float]:
    def ler(nome: str, padrao: str) -> float:
        bruto = os.getenv(nome, padrao).strip()
        try:
            return float(bruto)
        except ValueError as erro:
            raise ValueError(
                f"{nome} tem de ser um número, recebido {bruto!r}"
            ) from erro

    alta = ler("CONFIANCA_ALTA_MARGEM", "0.05")
    media = ler("CONFIANCA_MEDIA_MARGEM", "0.02")
    if not 0 < media < alta:
        raise ValueError(
            f"os limiares têm de cumprir 0 < CONFIANCA_MEDIA_MARGEM ({media}) "
            f"< CONFIANCA_ALTA_MARGEM ({alta})"
        )
    return {"confianca_alta_margem": alta, "confianca_media_margem": media}


def carregar_config() -> Config:
    """Carrega o .env (se existir) e devolve a configuração."""
    load_dotenv(RAIZ / ".env")
    tipos = tuple(
        t.strip().upper()
        for t in os.getenv("TIPOS_PROPOSICAO", TIPOS_PROPOSICAO_PADRAO).split(",")
        if t.strip()
    )
    if not tipos:
        raise ValueError("TIPOS_PROPOSICAO não pode ficar vazio")
    try:
        pausa = float(os.getenv("API_PAUSA_S", "0.25"))
    except ValueError as erro:
        raise ValueError("API_PAUSA_S tem de ser um número") from erro
    return Config(
        api_base=os.getenv("CAMARA_API_BASE", API_BASE_PADRAO).rstrip("/"),
        janela_dias=_inteiro("JANELA_DIAS", 7),
        tipos_proposicao=tipos,
        meses_despesas=_inteiro("MESES_DESPESAS", 2),
        pausa_s=max(pausa, 0.0),
        raw_dir=RAIZ / "data" / "raw",
        log_dir=RAIZ / "data" / "logs",
        log_nivel=os.getenv("LOG_NIVEL", "INFO").upper(),
        database_url=os.getenv("DATABASE_URL") or None,
        openai_api_key=os.getenv("OPENAI_API_KEY") or None,
        modelo_embedding=os.getenv(
            "OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"
        ).strip(),
        preco_embedding_usd_milhao=_preco(),
        **_limiares_confianca(),
    )
