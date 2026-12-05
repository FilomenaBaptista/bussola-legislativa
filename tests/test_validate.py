"""Regras de qualidade (spec §5.2): uma por teste, com fixtures em memória."""

import json
from datetime import date

import pandas as pd

from src.transform import normalize as nz
from src.transform import validate as vd

HOJE = date(2026, 12, 5)


def reg(dados, extraido="2026-12-01T10:00:00+00:00", meta=None, origem="a.json"):
    return nz.Registo(dados, origem, extraido, meta or {})


def prop(id, ementa="Dispõe sobre algo.", data="2026-11-27T07:33", **extra):
    return reg(
        {"id": id, "siglaTipo": "PL", "ementa": ementa, "dataApresentacao": data},
        **extra,
    )


def validar_props(registos):
    return vd.validar_proposicoes(nz.normalizar_proposicoes(registos), HOJE)


def motivos(res):
    return res.resumo.motivos


def test_proposicao_valida_passa():
    res = validar_props([prop(1)])
    assert (res.resumo.lidos, res.resumo.validos, res.resumo.quarentena) == (1, 1, 0)


def test_ementa_vazia_ou_so_espacos_vai_para_quarentena():
    res = validar_props(
        [prop(1, ementa=""), prop(2, ementa="   "), prop(3, ementa=None), prop(4)]
    )
    assert motivos(res) == {"campo_obrigatorio_nulo:ementa": 3}
    assert list(res.validos["id"]) == [4]


def test_chave_nula_vai_para_quarentena():
    res = validar_props(
        [
            reg(
                {
                    "id": None,
                    "siglaTipo": "PL",
                    "ementa": "x",
                    "dataApresentacao": "2026-11-27T07:33",
                }
            )
        ]
    )
    assert motivos(res) == {"chave_nula:id": 1}


def test_data_obrigatoria_e_data_invalida():
    res = validar_props([prop(1, data=None), prop(2, data="lixo")])
    assert motivos(res) == {"campo_obrigatorio_nulo:data_apresentacao": 2}


def test_data_fora_do_intervalo_antes_de_2019_e_no_futuro():
    res = validar_props(
        [
            prop(1, data="2018-12-31T23:59"),
            prop(2, data="2019-01-01T00:00"),  # limite inferior inclusivo
            prop(3, data="2026-12-05T23:59"),  # hoje (inclusivo)
            prop(4, data="2026-12-06T00:00"),  # amanhã
        ]
    )
    assert motivos(res) == {"data_fora_intervalo:data_apresentacao": 2}
    assert list(res.validos["id"]) == [2, 3]


def test_duplicados_por_id_mantem_o_mais_recente():
    res = validar_props(
        [
            prop(1, ementa="antiga", extraido="2026-12-01T00:00:00+00:00"),
            prop(1, ementa="nova", extraido="2026-12-03T00:00:00+00:00"),
            prop(1, ementa="meio", extraido="2026-12-02T00:00:00+00:00"),
        ]
    )
    assert res.resumo.duplicados == 2
    assert list(res.validos["ementa"]) == ["nova"]


def test_ano_zero_nao_conta_como_duplicado_so_o_id_conta():
    # 'ano = 0' em muitas proposições: a chave é o id, não (tipo, numero, ano)
    a = reg(
        {
            "id": 1,
            "siglaTipo": "PL",
            "numero": 5,
            "ano": 0,
            "ementa": "x",
            "dataApresentacao": "2026-11-27T07:33",
        }
    )
    b = reg(
        {
            "id": 2,
            "siglaTipo": "PL",
            "numero": 5,
            "ano": 0,
            "ementa": "y",
            "dataApresentacao": "2026-11-27T07:33",
        }
    )
    res = validar_props([a, b])
    assert res.resumo.duplicados == 0 and res.resumo.validos == 2


def test_identidade_lidos_validos_quarentena_duplicados():
    res = validar_props(
        [prop(1), prop(1), prop(2, ementa=""), prop(3, data="2001-01-01T00:00")]
    )
    r = res.resumo
    assert r.lidos == r.validos + r.quarentena + r.duplicados == 4


# --------------------------------------------------------------- despesas


def desp(
    cod="100",
    valor=10.0,
    dep="7",
    liquido=-10.0,
    data="2026-11-05T00:00:00",
    extraido="2026-12-01T00:00:00+00:00",
):
    meta = {
        "url": f"https://x/api/v2/deputados/{dep}/despesas?ano=2026&mes=11",
        "parametros": {"ano": 2026, "mes": 11},
    }
    return reg(
        {
            "codDocumento": cod,
            "valorDocumento": valor,
            "valorLiquido": liquido,
            "valorGlosa": 0.0,
            "dataDocumento": data,
        },
        meta=meta,
        extraido=extraido,
    )


def validar_desp(registos, deputados=(7,)):
    return vd.validar_despesas(nz.normalizar_despesas(registos), deputados, HOJE)


def test_valor_documento_tem_de_ser_positivo():
    res = validar_desp([desp("1", valor=0), desp("2", valor=-5), desp("3", valor=0.01)])
    assert motivos(res) == {"valor_nao_positivo:valor_documento": 2}
    assert list(res.validos["cod_documento"]) == ["3"]


def test_valor_liquido_negativo_nao_e_rejeitado():
    res = validar_desp([desp("1", valor=320.1, liquido=-320.1)])
    assert res.resumo.validos == 1
    assert res.validos["valor_liquido"][0] == -320.1


def test_cod_documento_vazio_nulo_ou_zero_vai_para_quarentena():
    res = validar_desp([desp("0"), desp(""), desp(None), desp("  "), desp("10")])
    assert motivos(res) == {"cod_documento_invalido": 4}
    assert list(res.validos["cod_documento"]) == ["10"]


def test_despesas_sem_cod_nao_sao_fundidas_como_duplicadas():
    # várias linhas com cod '0' do mesmo deputado: cada uma vai para a quarentena
    res = validar_desp([desp("0", valor=1), desp("0", valor=2), desp("0", valor=3)])
    assert res.resumo.quarentena == 3 and res.resumo.duplicados == 0


def test_despesas_duplicadas_por_deputado_e_cod_documento():
    res = validar_desp(
        [
            desp("5", valor=10, extraido="2026-12-01T00:00:00+00:00"),
            desp("5", valor=99, extraido="2026-12-02T00:00:00+00:00"),
            desp("5", valor=10, dep="8"),  # outro deputado: não é duplicado
        ],
        deputados=(7, 8),
    )
    assert res.resumo.duplicados == 1
    assert sorted(res.validos["valor_documento"]) == [10, 99]


def test_deputado_inexistente_vai_para_quarentena_por_integridade():
    res = validar_desp([desp("1", dep="7"), desp("2", dep="999")])
    assert motivos(res) == {"integridade_referencial:deputado_id": 1}


def test_data_documento_pode_ser_nula_mas_nao_absurda():
    res = validar_desp(
        [desp("1", data=None), desp("2", data="2010-05-05T00:00:00"), desp("3")]
    )
    assert motivos(res) == {"data_fora_intervalo:data_documento": 1}
    assert res.resumo.validos == 2


# ----------------------------------------------- integridade e demais recursos


def test_deputado_com_partido_inexistente_vai_para_quarentena():
    df = nz.normalizar_deputados(
        [
            reg({"id": 1, "nome": "A", "uriPartido": "https://x/partidos/10"}),
            reg({"id": 2, "nome": "B", "uriPartido": "https://x/partidos/99"}),
            reg(
                {"id": 3, "nome": "C", "uriPartido": None}
            ),  # sem partido: não é violação
        ]
    )
    res = vd.validar_deputados(df, {10})
    assert motivos(res) == {"integridade_referencial:partido_id": 1}
    assert list(res.validos["id"]) == [1, 3]


def test_votacao_sem_data_e_proposicao_afetada_de_votacao_inexistente():
    vot = nz.normalizar_votacoes(
        [reg({"id": "v-1", "data": "2026-12-02"}), reg({"id": "v-2", "data": None})]
    )
    rv = vd.validar_votacoes(vot, HOJE)
    assert motivos(rv) == {"campo_obrigatorio_nulo:data": 1}
    vp = nz.normalizar_votacoes_proposicoes(
        [
            reg({"id": "v-1", "proposicoesAfetadas": [{"id": 1}, {"id": 1}]}),
            reg({"id": "v-2", "proposicoesAfetadas": [{"id": 2}]}),
        ]
    )
    res = vd.validar_votacoes_proposicoes(vp, set(rv.validos["id"]))
    assert res.resumo.duplicados == 1
    assert motivos(res) == {"integridade_referencial:votacao_id": 1}


def test_partido_sem_sigla_vai_para_quarentena():
    res = vd.validar_partidos(
        nz.normalizar_partidos(
            [reg({"id": 1, "sigla": " "}), reg({"id": 2, "sigla": "X"})]
        )
    )
    assert motivos(res) == {"campo_obrigatorio_nulo:sigla": 1}


# --------------------------------------------------------------- quarentena


def test_quarentena_grava_motivo_e_registo_original_e_e_idempotente(tmp_path):
    res = validar_props([prop(1, ementa=""), prop(2)])
    destino = vd.gravar_quarentena(res, tmp_path, date(2026, 11, 27), date(2026, 12, 3))
    assert destino.name == "proposicoes_2026-11-27_2026-12-03.jsonl"
    linhas = [json.loads(x) for x in destino.read_text(encoding="utf-8").splitlines()]
    assert len(linhas) == 1
    assert linhas[0]["motivo"] == "campo_obrigatorio_nulo:ementa"
    assert linhas[0]["registro"]["id"] == 1 and linhas[0]["origem"] == "a.json"
    # segunda gravação da mesma janela: mesmo conteúdo, sem acumular
    vd.gravar_quarentena(res, tmp_path, date(2026, 11, 27), date(2026, 12, 3))
    assert len(destino.read_text(encoding="utf-8").splitlines()) == 1
    # janela sem problemas: remove o ficheiro desatualizado
    limpo = validar_props([prop(2)])
    assert (
        vd.gravar_quarentena(limpo, tmp_path, date(2026, 11, 27), date(2026, 12, 3))
        is None
    )
    assert not destino.exists()


def test_para_carga_remove_colunas_auxiliares():
    df = nz.normalizar_proposicoes([prop(1)])
    assert not set(vd.para_carga(df).columns) & set(nz.COLUNAS_AUXILIARES)
    assert isinstance(df, pd.DataFrame)
