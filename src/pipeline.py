"""CLI e orquestração do pipeline. Sem lógica de negócio."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, timedelta

from src.config import Config, carregar_config
from src.extract import endpoints as ep
from src.extract.client import ClienteCamara
from src.extract.raw import ArmazemRaw
from src.logging_setup import configurar_logging

log = logging.getLogger("pipeline")

RECURSOS = ("partidos", "deputados", "proposicoes", "votacoes", "despesas")


def _data(texto: str) -> date:
    try:
        return date.fromisoformat(texto)
    except ValueError as erro:
        raise argparse.ArgumentTypeError(
            f"data inválida {texto!r} (use AAAA-MM-DD)"
        ) from erro


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.pipeline")
    sub = parser.add_subparsers(dest="comando", required=True)

    ext = sub.add_parser("extract", help="extrai da API da Câmara para data/raw/")
    ext.add_argument(
        "--inicio", type=_data, help="AAAA-MM-DD (por defeito: fim - JANELA_DIAS + 1)"
    )
    ext.add_argument("--fim", type=_data, help="AAAA-MM-DD (por defeito: hoje)")
    ext.add_argument("--force", action="store_true", help="refaz páginas já gravadas")
    ext.add_argument("--recursos", nargs="+", choices=RECURSOS, default=list(RECURSOS))
    ext.add_argument(
        "--deputados-limite",
        type=int,
        metavar="N",
        help="despesas só dos primeiros N deputados (teste antes de lançar todos)",
    )
    return parser


def _linha(resumo: ep.Resumo, armazem: ArmazemRaw) -> str:
    em_disco = len(list((armazem.base / resumo.recurso).rglob("*.json")))
    return (
        f"{resumo.recurso:<17} registos={resumo.registos:<6} "
        f"gravadas={resumo.paginas_gravadas:<5} puladas={resumo.paginas_puladas:<5} "
        f"ficheiros={resumo.ficheiros:<5} (em disco: {em_disco}) "
        f"falhas={len(resumo.falhas)} ausentes(404)={len(resumo.ausentes)}"
    )


def extrair(args: argparse.Namespace, cfg: Config) -> int:
    """Executa a extração. Devolve 0 se tudo correu bem, 1 se houve falhas."""
    fim = args.fim or date.today()
    inicio = args.inicio or fim - timedelta(days=cfg.janela_dias - 1)
    ep.validar_janela(inicio, fim)

    cliente = ClienteCamara(cfg.api_base, pausa_s=cfg.pausa_s)
    armazem = ArmazemRaw(cfg.raw_dir)
    ctx = ep.Contexto(cliente, armazem, force=args.force)
    if args.force:
        log.warning("--force: páginas já gravadas serão pedidas de novo e substituídas")
    log.info("extract %s -> %s | recursos: %s", inicio, fim, ", ".join(args.recursos))

    t0 = time.monotonic()
    resumos: list[ep.Resumo] = []
    deputados_ids: list[int] = []
    precisa_deputados = {"deputados", "despesas"} & set(args.recursos)

    def tentar(nome: str, funcao):
        """Uma falha num recurso não impede os restantes."""
        try:
            return funcao()
        except ep.ERROS_ITEM + (ValueError,) as erro:
            log.error("%s falhou: %s: %s", nome, type(erro).__name__, erro)
            falhado = ep.Resumo(nome)
            falhado.falhas.append(f"{type(erro).__name__}")
            resumos.append(falhado)
            return None

    if "partidos" in args.recursos:
        r = tentar("partidos", lambda: ep.extrair_partidos(ctx))
        if r:
            resumos.append(r[0])
    if precisa_deputados:
        r = tentar("deputados", lambda: ep.extrair_deputados(ctx))
        if r:
            resumos.append(r[0])
            deputados_ids = [d["id"] for d in r[1]]
    if "proposicoes" in args.recursos:
        r = tentar(
            "proposicoes",
            lambda: ep.extrair_proposicoes(ctx, inicio, fim, cfg.tipos_proposicao),
        )
        if r:
            resumos.append(r)
    if "votacoes" in args.recursos:
        r = tentar("votacoes", lambda: ep.extrair_votacoes(ctx, inicio, fim))
        if r:
            resumos.append(r[0])
            resumos.append(ep.extrair_detalhes_votacoes(ctx, r[1], inicio, fim))
    if "despesas" in args.recursos:
        if not deputados_ids:
            log.error("despesas ignoradas: sem lista de deputados")
        else:
            r = tentar(
                "despesas",
                lambda: ep.extrair_despesas(
                    ctx, deputados_ids, fim, cfg.meses_despesas, args.deputados_limite
                ),
            )
            if r:
                resumos.append(r)

    log.info("--- resumo da extração ---")
    for resumo in resumos:
        log.info(_linha(resumo, armazem))
    total_falhas = sum(len(r.falhas) for r in resumos)
    log.info(
        "pedidos HTTP=%d | páginas gravadas=%d | ficheiros do pedido=%d | falhas=%d | tempo=%.1fs",
        cliente.chamadas,
        sum(r.paginas_gravadas for r in resumos),
        sum(r.ficheiros for r in resumos),
        total_falhas,
        time.monotonic() - t0,
    )
    return 1 if total_falhas else 0


def main(argv: list[str] | None = None) -> int:
    args = construir_parser().parse_args(argv)
    cfg = carregar_config()
    configurar_logging(cfg.log_nivel, cfg.log_dir / "pipeline.log")
    try:
        if args.comando == "extract":
            return extrair(args, cfg)
    except ValueError as erro:
        log.error("%s", erro)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
