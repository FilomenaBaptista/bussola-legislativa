"""Gravação e leitura do raw JSON em data/raw/. Não transforma dados."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_NOME_SEGURO = re.compile(r"^[A-Za-z0-9._-]+$")


class ArmazemRaw:
    """Um ficheiro por página: {base}/{recurso}/{AAAA-MM-DD}/{recurso}_{janela}_p{N}.json.

    A pasta de data é determinística (início da janela, ou o dia do snapshot
    para recursos sem janela), para que re-execuções encontrem o que já existe.
    """

    def __init__(self, base: Path) -> None:
        self.base = Path(base)

    def caminho(self, recurso: str, pasta: date, janela: str, pagina: int) -> Path:
        for parte in (recurso, janela):
            if not _NOME_SEGURO.match(parte):
                raise ValueError(f"nome inseguro para ficheiro: {parte!r}")
        nome = f"{recurso}_{janela}_p{pagina}.json"
        return self.base / recurso / pasta.isoformat() / nome

    def ler_corpo(self, caminho: Path) -> dict[str, Any] | None:
        """Devolve {dados, links} gravados, ou None se não existir/estiver corrompido."""
        if not caminho.exists():
            return None
        try:
            doc = json.loads(caminho.read_text(encoding="utf-8"))
            return {"dados": doc["dados"], "links": doc.get("links", [])}
        except (json.JSONDecodeError, KeyError, OSError) as erro:
            log.warning(
                "raw ilegível, será refeito: %s (%s)", caminho, type(erro).__name__
            )
            return None

    def gravar(
        self,
        caminho: Path,
        *,
        recurso: str,
        url: str | None,
        parametros: dict[str, Any],
        pagina: int,
        corpo: dict[str, Any],
    ) -> None:
        """Grava de forma atómica (ficheiro temporário + replace) com metadados."""
        doc = {
            "meta": {
                "recurso": recurso,
                "url": url,
                "parametros": parametros,
                "pagina": pagina,
                "extraido_em": datetime.now(UTC).isoformat(timespec="seconds"),
            },
            "dados": corpo["dados"],
            "links": corpo.get("links", []),
        }
        caminho.parent.mkdir(parents=True, exist_ok=True)
        tmp = caminho.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, caminho)
