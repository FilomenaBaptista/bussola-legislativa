"""Regras puras da rotina diária (`run --incremental`): janela, despesas e bloqueio.

Sem rede nem base de dados: a orquestração fica em `src/pipeline.py`.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Self
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

FUSO = ZoneInfo("America/Sao_Paulo")
PRIMEIRA_JANELA_DIAS = 7
MARGEM_DIAS = 2  # reprocessa os 2 dias anteriores à última carga (atrasos da API)
MAX_JANELA_DIAS = 31
BLOQUEIO_EXPIRA_HORAS = 6  # um bloqueio mais antigo é considerado de uma execução morta


def hoje_brasilia(agora: datetime | None = None) -> date:
    return (agora or datetime.now(UTC)).astimezone(FUSO).date()


def calcular_janela(
    ultima_carga: date | None,
    hoje: date,
    margem: int = MARGEM_DIAS,
    maximo: int = MAX_JANELA_DIAS,
) -> tuple[date, date]:
    """(inicio, fim) da extração: da última carga menos `margem` dias até hoje, com
    teto de `maximo` dias. Sem carga anterior: os últimos 7 dias."""
    if ultima_carga is None:
        return hoje - timedelta(days=PRIMEIRA_JANELA_DIAS - 1), hoje
    inicio = min(ultima_carga - timedelta(days=margem), hoje)
    mais_antigo = hoje - timedelta(days=maximo - 1)
    return max(inicio, mais_antigo), hoje


def extrair_despesas_hoje(hoje: date, meses_despesas: int, forcar: bool) -> bool:
    """Despesas são mensais: só no dia 1 (ou com --despesas) e se MESES_DESPESAS > 0."""
    return meses_despesas > 0 and (forcar or hoje.day == 1)


class BloqueioOcupado(RuntimeError):
    """Já existe outra execução em curso."""


class Bloqueio:
    """Bloqueio simples por ficheiro criado de forma atómica (O_EXCL)."""

    def __init__(
        self,
        caminho: Path,
        agora=lambda: datetime.now(UTC),
        expira_horas: float = BLOQUEIO_EXPIRA_HORAS,
    ) -> None:
        self.caminho = Path(caminho)
        self._agora = agora
        self._expira = timedelta(hours=expira_horas)
        self._meu = False

    def __enter__(self) -> Self:
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.caminho, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if not self._caducou():
                    raise BloqueioOcupado(
                        f"outra execução em curso ({self.caminho.name}); "
                        "se não existir, apague o ficheiro de bloqueio"
                    ) from None
                log.warning("bloqueio com mais de %s: removido", self._expira)
                self.caminho.unlink(missing_ok=True)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"pid={os.getpid()} desde={self._agora().isoformat()}\n")
            self._meu = True
            return self
        raise BloqueioOcupado("não consegui obter o bloqueio")

    def _caducou(self) -> bool:
        try:
            criado = datetime.fromtimestamp(self.caminho.stat().st_mtime, UTC)
        except FileNotFoundError:
            return True
        return self._agora() - criado > self._expira

    def __exit__(self, *args) -> None:
        if self._meu:
            self.caminho.unlink(missing_ok=True)
            self._meu = False
