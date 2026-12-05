"""Embeddings: normalização do texto enviado à API, hash, cliente OpenAI e custo.

Sem SQL aqui (a base fica em `src/load/postgres.py`). A chave da API é um
segredo: nunca é registada, e os erros do SDK são reduzidos a tipo + estado
HTTP, porque as mensagens do SDK podem incluir fragmentos da chave.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any

import openai

log = logging.getLogger(__name__)

DIMENSOES = 1536  # text-embedding-3-small; tem de bater com vector(1536)
_RE_CODIGO = re.compile(r"^[a-z0-9_]{1,40}$")
_ESPACOS = re.compile(r"\s+")  # em str, \s inclui \xa0 e outros espaços unicode


class ErroEmbeddings(RuntimeError):
    """Falha ao gerar embeddings (mensagem sem segredos)."""


def normalizar_texto(texto: str) -> str:
    """Espaços unicode (\\xa0...) e quebras viram um espaço; só vale para o texto
    enviado à API: a ementa guardada nunca é alterada."""
    return _ESPACOS.sub(" ", texto).strip()


def texto_tema(nome: str, descricao: str) -> str:
    return normalizar_texto(f"{nome}: {descricao}")


def hash_embedding(modelo: str, texto: str) -> str:
    """Hash do que foi efetivamente embebido; muda se o texto OU o modelo mudar."""
    return hashlib.sha256(f"{modelo}\n{texto}".encode()).hexdigest()


def custo_usd(tokens: int, preco_por_milhao: float) -> float:
    return tokens / 1_000_000 * preco_por_milhao


def vetor_para_pgvector(vetor: list[float]) -> str:
    """Literal aceite por `%s::vector`: '[0.1,0.2,...]'."""
    return "[" + ",".join(repr(float(x)) for x in vetor) + "]"


@dataclass(frozen=True)
class Lote:
    vetores: list[list[float]]
    tokens: int


class ClienteEmbeddings:
    """Embrulho fino sobre o SDK da OpenAI (uma chamada por lote)."""

    def __init__(self, api_key: str | None, modelo: str, cliente: Any = None) -> None:
        if cliente is None:
            if not api_key:
                raise ErroEmbeddings(
                    "OPENAI_API_KEY não está definida (ver .env.example)"
                )
            cliente = openai.OpenAI(api_key=api_key)
        self._cliente = cliente
        self.modelo = modelo
        self.chamadas = 0

    def gerar(self, textos: list[str]) -> Lote:
        if not textos:
            return Lote([], 0)
        self.chamadas += 1
        try:
            resposta = self._cliente.embeddings.create(model=self.modelo, input=textos)
        except openai.AuthenticationError:
            raise ErroEmbeddings(
                "OpenAI recusou a chave (AuthenticationError)"
            ) from None
        except openai.APIStatusError as erro:
            codigo = getattr(erro, "code", None)
            # `code` é um identificador curto (ex.: insufficient_quota); só se mostra
            # se tiver essa forma, para nunca deixar passar texto livre do SDK
            extra = (
                f", code={codigo}"
                if isinstance(codigo, str) and _RE_CODIGO.match(codigo)
                else ""
            )
            raise ErroEmbeddings(
                f"OpenAI devolveu erro HTTP {erro.status_code} ({type(erro).__name__}{extra})"
            ) from None
        except openai.APIConnectionError as erro:
            raise ErroEmbeddings(
                f"falha de ligação à OpenAI ({type(erro).__name__})"
            ) from None
        itens = sorted(resposta.data, key=lambda d: d.index)
        if len(itens) != len(textos):
            raise ErroEmbeddings(f"pedi {len(textos)} embeddings, recebi {len(itens)}")
        vetores = [list(i.embedding) for i in itens]
        if any(len(v) != DIMENSOES for v in vetores):
            raise ErroEmbeddings(f"dimensão inesperada (esperava {DIMENSOES})")
        return Lote(vetores, int(resposta.usage.total_tokens))


def embeber_pendentes(
    props: list[dict[str, Any]],
    cliente: ClienteEmbeddings | None,
    max_caracteres: int = 8000,
) -> tuple[list[list[float]], int]:
    """Vetor de cada proposição, na mesma ordem. As que já têm `embedding` gravado
    reutilizam-no (nunca se recalcula); só as restantes vão à API, numa chamada.
    `cliente` pode ser None se todas já tiverem embedding."""
    vetores: list[list[float] | None] = [p.get("embedding") for p in props]
    em_falta = [i for i, v in enumerate(vetores) if v is None]
    if not em_falta:
        return vetores, 0  # type: ignore[return-value]
    if cliente is None:
        raise ErroEmbeddings("há ementas por embeber mas não há cliente da API")
    textos = [normalizar_texto(props[i]["ementa"])[:max_caracteres] for i in em_falta]
    lote = cliente.gerar(textos)
    for i, v in zip(em_falta, lote.vetores, strict=True):
        vetores[i] = v
    return vetores, lote.tokens  # type: ignore[return-value]


# ---------------------------------------------------------------- temas


@dataclass(frozen=True)
class AtualizacaoTema:
    id: int
    nome: str
    texto: str
    hash: str
    vetor: list[float] | None = None


@dataclass(frozen=True)
class PlanoTemas:
    a_calcular: list[AtualizacaoTema]
    mantidos: int  # embedding já gravado e com hash atual: não se mexe


def planear_temas(temas: list[dict[str, Any]], modelo: str) -> PlanoTemas:
    """Decide que temas precisam de embedding: sem embedding, ou hash diferente
    (descrição, nome ou modelo mudaram). Os restantes não são recalculados."""
    a_calcular, mantidos = [], 0
    for t in temas:
        descricao = (t.get("descricao") or "").strip()
        if not descricao:
            raise ValueError(
                f"tema {t['nome']!r} sem descrição: preencha config/temas.yaml"
            )
        texto = texto_tema(t["nome"], descricao)
        h = hash_embedding(modelo, texto)
        if t.get("tem_embedding") and t.get("descricao_hash") == h:
            mantidos += 1
        else:
            a_calcular.append(AtualizacaoTema(t["id"], t["nome"], texto, h))
    return PlanoTemas(a_calcular, mantidos)


def calcular_temas(
    plano: PlanoTemas, cliente: ClienteEmbeddings
) -> tuple[list[AtualizacaoTema], int]:
    """Gera os embeddings em falta (uma chamada). Sem trabalho => sem chamada."""
    if not plano.a_calcular:
        return [], 0
    lote = cliente.gerar([a.texto for a in plano.a_calcular])
    prontos = [
        AtualizacaoTema(a.id, a.nome, a.texto, a.hash, v)
        for a, v in zip(plano.a_calcular, lote.vetores, strict=True)
    ]
    return prontos, lote.tokens
