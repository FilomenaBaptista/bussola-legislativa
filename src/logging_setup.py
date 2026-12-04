"""Configuração do logging (consola + ficheiro, nível configurável)."""

from __future__ import annotations

import logging
from pathlib import Path

FORMATO = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_MARCA = "_bussola"


def configurar_logging(nivel: str = "INFO", ficheiro: Path | None = None) -> None:
    """Liga o logger raiz à consola e, se indicado, a um ficheiro. Idempotente."""
    raiz = logging.getLogger()
    for h in [h for h in raiz.handlers if getattr(h, _MARCA, False)]:
        raiz.removeHandler(h)
        h.close()

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if ficheiro is not None:
        ficheiro.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(ficheiro, encoding="utf-8"))
    for h in handlers:
        h.setFormatter(logging.Formatter(FORMATO))
        setattr(h, _MARCA, True)
        raiz.addHandler(h)
    raiz.setLevel(getattr(logging, nivel.upper(), logging.INFO))
