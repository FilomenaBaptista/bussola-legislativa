"""CLI e orquestração do pipeline. Sem lógica de negócio."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import UTC, date, datetime, timedelta

import numpy as np

from src.ai import classify as cls
from src.ai import embeddings as emb
from src.config import Config, carregar_config
from src.extract import endpoints as ep
from src.extract.client import ClienteCamara
from src.extract.raw import ArmazemRaw
from src.load import postgres as pg
from src.logging_setup import configurar_logging
from src.transform.executar import executar_transform

log = logging.getLogger("pipeline")

MAX_CARACTERES_EMENTA = 8000  # < 8191 tokens do modelo, com folga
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

    tra = sub.add_parser(
        "transform", help="normaliza e valida o raw -> data/processado/ + quarentena"
    )
    tra.add_argument(
        "--inicio", type=_data, help="AAAA-MM-DD (por defeito: fim - JANELA_DIAS + 1)"
    )
    tra.add_argument("--fim", type=_data, help="AAAA-MM-DD (por defeito: hoje)")
    tra.add_argument(
        "--sem-db",
        action="store_true",
        help="não regista as contagens em ingestao_log (não liga à base)",
    )

    sub.add_parser(
        "init-db", help="aplica sql/01..06 (idempotente: IF NOT EXISTS, sem DROP)"
    )
    et = sub.add_parser(
        "embed-temas",
        help="gera o embedding dos temas (só os novos ou com descrição alterada)",
    )
    et.add_argument(
        "--simular",
        action="store_true",
        help="mostra o que seria calculado, sem chamar a API nem gravar",
    )
    cl = sub.add_parser(
        "classify",
        help="classifica proposições por tema (por agora só o TESTE com --limite)",
    )
    cl.add_argument(
        "--limite",
        type=int,
        required=True,
        metavar="N",
        help="nº de proposições (teste de custo: mostra top-3 e custo, não grava)",
    )
    sub.add_parser("load", help="carrega data/processado/ e temas.yaml no Postgres")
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


def transformar(args: argparse.Namespace, cfg: Config) -> int:
    """Raw -> processado + quarentena; regista as contagens em ingestao_log."""
    fim = args.fim or date.today()
    inicio = args.inicio or fim - timedelta(days=cfg.janela_dias - 1)
    ep.validar_janela(inicio, fim)
    log.info("transform %s -> %s", inicio, fim)
    iniciado = datetime.now(UTC)
    resumos = executar_transform(cfg, inicio, fim)

    log.info("--- resumo da transformação ---")
    for r in resumos:
        log.info(
            "%-21s lidos=%-6d validos=%-6d quarentena=%-5d duplicados=%d",
            r.recurso,
            r.lidos,
            r.validos,
            r.quarentena,
            r.duplicados,
        )
    log.info("--- quarentena por motivo ---")
    if not any(r.motivos for r in resumos):
        log.info("(vazia)")
    for r in resumos:
        for motivo, n in sorted(r.motivos.items()):
            log.info("%-21s %-40s %d", r.recurso, motivo, n)

    if args.sem_db:
        log.info("--sem-db: ingestao_log não atualizado")
        return 0
    try:
        conn = pg.conectar(cfg.database_url)
    except pg.ErroLigacao as erro:
        log.warning("ingestao_log não atualizado: %s", erro)
        return 0
    try:
        for r in resumos:
            pg.registar_log(
                conn,
                etapa="transform",
                recurso=r.recurso,
                janela_inicio=inicio,
                janela_fim=fim,
                lidos=r.lidos,
                validos=r.validos,
                quarentena=r.quarentena,
                estado="ok",
                mensagem=json.dumps(
                    {"duplicados": r.duplicados, "motivos": r.motivos},
                    ensure_ascii=False,
                ),
                iniciado_em=iniciado,
            )
    except pg.psycopg2.Error as erro:
        log.warning("ingestao_log não atualizado: %s", pg._mensagem_erro(erro))
    finally:
        conn.close()
    return 0


def inicializar_db(cfg: Config) -> int:
    """Cria/atualiza o schema aplicando os ficheiros de `sql/` por ordem."""
    conn = pg.conectar(cfg.database_url)
    try:
        for nome in pg.aplicar_sql(conn, cfg.sql_dir):
            log.info("init-db: aplicado %s", nome)
    finally:
        conn.close()
    return 0


def embeber_temas(args: argparse.Namespace, cfg: Config) -> int:
    """Embedding de "{nome}: {descricao}" por tema; só recalcula se o hash mudar."""
    conn = pg.conectar(cfg.database_url)
    iniciado = datetime.now(UTC)
    try:
        plano = emb.planear_temas(pg.ler_temas_db(conn), cfg.modelo_embedding)
        log.info(
            "temas: %d a calcular, %d já com embedding atual (modelo %s)",
            len(plano.a_calcular),
            plano.mantidos,
            cfg.modelo_embedding,
        )
        for a in plano.a_calcular:
            log.info("  a calcular: %s (%d caracteres)", a.nome, len(a.texto))
        if args.simular or not plano.a_calcular:
            log.info(
                "%s: nenhuma chamada à API",
                "--simular" if args.simular else "nada a fazer",
            )
            return 0
        cliente = emb.ClienteEmbeddings(cfg.openai_api_key, cfg.modelo_embedding)
        prontos, tokens = emb.calcular_temas(plano, cliente)
        pg.gravar_embeddings_temas(
            conn, [(a.id, emb.vetor_para_pgvector(a.vetor), a.hash) for a in prontos]
        )
        custo = emb.custo_usd(tokens, cfg.preco_embedding_usd_milhao)
        log.info(
            "embeddings gravados: %d temas | tokens=%d | preço usado=US$ %.4f/1M | custo=US$ %.6f",
            len(prontos),
            tokens,
            cfg.preco_embedding_usd_milhao,
            custo,
        )
        pg.registar_log(
            conn,
            etapa="classify",
            recurso="temas_embedding",
            janela_inicio=None,
            janela_fim=None,
            lidos=len(plano.a_calcular) + plano.mantidos,
            validos=len(prontos),
            quarentena=0,
            custo_usd=round(custo, 6),
            estado="ok",
            mensagem=json.dumps(
                {
                    "modelo": cfg.modelo_embedding,
                    "tokens": tokens,
                    "preco_usd_por_milhao": cfg.preco_embedding_usd_milhao,
                    "mantidos": plano.mantidos,
                }
            ),
            iniciado_em=iniciado,
        )
    finally:
        conn.close()
    return 0


def classificar_teste(args: argparse.Namespace, cfg: Config) -> int:
    """TESTE de custo (AGENTS.md regra 4): embebe N ementas, mostra tokens, custo e o
    top-3 de temas por ementa. Não grava nada em proposicoes."""
    if args.limite < 1:
        raise ValueError("--limite tem de ser >= 1")
    conn = pg.conectar(cfg.database_url)
    iniciado = datetime.now(UTC)
    try:
        temas = pg.ler_embeddings_temas(conn)
        props = pg.ler_proposicoes_pendentes(conn, args.limite)
        if not props:
            log.info("sem proposições pendentes (tema_id nulo)")
            return 0
        textos = [
            emb.normalizar_texto(p["ementa"])[:MAX_CARACTERES_EMENTA] for p in props
        ]
        cliente = emb.ClienteEmbeddings(cfg.openai_api_key, cfg.modelo_embedding)
        lote = cliente.gerar(textos)
        sim = cls.similaridades(
            np.array(lote.vetores), np.array([t["vetor"] for t in temas])
        )
        idx, scores = cls.top_k(sim, 3)
        log.info("--- TESTE com %d ementas (nada é gravado) ---", len(props))
        for i, p in enumerate(props):
            tops = " | ".join(
                f"{temas[j]['nome']} {s:.3f}"
                for j, s in zip(idx[i], scores[i], strict=True)
            )
            log.info(
                "[%s %s] %s",
                p["sigla_tipo"],
                p["id"],
                p["ementa"][:120].replace("\n", " "),
            )
            log.info("      top-3: %s", tops)
        custo = emb.custo_usd(lote.tokens, cfg.preco_embedding_usd_milhao)
        log.info(
            "tokens=%d (%.1f por ementa) | preço=US$ %.4f/1M | custo do teste=US$ %.6f",
            lote.tokens,
            lote.tokens / len(props),
            cfg.preco_embedding_usd_milhao,
            custo,
        )
        pg.registar_log(
            conn,
            etapa="classify",
            recurso="proposicoes_teste",
            janela_inicio=None,
            janela_fim=None,
            lidos=len(props),
            validos=len(props),
            quarentena=0,
            custo_usd=round(custo, 6),
            estado="ok",
            mensagem=json.dumps(
                {
                    "modelo": cfg.modelo_embedding,
                    "tokens": lote.tokens,
                    "gravado": False,
                }
            ),
            iniciado_em=iniciado,
        )
    finally:
        conn.close()
    return 0


def carregar(cfg: Config) -> int:
    """Carrega o processado no Postgres (upsert) e mostra as contagens por tabela."""
    conn = pg.conectar(cfg.database_url)
    iniciado = datetime.now(UTC)
    try:
        log.info("load: ligado ao Postgres")
        log.info("--- carga ---")
        for r in pg.carregar_tudo(conn, cfg.processado_dir, cfg.temas_yaml):
            log.info(
                "%-21s enviadas=%-6d inseridas=%-6d atualizadas=%-6d inalteradas=%d",
                r.tabela,
                r.enviadas,
                r.inseridas,
                r.atualizadas,
                r.inalteradas,
            )
            pg.registar_log(
                conn,
                etapa="load",
                recurso=r.tabela,
                janela_inicio=None,
                janela_fim=None,
                lidos=r.enviadas,
                validos=r.inseridas + r.atualizadas,
                quarentena=0,
                estado="ok",
                mensagem=json.dumps(
                    {
                        "inseridas": r.inseridas,
                        "atualizadas": r.atualizadas,
                        "inalteradas": r.inalteradas,
                    }
                ),
                iniciado_em=iniciado,
            )
        log.info("--- contagens por tabela ---")
        for tabela, n in pg.contagens(conn).items():
            log.info("%-21s %d", tabela, n)
    finally:
        conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = construir_parser().parse_args(argv)
    cfg = carregar_config()
    configurar_logging(cfg.log_nivel, cfg.log_dir / "pipeline.log")
    try:
        if args.comando == "extract":
            return extrair(args, cfg)
        if args.comando == "transform":
            return transformar(args, cfg)
        if args.comando == "init-db":
            return inicializar_db(cfg)
        if args.comando == "embed-temas":
            return embeber_temas(args, cfg)
        if args.comando == "classify":
            return classificar_teste(args, cfg)
        if args.comando == "load":
            return carregar(cfg)
    except (
        ValueError,
        FileNotFoundError,
        pg.ErroLigacao,
        pg.ErroCarga,
        emb.ErroEmbeddings,
    ) as erro:
        log.error("%s", erro)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
