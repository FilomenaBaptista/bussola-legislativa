"""Testes dos endpoints de extração (sem rede): janelas, filtros, raw e re-execução."""

import json
from datetime import date

import pytest
import requests

from src.extract import endpoints as ep
from src.extract.client import ClienteCamara
from src.extract.raw import ArmazemRaw
from tests.fakes import FakeResposta, FakeSessao, fixture, ok

INICIO, FIM = date(2026, 11, 27), date(2026, 12, 3)


def paginado(url, params, n):
    return ok(fixture(f"paginado_p{params['pagina']}.json"))


def montar(tmp_path, roteador=paginado, force=False):
    sessao = FakeSessao(roteador)
    cliente = ClienteCamara(
        "http://x/api/v2", sessao=sessao, pausa_s=0, dormir=lambda s: None
    )
    ctx = ep.Contexto(
        cliente, ArmazemRaw(tmp_path), force=force, hoje=date(2026, 12, 5)
    )
    return ctx, sessao


def ficheiros(tmp_path):
    return sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.json"))


def test_votacoes_data_fim_e_exclusiva_envia_fim_mais_um_dia(tmp_path):
    ctx, sessao = montar(tmp_path)
    ep.extrair_votacoes(ctx, INICIO, FIM)
    for params in sessao.parametros:
        assert params["dataInicio"] == "2026-11-27"
        assert params["dataFim"] == "2026-12-04"  # 03 + 1
    # os ficheiros usam a janela pedida pela utilizadora, não a enviada à API
    assert ficheiros(tmp_path) == [
        "votacoes/2026-11-27/votacoes_2026-11-27_2026-12-03_p1.json",
        "votacoes/2026-11-27/votacoes_2026-11-27_2026-12-03_p2.json",
    ]


def test_votacoes_devolve_ids_como_texto(tmp_path):
    ctx, _ = montar(tmp_path)
    resumo, ids = ep.extrair_votacoes(ctx, INICIO, FIM)
    assert ids == ["1", "2", "3"]
    assert (resumo.paginas_gravadas, resumo.registos) == (2, 3)


def test_proposicoes_filtra_tipo_no_servidor_e_fim_inclusivo(tmp_path):
    def rota(url, params, n):
        return (
            ok(fixture("vazio.json"))
            if params["siglaTipo"] == "PEC"
            else paginado(url, params, n)
        )

    ctx, sessao = montar(tmp_path, rota)
    resumo = ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL", "PEC"))
    assert [p["siglaTipo"] for p in sessao.parametros] == ["PL", "PL", "PEC"]
    for p in sessao.parametros:
        assert p["dataApresentacaoInicio"] == "2026-11-27"
        assert p["dataApresentacaoFim"] == "2026-12-03"  # inclusivo: sem +1
    assert (resumo.paginas_gravadas, resumo.registos) == (3, 3)
    # PEC sem resultados também fica registada (prova de que foi consultada)
    assert (
        "proposicoes/2026-11-27/proposicoes_PEC_2026-11-27_2026-12-03_p1.json"
        in ficheiros(tmp_path)
    )


def test_raw_guarda_url_parametros_e_timestamp(tmp_path):
    ctx, _ = montar(tmp_path)
    ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL",))
    doc = json.loads(next(tmp_path.rglob("*_p1.json")).read_text(encoding="utf-8"))
    assert doc["meta"]["parametros"]["siglaTipo"] == "PL"
    assert doc["meta"]["pagina"] == 1
    assert doc["meta"]["url"] and doc["meta"]["extraido_em"]


def test_reexecucao_nao_repete_paginas_ja_gravadas(tmp_path):
    ctx, sessao = montar(tmp_path)
    ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL",))
    assert len(sessao.chamadas) == 2
    resumo = ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL",))
    assert len(sessao.chamadas) == 2  # nenhum pedido novo
    assert (resumo.paginas_gravadas, resumo.paginas_puladas, resumo.registos) == (
        0,
        2,
        3,
    )


def test_retoma_extracao_interrompida(tmp_path):
    ctx, _ = montar(tmp_path)
    ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL",))
    (
        tmp_path / "proposicoes/2026-11-27/proposicoes_PL_2026-11-27_2026-12-03_p2.json"
    ).unlink()
    ctx2, sessao2 = montar(tmp_path)
    resumo = ep.extrair_proposicoes(ctx2, INICIO, FIM, ("PL",))
    assert [p["pagina"] for p in sessao2.parametros] == [2]  # só a que faltava
    assert (resumo.paginas_gravadas, resumo.paginas_puladas) == (1, 1)


def test_force_refaz_tudo(tmp_path):
    ctx, _ = montar(tmp_path)
    ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL",))
    ctx2, sessao2 = montar(tmp_path, force=True)
    resumo = ep.extrair_proposicoes(ctx2, INICIO, FIM, ("PL",))
    assert len(sessao2.chamadas) == 2
    assert (resumo.paginas_gravadas, resumo.paginas_puladas) == (2, 0)


def test_partidos_usam_pasta_do_dia_do_snapshot(tmp_path):
    ctx, _ = montar(tmp_path)
    ep.extrair_partidos(ctx)
    assert "partidos/2026-12-05/partidos_snapshot_p1.json" in ficheiros(tmp_path)


def test_detalhe_votacoes_um_ficheiro_por_id_e_retoma(tmp_path):
    ctx, sessao = montar(tmp_path, lambda u, p, n: ok(fixture("votacao_detalhe.json")))
    resumo = ep.extrair_detalhes_votacoes(
        ctx, ["2633467-12", "2633467-13"], INICIO, FIM
    )
    assert [c[0].rsplit("/", 1)[1] for c in sessao.chamadas] == [
        "2633467-12",
        "2633467-13",
    ]
    assert (
        "votacoes_detalhe/2026-11-27/votacoes_detalhe_2026-11-27_2026-12-03_2633467-12_p1.json"
        in ficheiros(tmp_path)
    )
    assert resumo.paginas_gravadas == 2
    resumo2 = ep.extrair_detalhes_votacoes(
        ctx, ["2633467-12", "2633467-13"], INICIO, FIM
    )
    assert len(sessao.chamadas) == 2
    assert resumo2.paginas_puladas == 2


def test_detalhe_404_e_ausente_e_outros_4xx_sao_falha(tmp_path):
    def rota(url, params, n):
        if url.endswith("/a-1"):
            return FakeResposta(404)
        if url.endswith("/b-2"):
            return FakeResposta(400)
        return ok(fixture("votacao_detalhe.json"))

    ctx, _ = montar(tmp_path, rota)
    resumo = ep.extrair_detalhes_votacoes(ctx, ["a-1", "b-2", "c-3"], INICIO, FIM)
    assert resumo.ausentes == ["a-1"]
    assert len(resumo.falhas) == 1 and resumo.falhas[0].startswith("b-2")
    assert resumo.paginas_gravadas == 1  # só c-3


def test_meses_referencia():
    assert ep.meses_referencia(date(2026, 12, 3), 2) == [(2026, 11), (2026, 12)]
    assert ep.meses_referencia(date(2026, 1, 15), 2) == [(2025, 12), (2026, 1)]
    assert ep.meses_referencia(date(2026, 5, 1), 1) == [(2026, 5)]


def test_despesas_limitadas_a_meses_e_a_deputados(tmp_path):
    ctx, sessao = montar(tmp_path, lambda u, p, n: ok(fixture("vazio.json")))
    resumo = ep.extrair_despesas(ctx, [50, 10, 30, 20, 40], FIM, meses=2, limite=2)
    chamadas = [
        (c[0].split("/")[-2], c[1]["ano"], c[1]["mes"]) for c in sessao.chamadas
    ]
    assert chamadas == [
        ("10", 2026, 11),
        ("20", 2026, 11),
        ("10", 2026, 12),
        ("20", 2026, 12),
    ]
    assert resumo.paginas_gravadas == 4
    assert "despesas/2026-11-01/despesas_2026-11_dep10_p1.json" in ficheiros(tmp_path)


def test_falha_num_deputado_nao_aborta_os_restantes(tmp_path):
    def rota(url, params, n):
        return (
            FakeResposta(404) if "/deputados/2/" in url else ok(fixture("vazio.json"))
        )

    ctx, _ = montar(tmp_path, rota)
    resumo = ep.extrair_despesas(ctx, [1, 2, 3], FIM, meses=1)
    assert resumo.paginas_gravadas == 2
    assert len(resumo.falhas) == 1 and resumo.falhas[0].startswith("2 ")


def test_falha_de_um_tipo_de_proposicao_nao_aborta_os_outros(tmp_path):
    def rota(url, params, n):
        if params["siglaTipo"] == "PL":
            raise requests.Timeout("lento")
        return ok(fixture("vazio.json"))

    ctx, _ = montar(tmp_path, rota)
    ctx.cliente.max_tentativas = 1
    resumo = ep.extrair_proposicoes(ctx, INICIO, FIM, ("PL", "PLP"))
    assert resumo.falhas == ["PL: Timeout"]
    assert resumo.paginas_gravadas == 1


@pytest.mark.parametrize(
    "inicio,fim",
    [(date(2026, 12, 3), date(2026, 11, 27)), (date(2026, 1, 1), date(2026, 3, 1))],
)
def test_janela_invalida_e_recusada(tmp_path, inicio, fim):
    ctx, sessao = montar(tmp_path)
    with pytest.raises(ValueError):
        ep.extrair_proposicoes(ctx, inicio, fim, ("PL",))
    assert sessao.chamadas == []
