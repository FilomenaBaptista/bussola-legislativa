"""Funções de extração por recurso (partidos, deputados, proposições, votações, despesas).

Cada função chama a API, grava o raw e devolve um `Resumo`. Não transforma dados.
Páginas já gravadas não são pedidas de novo, salvo com `Contexto.force`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import requests

from .client import ClienteCamara, ErroExtracao
from .raw import ArmazemRaw

log = logging.getLogger(__name__)

MAX_JANELA_DIAS = 31  # AGENTS.md: janelas de 7 -> 30 dias, nunca anos de histórico
ERROS_ITEM = (requests.RequestException, ErroExtracao)
PROGRESSO_A_CADA = 50


@dataclass
class Resumo:
    recurso: str
    paginas_gravadas: int = 0
    paginas_puladas: int = 0
    registos: int = 0
    falhas: list[str] = field(default_factory=list)
    # pedidos que a API responde com 404 de forma persistente (lacuna conhecida,
    # não é erro de rede): ficam registados, mas não contam como falha
    ausentes: list[str] = field(default_factory=list)

    @property
    def ficheiros(self) -> int:
        """Ficheiros raw que cobrem este pedido (novos + já existentes)."""
        return self.paginas_gravadas + self.paginas_puladas


@dataclass
class Contexto:
    cliente: ClienteCamara
    armazem: ArmazemRaw
    force: bool = False
    hoje: date = field(default_factory=date.today)


def validar_janela(inicio: date, fim: date) -> None:
    if inicio > fim:
        raise ValueError(f"--inicio ({inicio}) é posterior a --fim ({fim})")
    dias = (fim - inicio).days + 1
    if dias > MAX_JANELA_DIAS:
        raise ValueError(f"janela de {dias} dias excede o máximo de {MAX_JANELA_DIAS}")


def meses_referencia(fim: date, n: int) -> list[tuple[int, int]]:
    """Os `n` meses mais recentes até ao mês de `fim`, do mais antigo ao mais novo."""
    ano, mes = fim.year, fim.month
    meses = []
    for _ in range(n):
        meses.append((ano, mes))
        ano, mes = (ano, mes - 1) if mes > 1 else (ano - 1, 12)
    return meses[::-1]


def _extrair_lista(
    ctx: Contexto,
    resumo: Resumo,
    *,
    recurso: str,
    pasta: date,
    janela: str,
    caminho: str,
    parametros: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Pagina um endpoint, grava cada página nova e devolve todos os registos."""

    def destino(n: int):
        return ctx.armazem.caminho(recurso, pasta, janela, n)

    def cache(n: int):
        return None if ctx.force else ctx.armazem.ler_corpo(destino(n))

    itens: list[dict[str, Any]] = []
    for pag in ctx.cliente.paginar(caminho, parametros, cache=cache):
        if pag.do_cache:
            resumo.paginas_puladas += 1
        else:
            ctx.armazem.gravar(
                destino(pag.numero),
                recurso=recurso,
                url=pag.url,
                parametros=pag.parametros,
                pagina=pag.numero,
                corpo=pag.corpo,
            )
            resumo.paginas_gravadas += 1
        itens.extend(pag.corpo["dados"])
    resumo.registos += len(itens)
    return itens


def _extrair_um(
    ctx: Contexto,
    resumo: Resumo,
    *,
    recurso: str,
    pasta: date,
    janela: str,
    caminho: str,
) -> None:
    """Endpoint sem paginação (detalhe): um ficheiro `_p1`."""
    destino = ctx.armazem.caminho(recurso, pasta, janela, 1)
    if not ctx.force and ctx.armazem.ler_corpo(destino) is not None:
        resumo.paginas_puladas += 1
    else:
        resposta = ctx.cliente.get_json(caminho)
        ctx.armazem.gravar(
            destino,
            recurso=recurso,
            url=resposta.url,
            parametros={},
            pagina=1,
            corpo=resposta.corpo,
        )
        resumo.paginas_gravadas += 1
    resumo.registos += 1


def extrair_partidos(ctx: Contexto) -> tuple[Resumo, list[dict[str, Any]]]:
    resumo = Resumo("partidos")
    itens = _extrair_lista(
        ctx,
        resumo,
        recurso="partidos",
        pasta=ctx.hoje,
        janela="snapshot",
        caminho="/partidos",
    )
    return resumo, itens


def extrair_deputados(ctx: Contexto) -> tuple[Resumo, list[dict[str, Any]]]:
    resumo = Resumo("deputados")
    itens = _extrair_lista(
        ctx,
        resumo,
        recurso="deputados",
        pasta=ctx.hoje,
        janela="snapshot",
        caminho="/deputados",
    )
    return resumo, itens


def extrair_proposicoes(
    ctx: Contexto, inicio: date, fim: date, tipos: tuple[str, ...]
) -> Resumo:
    """Só os tipos pedidos, filtrados no servidor (`siglaTipo`). Fim inclusivo."""
    validar_janela(inicio, fim)
    resumo = Resumo("proposicoes")
    for tipo in tipos:
        try:
            _extrair_lista(
                ctx,
                resumo,
                recurso="proposicoes",
                pasta=inicio,
                janela=f"{tipo}_{inicio}_{fim}",
                caminho="/proposicoes",
                parametros={
                    "dataApresentacaoInicio": inicio.isoformat(),
                    "dataApresentacaoFim": fim.isoformat(),
                    "siglaTipo": tipo,
                    "ordem": "ASC",
                    "ordenarPor": "id",
                },
            )
        except ERROS_ITEM as erro:
            log.error("proposições %s falharam: %s", tipo, erro)
            resumo.falhas.append(f"{tipo}: {type(erro).__name__}")
    return resumo


def extrair_votacoes(
    ctx: Contexto, inicio: date, fim: date
) -> tuple[Resumo, list[str]]:
    """Lista de votações. `dataFim` da API é EXCLUSIVO: envia-se fim + 1 dia."""
    validar_janela(inicio, fim)
    resumo = Resumo("votacoes")
    itens = _extrair_lista(
        ctx,
        resumo,
        recurso="votacoes",
        pasta=inicio,
        janela=f"{inicio}_{fim}",
        caminho="/votacoes",
        parametros={
            "dataInicio": inicio.isoformat(),
            "dataFim": (fim + timedelta(days=1)).isoformat(),
        },
    )
    return resumo, [str(v["id"]) for v in itens]


def extrair_detalhes_votacoes(
    ctx: Contexto, ids: list[str], inicio: date, fim: date
) -> Resumo:
    """`/votacoes/{id}` por votação, para obter `proposicoesAfetadas` (N:N)."""
    resumo = Resumo("votacoes_detalhe")
    for i, vid in enumerate(ids, 1):
        try:
            _extrair_um(
                ctx,
                resumo,
                recurso="votacoes_detalhe",
                pasta=inicio,
                janela=f"{inicio}_{fim}_{vid}",
                caminho=f"/votacoes/{vid}",
            )
        except requests.HTTPError as erro:
            if erro.response is not None and erro.response.status_code == 404:
                resumo.ausentes.append(
                    vid
                )  # sem detalhe na API (ex.: mudança de regime)
            else:
                log.error("detalhe da votação %s falhou: %s", vid, erro)
                resumo.falhas.append(f"{vid}: HTTPError")
        except ERROS_ITEM as erro:
            log.error("detalhe da votação %s falhou: %s", vid, erro)
            resumo.falhas.append(f"{vid}: {type(erro).__name__}")
        if i % PROGRESSO_A_CADA == 0:
            log.info("detalhes de votações: %d/%d", i, len(ids))
    if resumo.ausentes:
        log.warning(
            "%d votações sem detalhe na API (404): %s",
            len(resumo.ausentes),
            ", ".join(resumo.ausentes),
        )
    return resumo


def extrair_despesas(
    ctx: Contexto,
    deputados_ids: list[int],
    fim: date,
    meses: int,
    limite: int | None = None,
) -> Resumo:
    """Despesas por deputado nos `meses` mais recentes até ao mês de `fim`.

    `limite` restringe aos primeiros N deputados (por id), para testes.
    """
    resumo = Resumo("despesas")
    ids = sorted(deputados_ids)[:limite] if limite else sorted(deputados_ids)
    for ano, mes in meses_referencia(fim, meses):
        for i, dep in enumerate(ids, 1):
            try:
                _extrair_lista(
                    ctx,
                    resumo,
                    recurso="despesas",
                    pasta=date(ano, mes, 1),
                    janela=f"{ano}-{mes:02d}_dep{dep}",
                    caminho=f"/deputados/{dep}/despesas",
                    parametros={"ano": ano, "mes": mes},
                )
            except ERROS_ITEM as erro:
                log.error(
                    "despesas %d-%02d do deputado %s falharam: %s", ano, mes, dep, erro
                )
                resumo.falhas.append(f"{dep} {ano}-{mes:02d}: {type(erro).__name__}")
            if i % PROGRESSO_A_CADA == 0:
                log.info("despesas %d-%02d: %d/%d deputados", ano, mes, i, len(ids))
    return resumo
