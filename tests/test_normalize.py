"""Testes da normalização (sem rede, sem base)."""

import json
from datetime import date

import pandas as pd

from src.transform import normalize as nz


def reg(dados, origem="a.json", extraido="2026-12-01T10:00:00+00:00", meta=None):
    return nz.Registo(dados, origem, extraido, meta or {})


def test_partido_id_extraido_da_uri_e_ids_inteiros():
    df = nz.normalizar_deputados(
        [
            reg(
                {
                    "id": 1,
                    "nome": " Ana ",
                    "uriPartido": "https://x/api/v2/partidos/36899",
                    "siglaUf": "SP",
                    "idLegislatura": 57,
                }
            ),
            reg({"id": 2, "nome": "Rui", "uriPartido": None, "siglaUf": "RJ"}),
        ]
    )
    assert list(df["partido_id"]) == [36899, pd.NA]
    assert df["nome"][0] == "Ana"
    assert str(df["id"].dtype) == "Int64"


def test_proposicao_data_sem_fuso_e_localizada_em_sao_paulo():
    df = nz.normalizar_proposicoes(
        [
            reg(
                {
                    "id": 1,
                    "siglaTipo": "PL",
                    "ementa": "x",
                    "dataApresentacao": "2026-11-27T07:33",
                }
            )
        ]
    )
    ts = df["data_apresentacao"][0]
    assert str(ts.tz) == "America/Sao_Paulo"
    assert ts.isoformat() == "2026-11-27T07:33:00-03:00"
    assert ts.tz_convert("UTC").hour == 10


def test_ementa_vazia_ou_so_espacos_vira_nula():
    df = nz.normalizar_proposicoes(
        [
            reg({"id": 1, "ementa": "   ", "dataApresentacao": "2026-11-27T07:33"}),
            reg({"id": 2, "ementa": "", "dataApresentacao": "2026-11-27T07:33"}),
            reg({"id": 3, "ementa": " ok ", "dataApresentacao": "2026-11-27T07:33"}),
        ]
    )
    assert df["ementa"].isna().tolist() == [True, True, False]
    assert df["ementa"][2] == "ok"


def test_data_invalida_vira_nat_sem_levantar_erro():
    df = nz.normalizar_proposicoes([reg({"id": 1, "dataApresentacao": "lixo"})])
    assert df["data_apresentacao"].isna().all()


def test_votacao_aprovacao_float_com_nan_vira_int64_nulavel():
    df = nz.normalizar_votacoes(
        [
            reg({"id": "a-1", "data": "2026-12-02", "aprovacao": 1.0}),
            reg({"id": "a-2", "data": "2026-12-02", "aprovacao": None}),
            reg({"id": "a-3", "data": "2026-12-02", "aprovacao": 0}),
        ]
    )
    assert str(df["aprovacao"].dtype) == "Int64"
    assert df["aprovacao"].tolist() == [1, pd.NA, 0]
    assert df["data"][0].isoformat() == "2026-12-02T00:00:00-03:00"


def test_votacoes_proposicoes_uma_linha_por_proposicao_afetada():
    df = nz.normalizar_votacoes_proposicoes(
        [
            reg({"id": "v-1", "proposicoesAfetadas": [{"id": 10}, {"id": 11}]}),
            reg({"id": "v-2", "proposicoesAfetadas": []}),
            reg({"id": "v-3"}),
        ]
    )
    assert list(zip(df["votacao_id"], df["proposicao_id"], strict=True)) == [
        ("v-1", 10),
        ("v-1", 11),
    ]


def test_despesas_deputado_ano_mes_vem_do_pedido_nao_do_documento():
    meta = {
        "url": "https://x/api/v2/deputados/107283/despesas?ano=2026&mes=11",
        "parametros": {"ano": 2026, "mes": 11},
    }
    df = nz.normalizar_despesas(
        [
            reg(
                {
                    "ano": 1999,
                    "mes": 1,
                    "codDocumento": "55",
                    "dataDocumento": "2026-10-30T00:00:00",
                    "valorDocumento": 10.5,
                    "valorLiquido": -10.5,
                    "valorGlosa": 0.0,
                },
                meta=meta,
            )
        ]
    )
    assert df["deputado_id"][0] == 107283
    assert (df["ano"][0], df["mes"][0]) == (2026, 11)
    assert df["valor_liquido"][0] == -10.5  # guardado como vem (spec §17)
    assert df["cod_documento"][0] == "55"


def test_normalizar_vazio_devolve_colunas():
    df = nz.normalizar_proposicoes([])
    assert df.empty and "ementa" in df.columns and "_bruto" in df.columns


def _ficheiro(pasta, nome, dados, extraido="2026-12-01T00:00:00+00:00"):
    pasta.mkdir(parents=True, exist_ok=True)
    doc = {"meta": {"extraido_em": extraido}, "dados": dados, "links": []}
    (pasta / nome).write_text(json.dumps(doc), encoding="utf-8")


def test_selecionar_pastas_por_tipo_de_recurso(tmp_path):
    for recurso, dias in {
        "partidos": ["2026-11-01", "2026-12-05"],
        "proposicoes": ["2026-11-20", "2026-11-27", "2026-12-10"],
        "despesas": ["2026-10-01", "2026-11-01", "2026-12-01"],
    }.items():
        for d in dias:
            (tmp_path / recurso / d).mkdir(parents=True)
    ini, fim = date(2026, 11, 27), date(2026, 12, 3)

    def nomes(r):
        return [p.name for p in nz.selecionar_pastas(tmp_path, r, ini, fim)]

    assert nomes("partidos") == ["2026-12-05"]  # snapshot mais recente
    assert nomes("proposicoes") == ["2026-11-27"]  # início de janela dentro
    assert nomes("despesas") == ["2026-11-01", "2026-12-01"]  # meses que tocam a janela
    assert nz.selecionar_pastas(tmp_path, "inexistente", ini, fim) == []


def test_ler_registos_aceita_lista_e_objeto_e_ignora_corrompidos(tmp_path):
    pasta = tmp_path / "r" / "2026-11-27"
    _ficheiro(pasta, "a_p1.json", [{"id": 1}, {"id": 2}])
    _ficheiro(pasta, "b_p1.json", {"id": 3})
    (pasta / "c_p1.json").write_text("{nao é json", encoding="utf-8")
    regs = list(nz.ler_registos([pasta]))
    assert [r.dados["id"] for r in regs] == [1, 2, 3]
    assert regs[0].origem == "a_p1.json"
    assert regs[0].extraido_em == "2026-12-01T00:00:00+00:00"
