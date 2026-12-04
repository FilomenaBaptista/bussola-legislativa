"""Sessão HTTP simulada e utilitários para os testes (sem rede)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(nome: str) -> dict[str, Any]:
    return json.loads((FIXTURES / nome).read_text(encoding="utf-8"))


class FakeResposta:
    def __init__(
        self,
        status: int = 200,
        corpo: Any = None,
        headers: dict | None = None,
        url: str = "http://x/api/v2/recurso",
    ):
        self.status_code = status
        self._corpo = corpo
        self.headers = headers or {}
        self.url = url

    def json(self) -> Any:
        if self._corpo is None:
            raise requests.JSONDecodeError("sem corpo", "", 0)
        return self._corpo

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)  # type: ignore[arg-type]


def ok(corpo: Any) -> FakeResposta:
    return FakeResposta(200, corpo)


class FakeSessao:
    """Substitui requests.Session. `roteador(url, params, n)` devolve uma
    FakeResposta ou levanta uma exceção (ex.: requests.Timeout)."""

    def __init__(self, roteador: Callable[[str, dict, int], FakeResposta]):
        self.headers: dict[str, str] = {}
        self.roteador = roteador
        self.chamadas: list[tuple[str, dict, Any]] = []

    def get(self, url: str, params: dict | None = None, timeout: Any = None):
        self.chamadas.append((url, dict(params or {}), timeout))
        return self.roteador(url, dict(params or {}), len(self.chamadas))

    @property
    def parametros(self) -> list[dict]:
        return [p for _, p, _ in self.chamadas]


class Relogio:
    """Regista as esperas pedidas em vez de dormir."""

    def __init__(self) -> None:
        self.esperas: list[float] = []

    def __call__(self, segundos: float) -> None:
        self.esperas.append(segundos)
