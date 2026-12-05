"""Transformação ponta a ponta sobre um raw mínimo em disco (sem rede, sem base)."""

import json
from datetime import date

from src.config import Config
from src.transform.executar import executar_transform

INI, FIM = date(2026, 11, 27), date(2026, 12, 3)
HOJE = date(2026, 12, 5)


def _gravar(base, recurso, pasta, nome, dados, meta=None):
    d = base / recurso / pasta
    d.mkdir(parents=True, exist_ok=True)
    doc = {
        "meta": {"extraido_em": "2026-12-04T00:00:00+00:00", **(meta or {})},
        "dados": dados,
    }
    (d / nome).write_text(json.dumps(doc), encoding="utf-8")


def montar_raw(tmp_path):
    raw = tmp_path / "raw"
    _gravar(
        raw,
        "partidos",
        "2026-12-05",
        "p.json",
        [{"id": 10, "sigla": "AAA", "nome": "A"}],
    )
    _gravar(
        raw, "deputados", "2026-12-05", "d.json",
        [
            {"id": 1, "nome": "Ana", "uriPartido": "https://x/partidos/10", "siglaUf": "SP"},
            {"id": 2, "nome": "Rui", "uriPartido": "https://x/partidos/77", "siglaUf": "RJ"},
        ],
    )  # fmt: skip
    _gravar(
        raw, "proposicoes", "2026-11-27", "pl.json",
        [
            {"id": 100, "siglaTipo": "PL", "ementa": "Algo", "dataApresentacao": "2026-11-28T10:00"},
            {"id": 101, "siglaTipo": "PL", "ementa": "  ", "dataApresentacao": "2026-11-28T10:00"},
        ],
    )  # fmt: skip
    _gravar(
        raw,
        "votacoes",
        "2026-11-27",
        "v.json",
        [{"id": "v-1", "data": "2026-12-02", "aprovacao": 1}],
    )
    _gravar(
        raw, "votacoes_detalhe", "2026-11-27", "vd.json",
        {"id": "v-1", "proposicoesAfetadas": [{"id": 5}, {"id": 6}]},
    )  # fmt: skip
    meta = {
        "url": "https://x/deputados/1/despesas?ano=2026&mes=11",
        "parametros": {"ano": 2026, "mes": 11},
    }
    _gravar(
        raw, "despesas", "2026-11-01", "dep1.json",
        [
            {"codDocumento": "1", "valorDocumento": 5.0, "valorLiquido": -5.0, "dataDocumento": "2026-11-03T00:00:00"},
            {"codDocumento": "0", "valorDocumento": 5.0, "valorLiquido": -5.0},
        ],
        meta,
    )  # fmt: skip
    return raw


def cfg(tmp_path):
    return Config(
        api_base="http://x",
        janela_dias=7,
        tipos_proposicao=("PL",),
        meses_despesas=2,
        pausa_s=0,
        raw_dir=tmp_path / "raw",
        log_dir=tmp_path / "logs",
        log_nivel="INFO",
        processado_dir=tmp_path / "processado",
        quarentena_dir=tmp_path / "quarentena",
    )


def ler(caminho):
    return [json.loads(x) for x in caminho.read_text(encoding="utf-8").splitlines()]


def test_transform_ponta_a_ponta_e_idempotente(tmp_path):
    montar_raw(tmp_path)
    c = cfg(tmp_path)
    resumos = {r.recurso: r for r in executar_transform(c, INI, FIM, HOJE)}

    assert resumos["partidos"].validos == 1
    assert resumos["deputados"].motivos == {"integridade_referencial:partido_id": 1}
    assert resumos["proposicoes"].motivos == {"campo_obrigatorio_nulo:ementa": 1}
    assert resumos["votacoes_proposicoes"].validos == 2
    assert resumos["despesas"].motivos == {"cod_documento_invalido": 1}

    despesas = ler(c.processado_dir / "despesas.jsonl")
    assert (
        despesas[0]["deputado_id"] == 1
        and despesas[0]["data_documento"] == "2026-11-03"
    )
    assert ler(c.processado_dir / "proposicoes.jsonl")[0]["data_apresentacao"].endswith(
        "-03:00"
    )
    assert (c.quarentena_dir / "deputados_2026-11-27_2026-12-03.jsonl").exists()
    resumo = json.loads(
        (c.processado_dir / "resumo_transform.json").read_text(encoding="utf-8")
    )
    assert resumo["recursos"]["despesas"]["quarentena"] == 1

    # segunda execução: ficheiros idênticos
    antes = {
        p.name: p.read_bytes()
        for p in [*c.processado_dir.glob("*"), *c.quarentena_dir.glob("*")]
    }
    executar_transform(c, INI, FIM, HOJE)
    depois = {
        p.name: p.read_bytes()
        for p in [*c.processado_dir.glob("*"), *c.quarentena_dir.glob("*")]
    }
    assert antes == depois


def test_transform_nao_altera_o_raw(tmp_path):
    raw = montar_raw(tmp_path)
    antes = {p: p.read_bytes() for p in raw.rglob("*.json")}
    executar_transform(cfg(tmp_path), INI, FIM, HOJE)
    assert antes == {p: p.read_bytes() for p in raw.rglob("*.json")}
