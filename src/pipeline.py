"""CLI e orquestração do pipeline. Sem lógica de negócio."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np

from src import incremental as inc
from src.ai import avaliacao as av
from src.ai import classify as cls
from src.ai import embeddings as emb
from src.config import RAIZ, Config, carregar_config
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
        "init-db",
        help="aplica sql/*.sql por ordem (idempotente: IF NOT EXISTS, sem DROP)",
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
        "classify", help="classifica proposições por tema (embeddings + cosseno)"
    )
    modo = cl.add_mutually_exclusive_group(required=True)
    modo.add_argument(
        "--limite",
        type=int,
        metavar="N",
        help="TESTE de custo com N ementas: mostra top-3 e custo, não grava",
    )
    modo.add_argument(
        "--tudo",
        action="store_true",
        help="classifica e grava todas as sem tema (sem limiar), em lotes",
    )
    modo.add_argument(
        "--relatorio",
        action="store_true",
        help="mostra percentis, tema x tipo e sanity check (só leitura, sem API)",
    )
    cl.add_argument(
        "--lote", type=int, default=100, help="ementas por chamada (por defeito 100)"
    )

    sub.add_parser(
        "reclassify",
        help="recalcula tema/score/margem com os embeddings gravados (sem API, sem custo)",
    )

    av_ = sub.add_parser("avaliar", help="acurácia v1 vs v2 na amostra rotulada")
    av_.add_argument(
        "--rotulada",
        type=Path,
        nargs="+",
        default=[RAIZ / "docs/avaliacao/amostra_v1_rotulada.csv"],
        help="uma ou mais amostras rotuladas (mais de uma => também o combinado não-PDL)",
    )
    av_.add_argument(
        "--v1", type=Path, default=RAIZ / "data/avaliacao/v1_previsoes.csv"
    )

    am = sub.add_parser(
        "amostra", help="amostra estratificada para avaliação manual (CSV)"
    )
    am.add_argument("--nao-pdl", type=int, default=40)
    am.add_argument("--pdl", type=int, default=10)
    am.add_argument("--seed", type=int, default=av.SEED_PADRAO)
    am.add_argument(
        "--excluir",
        type=Path,
        nargs="+",
        default=[],
        metavar="CSV",
        help="CSVs de amostras anteriores: os seus ids não se repetem",
    )
    am.add_argument(
        "--saida",
        type=Path,
        default=None,
        help="por defeito data/avaliacao/amostra.csv",
    )
    am.add_argument(
        "--sobrescrever", action="store_true", help="substitui um CSV existente"
    )
    sub.add_parser("load", help="carrega data/processado/ e temas.yaml no Postgres")

    run = sub.add_parser(
        "run", help="rotina diária: extract, transform, load e classify (idempotente)"
    )
    run.add_argument(
        "--incremental",
        action="store_true",
        required=True,
        help="janela = última carga (ingestao_log) - 2 dias até hoje (máx. 31); 1.ª vez: 7 dias",
    )
    run.add_argument(
        "--despesas",
        action="store_true",
        help="inclui as despesas (por defeito só no dia 1 do mês)",
    )

    ma = sub.add_parser(
        "marcar-alertadas", help="preenche alertado_em nas proposições já alertadas"
    )
    ma.add_argument("--ids", type=int, nargs="+", required=True, metavar="ID")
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
    return _extrair(args, cfg)[0]


def _extrair(args: argparse.Namespace, cfg: Config) -> tuple[int, list[ep.Resumo]]:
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
    return (1 if total_falhas else 0), resumos


def transformar(args: argparse.Namespace, cfg: Config) -> int:
    """Raw -> processado + quarentena; regista as contagens em ingestao_log."""
    fim = args.fim or date.today()
    inicio = args.inicio or fim - timedelta(days=cfg.janela_dias - 1)
    _transformar(inicio, fim, cfg, args.sem_db)
    return 0


def _transformar(inicio: date, fim: date, cfg: Config, sem_db: bool) -> list:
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

    if sem_db:
        log.info("--sem-db: ingestao_log não atualizado")
        return resumos
    try:
        conn = pg.conectar(cfg.database_url)
    except pg.ErroLigacao as erro:
        log.warning("ingestao_log não atualizado: %s", erro)
        return resumos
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
    return resumos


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
        cliente = emb.ClienteEmbeddings(cfg.openai_api_key, cfg.modelo_embedding)
        vetores, tokens = emb.embeber_pendentes(props, cliente, MAX_CARACTERES_EMENTA)
        sim = cls.similaridades(
            np.array(vetores), np.array([t["vetor"] for t in temas])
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
        custo = emb.custo_usd(tokens, cfg.preco_embedding_usd_milhao)
        log.info(
            "tokens=%d (%.1f por ementa) | preço=US$ %.4f/1M | custo do teste=US$ %.6f",
            tokens,
            tokens / len(props),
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
                {"modelo": cfg.modelo_embedding, "tokens": tokens, "gravado": False}
            ),
            iniciado_em=iniciado,
        )
    finally:
        conn.close()
    return 0


def classificar_tudo(args: argparse.Namespace, cfg: Config) -> int:
    classificar_pendentes(args.lote, cfg)
    return 0


def classificar_pendentes(lote: int, cfg: Config) -> dict:
    """Classifica todas as proposições sem tema, em lotes. SEM limiar: grava sempre o
    tema de maior score (e a margem para o 2.º). Retomável: só vê `tema_id IS NULL`.
    Devolve {classificadas, tokens, custo_usd}."""
    if lote < 1:
        raise ValueError("--lote tem de ser >= 1")
    lig = pg.LigacaoResiliente(cfg.database_url)
    iniciado = datetime.now(UTC)
    total = tokens_total = embebidas = 0
    try:
        temas = lig.chamar(pg.ler_embeddings_temas)
        matriz_temas = np.array([t["vetor"] for t in temas])
        cliente = (
            None  # só se cria (e só então exige a chave) quando há ementas a embeber
        )
        n_lote = 0
        while True:
            props = lig.chamar(pg.ler_proposicoes_pendentes, lote, por_id=True)
            if not props:
                break
            n_lote += 1
            if cliente is None and any(p["embedding"] is None for p in props):
                cliente = emb.ClienteEmbeddings(
                    cfg.openai_api_key, cfg.modelo_embedding
                )
            vetores, tokens = emb.embeber_pendentes(
                props, cliente, MAX_CARACTERES_EMENTA
            )
            reaproveitados = sum(1 for p in props if p["embedding"] is not None)
            tema_idx, scores, margens = cls.classificar_com_margem(
                np.array(vetores), matriz_temas
            )
            linhas = [
                (
                    p["id"],
                    temas[int(t)]["id"],
                    float(s),
                    float(m),
                    cls.nivel_confianca(
                        float(m), cfg.confianca_alta_margem, cfg.confianca_media_margem
                    ),
                    emb.vetor_para_pgvector(v),
                    cfg.modelo_embedding,
                )
                for p, t, s, m, v in zip(
                    props, tema_idx, scores, margens, vetores, strict=True
                )
            ]
            reconexoes = lig.reconexoes
            gravadas = lig.chamar(pg.gravar_classificacoes, linhas)
            if gravadas != len(props):
                if lig.reconexoes == reconexoes:
                    raise pg.ErroCarga(
                        f"lote {n_lote}: gravei {gravadas} de {len(props)} (parei, nada forçado)"
                    )
                # a 1.ª tentativa pode ter chegado à base antes de a ligação cair: as
                # linhas em falta (se as houver) continuam sem tema e entram no próximo lote
                log.warning(
                    "lote %d: %d de %d gravadas após reconexão",
                    n_lote,
                    gravadas,
                    len(props),
                )
            total += gravadas
            tokens_total += tokens
            embebidas += len(props) - reaproveitados
            log.info(
                "lote %d: %d classificadas (%d embebidas agora, %d reaproveitadas) | tokens=%d",
                n_lote,
                gravadas,
                len(props) - reaproveitados,
                reaproveitados,
                tokens,
            )
        custo = emb.custo_usd(tokens_total, cfg.preco_embedding_usd_milhao)
        log.info(
            "classificadas=%d em %d lotes | tokens=%d | preço=US$ %.4f/1M | custo=US$ %.6f",
            total,
            n_lote,
            tokens_total,
            cfg.preco_embedding_usd_milhao,
            custo,
        )
        lig.chamar(
            pg.registar_log,
            etapa="classify",
            recurso="proposicoes",
            janela_inicio=None,
            janela_fim=None,
            lidos=total,
            validos=total,
            quarentena=0,
            custo_usd=round(custo, 6),
            estado="ok",
            mensagem=json.dumps(
                {
                    "modelo": cfg.modelo_embedding,
                    "tokens": tokens_total,
                    "lotes": n_lote,
                    "embebidas": embebidas,
                    "limiar": None,
                    "reconexoes": lig.reconexoes,
                }
            ),
            iniciado_em=iniciado,
        )
    finally:
        lig.fechar()
    return {"classificadas": total, "tokens": tokens_total, "custo_usd": custo}


def _imprimir_confianca(linhas: list[dict], cfg: Config) -> None:
    """Distribuição por nível de confiança, e por confiança x tipo (PDL / não-PDL)."""
    log.info(
        "--- confiança (alta: margem >= %.2f | media: %.2f a %.2f | baixa: < %.2f) ---",
        cfg.confianca_alta_margem,
        cfg.confianca_media_margem,
        cfg.confianca_alta_margem,
        cfg.confianca_media_margem,
    )
    total = len(linhas) or 1
    cont = Counter(x["confianca"] for x in linhas)
    for nivel in (*cls.NIVEIS, None):
        if nivel is None and not cont[None]:
            continue
        log.info(
            "%-8s %4d  (%.1f%%)",
            nivel or "sem nível",
            cont[nivel],
            100 * cont[nivel] / total,
        )
    log.info("%-8s %6s %9s %7s", "nível", "PDL", "não-PDL", "total")
    for nivel in cls.NIVEIS:
        pdl = sum(
            1 for x in linhas if x["confianca"] == nivel and x["sigla_tipo"] == "PDL"
        )
        npdl = sum(
            1 for x in linhas if x["confianca"] == nivel and x["sigla_tipo"] != "PDL"
        )
        log.info("%-8s %6d %9d %7d", nivel, pdl, npdl, pdl + npdl)
    n_pdl = sum(1 for x in linhas if x["sigla_tipo"] == "PDL")
    log.info("%-8s %6d %9d %7d", "TOTAL", n_pdl, len(linhas) - n_pdl, len(linhas))


def reclassificar_tudo(cfg: Config) -> int:
    """Recalcula tema, score e margem a partir dos embeddings já gravados (temas e
    proposições). Não cria cliente da OpenAI: zero chamadas, zero custo."""
    lig = pg.LigacaoResiliente(cfg.database_url)
    iniciado = datetime.now(UTC)
    try:
        plano = emb.planear_temas(lig.chamar(pg.ler_temas_db), cfg.modelo_embedding)
        if plano.a_calcular:
            nomes = ", ".join(a.nome for a in plano.a_calcular)
            raise ValueError(
                f"embeddings de temas desatualizados ({nomes}): corra `load` e `embed-temas`"
            )
        temas = lig.chamar(pg.ler_embeddings_temas)
        nomes_tema = {t["id"]: t["nome"] for t in temas}
        props = lig.chamar(pg.ler_embeddings_proposicoes)
        antigo = {p["id"]: p["tema_id"] for p in props}
        mudancas = cls.reclassificar(
            props,
            [t["id"] for t in temas],
            np.array([t["vetor"] for t in temas]),
            cfg.confianca_alta_margem,
            cfg.confianca_media_margem,
        )
        gravadas = 0
        for i in range(0, len(mudancas), 500):
            gravadas += lig.chamar(pg.atualizar_classificacoes, mudancas[i : i + 500])
        trocas = Counter(
            (nomes_tema[antigo[i]], nomes_tema[t])
            for i, t, _, _, _ in mudancas
            if antigo[i] != t
        )
        log.info(
            "reclassify: %d proposições | %d atualizadas | %d mudaram de tema | 0 chamadas à API",
            len(props),
            gravadas,
            sum(trocas.values()),
        )
        for (de, para), n in trocas.most_common(12):
            log.info("  %3d  %s -> %s", n, de, para)
        _imprimir_confianca(lig.chamar(pg.ler_classificadas), cfg)
        lig.chamar(
            pg.registar_log,
            etapa="classify",
            recurso="reclassificacao",
            janela_inicio=None,
            janela_fim=None,
            lidos=len(props),
            validos=gravadas,
            quarentena=0,
            custo_usd=0,
            estado="ok",
            mensagem=json.dumps(
                {
                    "mudaram_de_tema": sum(trocas.values()),
                    "chamadas_api": 0,
                    "limiar": None,
                }
            ),
            iniciado_em=iniciado,
        )
    finally:
        lig.fechar()
    return 0


def _fmt_acc(par: tuple[int, int]) -> str:
    return (
        f"{par[0]:>2}/{par[1]:<2} = {100 * par[0] / par[1]:5.1f}%"
        if par[1]
        else "   -        "
    )


def _imprimir_avaliacao(r: dict, titulo: str, n: int, detalhe: bool) -> None:
    log.info("=== %s (n=%d) ===", titulo, n)
    for nome, d in r["tabela"].items():
        log.info("%-8s v1 %s | v2 %s", nome, _fmt_acc(d["v1"]), _fmt_acc(d["v2"]))
    for nome, linhas in r["faixas"].items():
        log.info("por faixa de margem (%s; margem da própria versão):", nome)
        for ln in linhas:
            lo, hi = ln["faixa"]
            rotulo = f">= {lo:.2f}" if hi == float("inf") else f"{lo:.2f} a {hi:.2f}"
            log.info(
                "  margem %-11s v1 %s | v2 %s",
                rotulo,
                _fmt_acc(ln["v1"]),
                _fmt_acc(ln["v2"]),
            )
    sd = r["saldo"]
    log.info(
        "mudaram de tema: %d | errado->certo %d | certo->errado %d | errado->outro errado %d "
        "| saldo líquido %+d",
        len(r["mudaram"]),
        sd["errado_para_certo"],
        sd["certo_para_errado"],
        sd["errado_para_outro_errado"],
        sd["errado_para_certo"] - sd["certo_para_errado"],
    )
    if not detalhe:
        return
    for x in r["mudaram"]:
        antes = "certo" if x["v1"]["tema"] == x["correto"] else "errado"
        depois = "certo" if x["v2"]["tema"] == x["correto"] else "errado"
        log.info(
            "  mudou [%s %s] v1 %s (%s) -> v2 %s (%s) | correto: %s",
            x["sigla_tipo"],
            x["id"],
            x["v1"]["tema"],
            antes,
            x["v2"]["tema"],
            depois,
            x["correto"],
        )
    log.info("erros da v2 (%d):", len(r["erros"]))
    for x in r["erros"]:
        log.info(
            "  [%s %s] margem %.3f | previsto: %s | correto: %s",
            x["sigla_tipo"],
            x["id"],
            x["v2"]["margem"],
            x["v2"]["tema"],
            x["correto"],
        )
        log.info("      ementa: %s", x["ementa"].replace(chr(10), " "))
        if x["nota"]:
            log.info("      nota: %s", x["nota"])


def avaliar_versoes(args: argparse.Namespace, cfg: Config) -> int:
    """Compara as previsões v1 (CSV guardado) com as v2 (base atual) nas amostras rotuladas.
    Com mais de uma amostra, mostra também o combinado dos não-PDL."""
    temas_validos = {t["nome"] for t in pg.ler_temas(cfg.temas_yaml)}
    v1 = av.ler_previsoes(args.v1)
    conn = pg.conectar(cfg.database_url)
    try:
        v2 = {
            x["id"]: {"tema": x["tema"], "score": x["score"], "margem": x["margem"]}
            for x in pg.ler_classificadas(conn)
        }
    finally:
        conn.close()
    todas: list[dict] = []
    for caminho in args.rotulada:
        rotuladas = av.ler_rotulada(caminho, temas_validos)
        todas += rotuladas
        _imprimir_avaliacao(
            av.comparar(rotuladas, v1, v2), Path(caminho).name, len(rotuladas), True
        )
    if len(args.rotulada) > 1:
        ids = [x["id"] for x in todas]
        if len(ids) != len(set(ids)):
            raise ValueError(
                "há ids repetidos entre as amostras: o combinado seria enviesado"
            )
        nao_pdl = [x for x in todas if x["sigla_tipo"] != "PDL"]
        _imprimir_avaliacao(
            av.comparar(nao_pdl, v1, v2), "COMBINADO não-PDL", len(nao_pdl), False
        )
    return 0


def _tabela_percentis(titulo: str, valores: list[float]) -> None:
    p = cls.percentis(valores)
    if not p:
        log.info("%-22s (sem dados)", titulo)
        return
    log.info(
        "%-22s n=%-4d %s",
        titulo,
        len(valores),
        "  ".join(f"p{k}={v:.3f}" for k, v in p.items()),
    )


def relatorio_classificacao(cfg: Config) -> int:
    """Distribuição de scores e margens, proposições por tema e por tipo (só leitura)."""
    conn = pg.conectar(cfg.database_url)
    try:
        linhas = pg.ler_classificadas(conn)
        pendentes = len(pg.ler_proposicoes_pendentes(conn, 10**6, por_id=True))
    finally:
        conn.close()
    log.info("classificadas=%d | pendentes=%d", len(linhas), pendentes)
    grupos = {
        "todas": linhas,
        "PDL": [x for x in linhas if x["sigla_tipo"] == "PDL"],
        "não-PDL": [x for x in linhas if x["sigla_tipo"] != "PDL"],
    }
    log.info("--- percentis do score (cosseno do tema escolhido) ---")
    for nome, g in grupos.items():
        _tabela_percentis(nome, [x["score"] for x in g])
    log.info("--- percentis da margem (1.º - 2.º tema) ---")
    for nome, g in grupos.items():
        _tabela_percentis(nome, [x["margem"] for x in g])

    tipos = ["PDL", "PL", "PLP", "MPV", "PEC"]
    cont: dict[str, Counter] = {}
    for x in linhas:
        cont.setdefault(x["tema"], Counter())[x["sigla_tipo"]] += 1
    log.info("--- proposições por tema e por tipo ---")
    log.info("%-36s %s  total", "tema", " ".join(f"{t:>4}" for t in tipos))
    for tema, c in sorted(cont.items(), key=lambda kv: -sum(kv[1].values())):
        log.info(
            "%-36s %s  %5d",
            tema,
            " ".join(f"{c[t]:>4}" for t in tipos),
            sum(c.values()),
        )
    log.info(
        "%-36s %s  %5d",
        "TOTAL",
        " ".join(f"{sum(c[t] for c in cont.values()):>4}" for t in tipos),
        len(linhas),
    )

    _imprimir_confianca(linhas, cfg)
    radio = [
        x
        for x in linhas
        if x["sigla_tipo"] == "PDL" and x["ementa"].startswith("Aprova o ato que")
    ]
    por_tema = Counter(x["tema"] for x in radio)
    log.info(
        "--- sanity: %d PDL 'Aprova o ato que…' (radiodifusão) por tema ---", len(radio)
    )
    for tema, n in por_tema.most_common():
        log.info("%-36s %4d (%.1f%%)", tema, n, 100 * n / len(radio) if radio else 0)
    return 0


def gerar_amostra(args: argparse.Namespace, cfg: Config) -> int:
    """Amostra estratificada (seed fixa) para avaliação manual: data/avaliacao/amostra.csv."""
    conn = pg.conectar(cfg.database_url)
    try:
        linhas = pg.ler_classificadas(conn)
    finally:
        conn.close()
    excluidos = av.ids_de_csv(args.excluir)
    amostra = av.amostrar(linhas, args.nao_pdl, args.pdl, args.seed, excluidos)
    destino = av.gravar_csv(
        args.saida or cfg.avaliacao_dir / "amostra.csv", amostra, args.sobrescrever
    )
    por_tipo = Counter(x["sigla_tipo"] for x in amostra)
    log.info(
        "amostra de %d (seed=%d) gravada em %s | por tipo: %s",
        len(amostra),
        args.seed,
        destino,
        dict(por_tipo),
    )
    log.info("preencha a coluna tema_correto (use os nomes exatos dos temas)")
    return 0


def carregar(cfg: Config) -> int:
    _carregar(cfg)
    return 0


def _carregar(cfg: Config) -> list:
    """Carrega o processado no Postgres (upsert) e mostra as contagens por tabela."""
    resultados = []
    conn = pg.conectar(cfg.database_url)
    iniciado = datetime.now(UTC)
    try:
        log.info("load: ligado ao Postgres")
        log.info("--- carga ---")
        for r in pg.carregar_tudo(conn, cfg.processado_dir, cfg.temas_yaml):
            resultados.append(r)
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
    return resultados


ERROS_ETAPA = (
    pg.psycopg2.Error,
    ValueError,
    FileNotFoundError,
    pg.ErroLigacao,
    pg.ErroCarga,
    emb.ErroEmbeddings,
)
SAIDA_BLOQUEADO = 3


def _texto_erro(erro: Exception) -> str:
    """Mensagem sem segredos (nunca str() de um erro do psycopg2: pode ter o host)."""
    if isinstance(erro, pg.psycopg2.Error):
        return pg._mensagem_erro(erro)
    return str(erro)


def _guardar_log(cfg: Config, **campos) -> None:
    """Uma linha em ingestao_log; se a base não responder, só avisa."""
    try:
        conn = pg.conectar(cfg.database_url)
        try:
            pg.registar_log(conn, **campos)
        finally:
            conn.close()
    except (pg.ErroLigacao, pg.psycopg2.Error) as erro:
        log.warning("ingestao_log não atualizado: %s", _texto_erro(erro))


def rotina_incremental(args: argparse.Namespace, cfg: Config) -> int:
    """Um só processo de cada vez (bloqueio por ficheiro)."""
    bloqueio = inc.Bloqueio(cfg.processado_dir.parent / "run.lock")
    try:
        with bloqueio:
            return _rotina(args, cfg)
    except inc.BloqueioOcupado as erro:
        log.error("%s", erro)
        return SAIDA_BLOQUEADO


def _rotina(args: argparse.Namespace, cfg: Config) -> int:
    """extract -> transform -> load -> classify. Pára na primeira etapa que falha, para
    que a última carga (e logo a próxima janela) não avance sobre dados incompletos."""
    t0 = time.monotonic()
    hoje = inc.hoje_brasilia()
    conn = pg.conectar(cfg.database_url)
    try:
        ultima = pg.ultima_carga(conn)
    finally:
        conn.close()
    inicio, fim = inc.calcular_janela(ultima, hoje)
    ep.validar_janela(inicio, fim)
    com_despesas = inc.extrair_despesas_hoje(hoje, cfg.meses_despesas, args.despesas)
    recursos = ["partidos", "deputados", "proposicoes", "votacoes"]
    if com_despesas:
        recursos.append("despesas")
    log.info(
        "run --incremental: janela %s -> %s (última carga: %s) | recursos: %s",
        inicio,
        fim,
        ultima or "nenhuma, 1.ª execução",
        ", ".join(recursos),
    )

    def falhou(etapa: str, iniciado: datetime, mensagem: str) -> int:
        log.error("etapa %s falhou: %s", etapa, mensagem)
        _guardar_log(
            cfg,
            etapa=etapa,
            recurso="incremental",
            janela_inicio=inicio,
            janela_fim=fim,
            lidos=None,
            validos=None,
            quarentena=None,
            estado="erro",
            mensagem=mensagem[:500],
            iniciado_em=iniciado,
        )
        return 2

    # --- extract
    iniciado = datetime.now(UTC)
    ns = argparse.Namespace(
        inicio=inicio, fim=fim, force=False, recursos=recursos, deputados_limite=None
    )
    try:
        codigo, resumos = _extrair(ns, cfg)
    except ERROS_ETAPA as erro:
        return falhou("extract", iniciado, _texto_erro(erro))
    registos = sum(r.registos for r in resumos)
    falhas = sum(len(r.falhas) for r in resumos)
    _guardar_log(
        cfg,
        etapa="extract",
        recurso="incremental",
        janela_inicio=inicio,
        janela_fim=fim,
        lidos=registos,
        validos=registos if not falhas else None,
        quarentena=0,
        estado="ok" if not falhas else "erro",
        mensagem=json.dumps(
            {"recursos": recursos, "falhas": falhas}, ensure_ascii=False
        ),
        iniciado_em=iniciado,
    )
    if codigo:
        log.error("extract com %d falha(s): paro antes de transformar/carregar", falhas)
        return 1

    # --- transform
    iniciado = datetime.now(UTC)
    try:
        transformados = _transformar(inicio, fim, cfg, sem_db=False)
    except ERROS_ETAPA as erro:
        return falhou("transform", iniciado, _texto_erro(erro))

    # --- load
    iniciado = datetime.now(UTC)
    try:
        carregados = _carregar(cfg)
    except ERROS_ETAPA as erro:
        return falhou("load", iniciado, _texto_erro(erro))

    # --- classify (só as sem tema; embeddings já gravados nunca se repetem)
    iniciado = datetime.now(UTC)
    try:
        classif = classificar_pendentes(100, cfg)
    except ERROS_ETAPA as erro:
        return falhou("classify", iniciado, _texto_erro(erro))

    pendentes = None
    try:
        conn = pg.conectar(cfg.database_url)
        try:
            pendentes = pg.contar_alertas_pendentes(conn)
        finally:
            conn.close()
    except (pg.ErroLigacao, pg.psycopg2.Error) as erro:
        log.warning("alertas pendentes não consultados: %s", _texto_erro(erro))
    log.info(
        "RESUMO run: janela %s a %s | lidos=%d | novos=%d | atualizados=%d | "
        "classificados=%d | custo=US$ %.6f | alertas pendentes=%s | %.0fs",
        inicio,
        fim,
        sum(r.lidos for r in transformados),
        sum(r.inseridas for r in carregados),
        sum(r.atualizadas for r in carregados),
        classif["classificadas"],
        classif["custo_usd"],
        "?" if pendentes is None else pendentes,
        time.monotonic() - t0,
    )
    return 0


def marcar_alertadas(args: argparse.Namespace, cfg: Config) -> int:
    conn = pg.conectar(cfg.database_url)
    try:
        marcadas = pg.marcar_alertadas(conn, args.ids)
    finally:
        conn.close()
    ja = sorted(set(args.ids) - set(marcadas))
    log.info("marcadas como alertadas: %d %s", len(marcadas), marcadas)
    if ja:
        log.info("sem alteração (já alertadas ou inexistentes): %s", ja)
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
            if args.tudo:
                return classificar_tudo(args, cfg)
            if args.relatorio:
                return relatorio_classificacao(cfg)
            return classificar_teste(args, cfg)
        if args.comando == "reclassify":
            return reclassificar_tudo(cfg)
        if args.comando == "avaliar":
            return avaliar_versoes(args, cfg)
        if args.comando == "amostra":
            return gerar_amostra(args, cfg)
        if args.comando == "load":
            return carregar(cfg)
        if args.comando == "run":
            return rotina_incremental(args, cfg)
        if args.comando == "marcar-alertadas":
            return marcar_alertadas(args, cfg)
    except pg.psycopg2.Error as erro:
        log.error(
            "erro na base: %s", pg._mensagem_erro(erro)
        )  # nunca str(erro): pode ter o host
        return 2
    except (
        ValueError,
        FileNotFoundError,
        FileExistsError,
        pg.ErroLigacao,
        pg.ErroCarga,
        emb.ErroEmbeddings,
    ) as erro:
        log.error("%s", erro)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
