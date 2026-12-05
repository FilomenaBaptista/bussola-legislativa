"""Ligação ao Postgres (psycopg2) e upserts idempotentes.

`INSERT ... ON CONFLICT DO UPDATE` em lotes, com uma transação por lote. O
UPDATE só corre quando alguma coluna mudou (`IS DISTINCT FROM`): re-executar a
carga sobre os mesmos dados não altera nenhuma linha. Nomes de tabelas e
colunas vêm das constantes deste módulo (via `psycopg2.sql.Identifier`) e os
valores vão sempre como parâmetros — nunca concatenados.

A `DATABASE_URL` é um segredo: nunca é registada nem aparece em mensagens de erro.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import psycopg2
import yaml
from psycopg2.extras import execute_values

log = logging.getLogger(__name__)

TAMANHO_LOTE = 500
_RE_IDENT = re.compile(r"^[a-z][a-z0-9_]*$")


class ErroLigacao(RuntimeError):
    """Falha ao ligar à base (mensagem sem host, utilizador nem palavra-passe)."""


class ErroCarga(RuntimeError):
    """Falha num lote; o lote foi revertido (rollback)."""


@dataclass(frozen=True)
class Tabela:
    nome: str
    colunas: tuple[str, ...]
    conflito: tuple[str, ...]
    # colunas atualizadas em conflito; vazio => DO NOTHING
    atualizar: tuple[str, ...] = ()
    com_atualizado_em: bool = False


TABELAS: dict[str, Tabela] = {
    t.nome: t
    for t in (
        Tabela(
            "partidos",
            ("id", "sigla", "nome", "uri"),
            ("id",),
            ("sigla", "nome", "uri"),
            True,
        ),
        Tabela(
            "deputados",
            ("id", "nome", "partido_id", "sigla_uf", "id_legislatura", "email", "uri"),
            ("id",),
            ("nome", "partido_id", "sigla_uf", "id_legislatura", "email", "uri"),
            True,
        ),
        # `embedding` fica de fora de propósito: não se mexe em embeddings gravados
        Tabela(
            "temas",
            ("nome", "descricao", "critico"),
            ("nome",),
            ("descricao", "critico"),
        ),
        # colunas de IA (tema_id, tema_score, embedding, ...) nunca são atualizadas aqui
        Tabela(
            "proposicoes",
            ("id", "sigla_tipo", "numero", "ano", "ementa", "data_apresentacao", "uri"),
            ("id",),
            ("sigla_tipo", "numero", "ano", "ementa", "data_apresentacao", "uri"),
            True,
        ),
        Tabela(
            "votacoes",
            ("id", "data", "descricao", "aprovacao", "sigla_orgao", "uri"),
            ("id",),
            ("data", "descricao", "aprovacao", "sigla_orgao", "uri"),
        ),
        Tabela(
            "votacoes_proposicoes",
            ("votacao_id", "proposicao_id"),
            ("votacao_id", "proposicao_id"),
        ),
        Tabela(
            "despesas",
            (
                "deputado_id",
                "ano",
                "mes",
                "tipo_despesa",
                "fornecedor",
                "cnpj_cpf",
                "data_documento",
                "valor_documento",
                "valor_glosa",
                "valor_liquido",
                "cod_documento",
            ),
            ("deputado_id", "cod_documento"),
            (
                "ano",
                "mes",
                "tipo_despesa",
                "fornecedor",
                "cnpj_cpf",
                "data_documento",
                "valor_documento",
                "valor_glosa",
                "valor_liquido",
            ),
        ),
    )
}

# ordem de carga (spec.md §7): dimensões antes dos factos
ORDEM_CARGA = (
    "partidos",
    "deputados",
    "temas",
    "proposicoes",
    "votacoes",
    "votacoes_proposicoes",
    "despesas",
)


@dataclass
class ResumoCarga:
    tabela: str
    enviadas: int = 0
    inseridas: int = 0
    atualizadas: int = 0

    @property
    def inalteradas(self) -> int:
        return self.enviadas - self.inseridas - self.atualizadas


# ---------------------------------------------------------------- ligação


def conectar(url: str | None):
    """Abre a ligação. Os erros nunca incluem a URL nem dados da ligação."""
    if not url:
        raise ErroLigacao("DATABASE_URL não está definida (ver .env.example)")
    try:
        return psycopg2.connect(url, connect_timeout=15)
    except psycopg2.Error as erro:
        raise ErroLigacao(
            f"falha ao ligar ao Postgres ({type(erro).__name__}); "
            "verifique a DATABASE_URL no .env"
        ) from None


def _mensagem_erro(erro: psycopg2.Error) -> str:
    primaria = getattr(getattr(erro, "diag", None), "message_primary", None)
    detalhe = getattr(getattr(erro, "diag", None), "message_detail", None)
    partes = [type(erro).__name__, primaria, detalhe]
    return ": ".join(str(p) for p in partes if p)


class LigacaoResiliente:
    """Ligação que se reabre uma vez se a base a fechar a meio (pooler do Supabase).

    Só repete operações idempotentes (leituras e gravações guardadas por
    `tema_id IS NULL`); a segunda falha sobe como erro.
    """

    def __init__(self, url: str | None) -> None:
        self._url = url
        self.conn = conectar(url)
        self.reconexoes = 0

    def chamar(self, funcao, *args, **kwargs):
        try:
            return funcao(self.conn, *args, **kwargs)
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            self.reconexoes += 1
            log.warning(
                "ligação à base perdida; a reabrir e repetir (%dª vez)", self.reconexoes
            )
            self.fechar()
            self.conn = conectar(self._url)
            return funcao(self.conn, *args, **kwargs)

    def fechar(self) -> None:
        try:
            self.conn.close()
        except psycopg2.Error:
            pass


# ---------------------------------------------------------------- upsert


def _ident(nome: str) -> str:
    """Identificador entre aspas. Só aceita nomes das constantes deste módulo."""
    if not _RE_IDENT.match(nome):
        raise ValueError(f"identificador SQL inválido: {nome!r}")
    return f'"{nome}"'


def construir_sql(t: Tabela) -> str:
    """INSERT ... ON CONFLICT com `VALUES %s` para o execute_values."""
    cols = ", ".join(_ident(c) for c in t.colunas)
    conflito = ", ".join(_ident(c) for c in t.conflito)
    base = f"INSERT INTO {_ident(t.nome)} ({cols}) VALUES %s ON CONFLICT ({conflito}) "
    if not t.atualizar:
        return base + "DO NOTHING RETURNING true"
    sets = [f"{_ident(c)} = EXCLUDED.{_ident(c)}" for c in t.atualizar]
    if t.com_atualizado_em:
        sets.append("atualizado_em = now()")
    antigas = ", ".join(f"{_ident(t.nome)}.{_ident(c)}" for c in t.atualizar)
    novas = ", ".join(f"EXCLUDED.{_ident(c)}" for c in t.atualizar)
    return (
        base
        + f"DO UPDATE SET {', '.join(sets)} "
        + f"WHERE ROW({antigas}) IS DISTINCT FROM ROW({novas}) "
        + "RETURNING (xmax = 0)"
    )


def upsert(
    conn, t: Tabela, linhas: list[dict[str, Any]], tamanho_lote: int = TAMANHO_LOTE
) -> ResumoCarga:
    """Upsert em lotes; cada lote numa transação própria (rollback se falhar)."""
    resumo = ResumoCarga(t.nome)
    instrucao = construir_sql(t)
    for i in range(0, len(linhas), tamanho_lote):
        lote = linhas[i : i + tamanho_lote]
        valores = [tuple(linha.get(c) for c in t.colunas) for linha in lote]
        try:
            with conn, conn.cursor() as cur:  # `with conn`: commit ou rollback do lote
                devolvidas = execute_values(
                    cur, instrucao, valores, page_size=len(valores), fetch=True
                )
        except psycopg2.Error as erro:
            raise ErroCarga(
                f"{t.nome}: lote {i // tamanho_lote + 1} revertido ({_mensagem_erro(erro)})"
            ) from None
        resumo.enviadas += len(lote)
        resumo.inseridas += sum(1 for (inserida,) in devolvidas if inserida)
        resumo.atualizadas += sum(1 for (inserida,) in devolvidas if not inserida)
    return resumo


# ---------------------------------------------------------------- entradas


def ler_jsonl(caminho: Path) -> list[dict[str, Any]]:
    with Path(caminho).open(encoding="utf-8") as f:
        return [json.loads(linha) for linha in f if linha.strip()]


def ler_temas(caminho: Path) -> list[dict[str, Any]]:
    """Temas de `config/temas.yaml` (sem embedding; a descrição pode estar vazia)."""
    doc = yaml.safe_load(Path(caminho).read_text(encoding="utf-8")) or {}
    temas, vistos = [], set()
    for item in doc.get("temas", []):
        nome = str(item.get("nome") or "").strip()
        if not nome:
            raise ValueError("tema sem nome em temas.yaml")
        if nome in vistos:
            raise ValueError(f"tema repetido em temas.yaml: {nome!r}")
        vistos.add(nome)
        temas.append(
            {
                "nome": nome,
                "descricao": str(item.get("descricao") or "").strip(),
                "critico": bool(item.get("critico", False)),
            }
        )
    return temas


def _linhas_da_tabela(nome: str, processado: Path, temas_yaml: Path) -> list[dict]:
    if nome == "temas":
        return ler_temas(temas_yaml)
    return ler_jsonl(Path(processado) / f"{nome}.jsonl")


def carregar_tudo(conn, processado: Path, temas_yaml: Path) -> Iterator[ResumoCarga]:
    """Carrega todas as tabelas pela ordem do spec. Falha antes de tocar na base
    se faltar algum ficheiro processado."""
    em_falta = [
        n
        for n in ORDEM_CARGA
        if n != "temas" and not (Path(processado) / f"{n}.jsonl").exists()
    ]
    if em_falta:
        raise FileNotFoundError(
            f"processado em falta: {', '.join(em_falta)} (corra `transform` primeiro)"
        )
    for nome in ORDEM_CARGA:
        yield upsert(
            conn, TABELAS[nome], _linhas_da_tabela(nome, processado, temas_yaml)
        )


def ler_temas_db(conn) -> list[dict[str, Any]]:
    """Temas na base, com o estado do embedding (sem trazer o vetor)."""
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, nome, descricao, descricao_hash, (embedding IS NOT NULL) "
            "FROM temas ORDER BY id"
        )
        return [
            {
                "id": i,
                "nome": n,
                "descricao": d,
                "descricao_hash": h,
                "tem_embedding": e,
            }
            for i, n, d, h, e in cur.fetchall()
        ]


def gravar_embeddings_temas(conn, atualizacoes: list[tuple[int, str, str]]) -> int:
    """Grava (id, vetor em literal pgvector, hash) numa só transação."""
    with conn, conn.cursor() as cur:
        for tema_id, vetor, hash_ in atualizacoes:
            cur.execute(
                "UPDATE temas SET embedding = %s::vector, descricao_hash = %s WHERE id = %s",
                (vetor, hash_, tema_id),
            )
    return len(atualizacoes)


def parse_vetor(texto: str) -> list[float]:
    """'[0.1,0.2]' (formato do pgvector) -> lista de floats."""
    return [float(x) for x in texto.strip().strip("[]").split(",") if x.strip()]


def ler_embeddings_temas(conn) -> list[dict[str, Any]]:
    """Temas com o vetor já gravado (id, nome, vetor). Falha se algum não tiver."""
    with conn, conn.cursor() as cur:
        cur.execute("SELECT id, nome, embedding::text FROM temas ORDER BY id")
        linhas = cur.fetchall()
    sem = [n for _, n, e in linhas if e is None]
    if sem:
        raise ValueError(f"temas sem embedding: {', '.join(sem)} (corra `embed-temas`)")
    return [{"id": i, "nome": n, "vetor": parse_vetor(e)} for i, n, e in linhas]


def ler_proposicoes_pendentes(
    conn, limite: int, por_id: bool = False
) -> list[dict[str, Any]]:
    """Proposições sem tema, com o embedding já gravado (ou None).

    Por defeito a ordem é md5(id): estável e espalha os tipos (teste de custo).
    Com `por_id` segue a ordem dos ids (lotes da classificação)."""
    ordem = "id" if por_id else "md5(id::text)"
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, sigla_tipo, ementa, embedding::text FROM proposicoes "
            f"WHERE tema_id IS NULL ORDER BY {ordem} LIMIT %s",
            (limite,),
        )
        return [
            {
                "id": i,
                "sigla_tipo": t,
                "ementa": e,
                "embedding": parse_vetor(v) if v else None,
            }
            for i, t, e, v in cur.fetchall()
        ]


# Só preenche proposições ainda sem tema (`tema_id IS NULL`): uma classificação já
# gravada nunca é sobrescrita nem o embedding recalculado.
SQL_GRAVAR_CLASSIFICACAO = (
    "UPDATE proposicoes AS p SET tema_id = v.tema_id, tema_score = v.score, "
    "tema_margem = v.margem, tema_confianca = v.confianca, embedding = v.emb::vector, "
    "classificado_em = now(), modelo_embedding = v.modelo "
    "FROM (VALUES %s) AS v(id, tema_id, score, margem, confianca, emb, modelo) "
    "WHERE p.id = v.id AND p.tema_id IS NULL RETURNING p.id"
)


def gravar_classificacoes(conn, linhas: list[tuple]) -> int:
    """(id, tema_id, score, margem, confianca, vetor_pgvector, modelo) numa transação.
    Devolve quantas linhas foram realmente gravadas."""
    if not linhas:
        return 0
    with conn, conn.cursor() as cur:
        devolvidas = execute_values(
            cur,
            SQL_GRAVAR_CLASSIFICACAO,
            linhas,
            template="(%s::int, %s::int, %s::real, %s::real, %s::text, %s, %s)",
            page_size=len(linhas),
            fetch=True,
        )
    return len(devolvidas)


def ler_embeddings_proposicoes(conn) -> list[dict[str, Any]]:
    """Proposições com embedding gravado e a classificação atual."""
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, embedding::text, tema_id, tema_score, tema_margem, tema_confianca "
            "FROM proposicoes WHERE embedding IS NOT NULL ORDER BY id"
        )
        return [
            {
                "id": i,
                "vetor": parse_vetor(e),
                "tema_id": t,
                "score": s,
                "margem": m,
                "confianca": c,
            }
            for i, e, t, s, m, c in cur.fetchall()
        ]


# Reclassificação (comando `reclassify`): atualiza tema, score e margem, e NUNCA toca
# em `embedding` nem `modelo_embedding`. Sem a guarda `tema_id IS NULL` de propósito.
SQL_ATUALIZAR_CLASSIFICACAO = (
    "UPDATE proposicoes AS p SET tema_id = v.tema_id, tema_score = v.score, "
    "tema_margem = v.margem, tema_confianca = v.confianca, classificado_em = now() "
    "FROM (VALUES %s) AS v(id, tema_id, score, margem, confianca) "
    "WHERE p.id = v.id RETURNING p.id"
)


def atualizar_classificacoes(conn, linhas: list[tuple]) -> int:
    """(id, tema_id, score, margem, confianca) numa transação; devolve as atualizadas."""
    if not linhas:
        return 0
    with conn, conn.cursor() as cur:
        devolvidas = execute_values(
            cur,
            SQL_ATUALIZAR_CLASSIFICACAO,
            linhas,
            template="(%s::int, %s::int, %s::real, %s::real, %s::text)",
            page_size=len(linhas),
            fetch=True,
        )
    return len(devolvidas)


def ler_classificadas(conn) -> list[dict[str, Any]]:
    """Proposições já classificadas, com o nome do tema."""
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT p.id, p.sigla_tipo, p.ementa, t.nome, p.tema_score, p.tema_margem, "
            "p.tema_confianca "
            "FROM proposicoes p JOIN temas t ON t.id = p.tema_id ORDER BY p.id"
        )
        return [
            {
                "id": i,
                "sigla_tipo": tipo,
                "ementa": e,
                "tema": tema,
                "score": s,
                "margem": m,
                "confianca": c,
            }
            for i, tipo, e, tema, s, m, c in cur.fetchall()
        ]


def aplicar_sql(conn, pasta: Path) -> list[str]:
    """Aplica `sql/NN_*.sql` por ordem de nome, um ficheiro por transação.

    Os ficheiros são idempotentes (IF NOT EXISTS / CREATE OR REPLACE), por isso
    pode correr-se as vezes que for preciso. Devolve os nomes aplicados.
    """
    ficheiros = sorted(Path(pasta).glob("[0-9][0-9]_*.sql"))
    if not ficheiros:
        raise FileNotFoundError(f"sem ficheiros sql/NN_*.sql em {pasta}")
    aplicados = []
    for f in ficheiros:
        try:
            with conn, conn.cursor() as cur:
                cur.execute(f.read_text(encoding="utf-8"))
        except psycopg2.Error as erro:
            raise ErroCarga(f"{f.name}: revertido ({_mensagem_erro(erro)})") from None
        aplicados.append(f.name)
    return aplicados


def contagens(conn) -> dict[str, int]:
    """`count(*)` por tabela (identificadores fixos, não vêm de input)."""
    resultado = {}
    with conn, conn.cursor() as cur:
        for nome in (*ORDEM_CARGA, "ingestao_log"):
            cur.execute(f"SELECT count(*) FROM {_ident(nome)}")
            resultado[nome] = cur.fetchone()[0]
    return resultado


# ---------------------------------------------------------------- ingestao_log


def ultima_carga(conn) -> date | None:
    """Dia (Brasília) da última carga concluída com sucesso, segundo `ingestao_log`."""
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT max((terminado_em AT TIME ZONE 'America/Sao_Paulo')::date) "
            "FROM ingestao_log WHERE etapa = 'load' AND estado = 'ok'"
        )
        return cur.fetchone()[0]


def contar_alertas_pendentes(conn) -> int:
    with conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM vw_alertas_pendentes")
        return cur.fetchone()[0]


SQL_MARCAR_ALERTADAS = (
    "UPDATE proposicoes SET alertado_em = now() "
    "WHERE id = ANY(%s) AND alertado_em IS NULL RETURNING id"
)


def marcar_alertadas(conn, ids: list[int]) -> list[int]:
    """Preenche `alertado_em` nas proposições ainda não alertadas; devolve as marcadas.
    Idempotente: repetir não altera as que já têm data."""
    if not ids:
        return []
    with conn, conn.cursor() as cur:
        cur.execute(SQL_MARCAR_ALERTADAS, (list(ids),))
        return sorted(i for (i,) in cur.fetchall())


def registar_log(
    conn,
    *,
    etapa: str,
    recurso: str | None,
    janela_inicio: date | None,
    janela_fim: date | None,
    lidos: int | None,
    validos: int | None,
    quarentena: int | None,
    estado: str,
    mensagem: str | None = None,
    iniciado_em: datetime | None = None,
    custo_usd: float | None = None,
) -> None:
    """Acrescenta uma linha a `ingestao_log` (uma transação própria)."""
    with conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO ingestao_log (etapa, recurso, janela_inicio, janela_fim, "
            "lidos, validos, quarentena, custo_usd, estado, mensagem, iniciado_em, "
            "terminado_em) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())",
            (
                etapa,
                recurso,
                janela_inicio,
                janela_fim,
                lidos,
                validos,
                quarentena,
                custo_usd,
                estado,
                mensagem,
                iniciado_em or datetime.now(UTC),
            ),
        )
