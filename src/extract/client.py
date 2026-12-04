"""Sessão HTTP com retry/backoff e paginação. Não transforma dados."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import requests

log = logging.getLogger(__name__)

USER_AGENT = "bussola-publica/0.1 (projeto academico; dados abertos)"
ITENS_POR_PAGINA = 100
MAX_PAGINAS = 500
ESPERA_MAXIMA_S = 60.0


class ErroExtracao(Exception):
    """Resposta inesperada da API (JSON inválido ou sem o campo `dados`)."""


@dataclass(frozen=True)
class Resposta:
    url: str
    corpo: dict[str, Any]


@dataclass(frozen=True)
class Pagina:
    numero: int
    url: str | None  # None quando veio do cache (raw já gravado)
    parametros: dict[str, Any]
    corpo: dict[str, Any]
    do_cache: bool


class ClienteCamara:
    """Cliente da API da Câmara: timeout, retry com backoff e paginação.

    Repete só timeouts, erros de ligação, 429 e 5xx. Outros 4xx falham logo.
    """

    def __init__(
        self,
        base_url: str,
        *,
        sessao: requests.Session | None = None,
        timeout: tuple[float, float] = (5, 30),
        max_tentativas: int = 4,
        backoff_base_s: float = 1.0,
        pausa_s: float = 0.25,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.sessao = sessao if sessao is not None else requests.Session()
        self.sessao.headers["User-Agent"] = USER_AGENT
        self.sessao.headers["Accept"] = "application/json"
        self.timeout = timeout
        self.max_tentativas = max_tentativas
        self.backoff_base_s = backoff_base_s
        self.pausa_s = pausa_s
        self._dormir = dormir
        self.chamadas = 0  # pedidos HTTP feitos (incluindo repetições)

    def _backoff(self, tentativa: int, retry_after: str | None = None) -> float:
        espera = self.backoff_base_s * 2 ** (tentativa - 1)
        if retry_after:
            try:
                espera = max(espera, float(retry_after))
            except ValueError:
                pass  # Retry-After em formato de data: ignora e usa o backoff
        return min(espera, ESPERA_MAXIMA_S)

    def get_json(
        self, caminho: str, parametros: dict[str, Any] | None = None
    ) -> Resposta:
        """GET com retry. Devolve a URL final e o JSON decodificado."""
        url = self.base_url + caminho
        for tentativa in range(1, self.max_tentativas + 1):
            ultima = tentativa == self.max_tentativas
            if self.pausa_s > 0:
                self._dormir(self.pausa_s)
            self.chamadas += 1
            try:
                r = self.sessao.get(url, params=parametros, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as erro:
                if ultima:
                    log.error(
                        "%s: %s após %d tentativas",
                        caminho,
                        type(erro).__name__,
                        tentativa,
                    )
                    raise
                espera = self._backoff(tentativa)
                log.warning(
                    "%s: %s (tentativa %d/%d), nova tentativa em %.1fs",
                    caminho,
                    type(erro).__name__,
                    tentativa,
                    self.max_tentativas,
                    espera,
                )
                self._dormir(espera)
                continue

            if r.status_code == 429 or r.status_code >= 500:
                if ultima:
                    log.error(
                        "%s: HTTP %d após %d tentativas",
                        caminho,
                        r.status_code,
                        tentativa,
                    )
                    raise requests.HTTPError(
                        f"HTTP {r.status_code} em {url}", response=r
                    )
                espera = self._backoff(tentativa, r.headers.get("Retry-After"))
                log.warning(
                    "%s: HTTP %d (tentativa %d/%d), nova tentativa em %.1fs",
                    caminho,
                    r.status_code,
                    tentativa,
                    self.max_tentativas,
                    espera,
                )
                self._dormir(espera)
                continue

            r.raise_for_status()  # 4xx (exceto 429): HTTPError, sem retry
            try:
                corpo = r.json()
            except ValueError as erro:
                raise ErroExtracao(f"{caminho}: resposta não é JSON válido") from erro
            if not isinstance(corpo, dict) or "dados" not in corpo:
                raise ErroExtracao(f"{caminho}: resposta sem o campo 'dados'")
            return Resposta(url=r.url, corpo=corpo)
        raise AssertionError("inalcançável")  # pragma: no cover

    def paginar(
        self,
        caminho: str,
        parametros: dict[str, Any] | None = None,
        *,
        cache: Callable[[int], dict[str, Any] | None] | None = None,
    ) -> Iterator[Pagina]:
        """Percorre as páginas até não haver link `next`.

        `cache(n)` pode devolver o corpo já guardado da página n; nesse caso
        não há pedido HTTP, mas os links continuam a guiar a paginação.
        """
        base = {**(parametros or {}), "itens": ITENS_POR_PAGINA}
        for numero in range(1, MAX_PAGINAS + 1):
            params = {**base, "pagina": numero}
            corpo = cache(numero) if cache is not None else None
            if corpo is not None:
                pagina = Pagina(numero, None, params, corpo, True)
            else:
                resposta = self.get_json(caminho, params)
                if not isinstance(resposta.corpo["dados"], list):
                    raise ErroExtracao(f"{caminho}: 'dados' não é uma lista")
                pagina = Pagina(numero, resposta.url, params, resposta.corpo, False)
            yield pagina
            if not _tem_proxima(pagina.corpo):
                return
        raise ErroExtracao(f"{caminho}: mais de {MAX_PAGINAS} páginas, a abortar")


def _tem_proxima(corpo: dict[str, Any]) -> bool:
    return any(link.get("rel") == "next" for link in corpo.get("links", []))
