"""Testes do cliente HTTP: paginação, retry, 429, timeout, 4xx."""

import pytest
import requests

from src.extract.client import MAX_PAGINAS, ClienteCamara, ErroExtracao
from tests.fakes import FakeResposta, FakeSessao, Relogio, fixture, ok

BASE = "http://x/api/v2"


def cliente(roteador, relogio=None, **kw):
    sessao = FakeSessao(roteador)
    relogio = relogio or Relogio()
    kw.setdefault("pausa_s", 0)
    return ClienteCamara(BASE, sessao=sessao, dormir=relogio, **kw), sessao, relogio


def roteador_paginado(url, params, n):
    return ok(fixture(f"paginado_p{params['pagina']}.json"))


def test_define_user_agent_e_timeout():
    c, sessao, _ = cliente(lambda u, p, n: ok(fixture("vazio.json")))
    c.get_json("/partidos")
    assert "bussola" in sessao.headers["User-Agent"]
    assert sessao.chamadas[0][2] == (5, 30)


def test_paginacao_segue_next_ate_esgotar():
    c, sessao, _ = cliente(roteador_paginado)
    paginas = list(c.paginar("/recurso", {"a": 1}))
    assert [p.numero for p in paginas] == [1, 2]
    assert [d["id"] for p in paginas for d in p.corpo["dados"]] == [1, 2, 3]
    assert sessao.parametros == [
        {"a": 1, "itens": 100, "pagina": 1},
        {"a": 1, "itens": 100, "pagina": 2},
    ]
    assert not any(p.do_cache for p in paginas)


def test_pagina_unica_sem_next_faz_um_pedido():
    c, sessao, _ = cliente(lambda u, p, n: ok(fixture("vazio.json")))
    assert len(list(c.paginar("/recurso"))) == 1
    assert len(sessao.chamadas) == 1


def test_cache_evita_http_mas_segue_links():
    guardado = {1: fixture("paginado_p1.json")}
    c, sessao, _ = cliente(roteador_paginado)
    paginas = list(c.paginar("/recurso", cache=guardado.get))
    assert [p.do_cache for p in paginas] == [True, False]
    assert len(sessao.chamadas) == 1  # só a página 2


def test_retry_em_5xx_com_backoff_exponencial():
    def rota(url, params, n):
        return FakeResposta(503) if n < 3 else ok(fixture("vazio.json"))

    c, sessao, relogio = cliente(rota)
    assert c.get_json("/x").corpo["dados"] == []
    assert len(sessao.chamadas) == 3
    assert relogio.esperas == [1.0, 2.0]


def test_429_respeita_retry_after():
    def rota(url, params, n):
        if n == 1:
            return FakeResposta(429, headers={"Retry-After": "7"})
        return ok(fixture("vazio.json"))

    c, sessao, relogio = cliente(rota)
    c.get_json("/x")
    assert len(sessao.chamadas) == 2
    assert relogio.esperas == [7.0]


def test_timeout_repete_e_recupera():
    def rota(url, params, n):
        if n == 1:
            raise requests.Timeout("lento")
        return ok(fixture("vazio.json"))

    c, sessao, relogio = cliente(rota)
    c.get_json("/x")
    assert len(sessao.chamadas) == 2
    assert relogio.esperas == [1.0]


def test_timeout_esgota_tentativas():
    def rota(url, params, n):
        raise requests.Timeout("lento")

    c, sessao, _ = cliente(rota, max_tentativas=3)
    with pytest.raises(requests.Timeout):
        c.get_json("/x")
    assert len(sessao.chamadas) == 3


def test_5xx_persistente_levanta_httperror():
    c, sessao, _ = cliente(lambda u, p, n: FakeResposta(500), max_tentativas=2)
    with pytest.raises(requests.HTTPError):
        c.get_json("/x")
    assert len(sessao.chamadas) == 2


@pytest.mark.parametrize("status", [400, 404])
def test_4xx_nao_repete(status):
    c, sessao, relogio = cliente(lambda u, p, n: FakeResposta(status))
    with pytest.raises(requests.HTTPError):
        c.get_json("/x")
    assert len(sessao.chamadas) == 1
    assert relogio.esperas == []


def test_pausa_entre_chamadas():
    c, _, relogio = cliente(lambda u, p, n: ok(fixture("vazio.json")), pausa_s=0.25)
    c.get_json("/x")
    c.get_json("/x")
    assert relogio.esperas == [0.25, 0.25]


def test_json_invalido_levanta_erro_extracao():
    c, _, _ = cliente(lambda u, p, n: FakeResposta(200, None))
    with pytest.raises(ErroExtracao):
        c.get_json("/x")


def test_resposta_sem_dados_levanta_erro_extracao():
    c, _, _ = cliente(lambda u, p, n: ok({"links": []}))
    with pytest.raises(ErroExtracao):
        c.get_json("/x")


def test_paginacao_infinita_aborta():
    corpo = fixture("paginado_p1.json")  # tem sempre 'next'
    c, sessao, _ = cliente(lambda u, p, n: ok(corpo))
    with pytest.raises(ErroExtracao):
        list(c.paginar("/x"))
    assert len(sessao.chamadas) == MAX_PAGINAS
