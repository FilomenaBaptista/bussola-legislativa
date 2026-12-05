"""Testes do CLI (parser e orquestração, sem rede)."""

from datetime import date

import pytest

from src import pipeline
from src.config import Config
from src.extract import client as cliente_mod
from tests.fakes import FakeSessao, fixture, ok


def cfg(tmp_path):
    return Config(
        api_base="http://x/api/v2",
        janela_dias=7,
        tipos_proposicao=("PL", "PEC"),
        meses_despesas=2,
        pausa_s=0,
        raw_dir=tmp_path / "raw",
        log_dir=tmp_path / "logs",
        log_nivel="INFO",
    )


def test_parser_aceita_inicio_fim_force():
    a = pipeline.construir_parser().parse_args(
        [
            "extract",
            "--inicio",
            "2026-11-27",
            "--fim",
            "2026-12-03",
            "--force",
            "--deputados-limite",
            "5",
        ]
    )
    assert (a.inicio, a.fim, a.force, a.deputados_limite) == (
        date(2026, 11, 27),
        date(2026, 12, 3),
        True,
        5,
    )
    assert a.recursos == list(pipeline.RECURSOS)


def test_parser_recusa_data_invalida():
    with pytest.raises(SystemExit):
        pipeline.construir_parser().parse_args(["extract", "--inicio", "27/11/2026"])


def test_extract_ponta_a_ponta_simulado(tmp_path, monkeypatch):
    def rota(url, params, n):
        if url.endswith("/proposicoes") and params["siglaTipo"] == "PEC":
            return ok(fixture("vazio.json"))
        if "/votacoes/" in url:
            return ok(fixture("votacao_detalhe.json"))
        if url.endswith("/deputados"):
            return ok({"dados": [{"id": 7}, {"id": 9}], "links": []})
        if url.endswith("/votacoes"):
            return ok({"dados": [{"id": "1-1"}], "links": []})
        return ok(fixture("vazio.json"))

    sessao = FakeSessao(rota)
    original = cliente_mod.ClienteCamara.__init__

    def init(self, base, **kw):
        original(self, base, **{**kw, "sessao": sessao, "dormir": lambda s: None})

    monkeypatch.setattr(cliente_mod.ClienteCamara, "__init__", init)
    args = pipeline.construir_parser().parse_args(
        [
            "extract",
            "--inicio",
            "2026-11-27",
            "--fim",
            "2026-12-03",
            "--deputados-limite",
            "1",
        ]
    )
    assert pipeline.extrair(args, cfg(tmp_path)) == 0
    urls = [u for u, _, _ in sessao.chamadas]
    assert sum("/deputados/7/despesas" in u for u in urls) == 2  # 2 meses
    assert not any("/deputados/9/despesas" in u for u in urls)  # limite=1
    assert any(u.endswith("/votacoes/1-1") for u in urls)  # detalhe


def test_janela_invalida_devolve_codigo_2(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "carregar_config", lambda: cfg(tmp_path))
    monkeypatch.setattr(pipeline, "configurar_logging", lambda *a, **k: None)
    assert (
        pipeline.main(["extract", "--inicio", "2026-12-03", "--fim", "2026-11-27"]) == 2
    )


def test_parser_transform_e_load():
    a = pipeline.construir_parser().parse_args(
        ["transform", "--inicio", "2026-11-27", "--fim", "2026-12-03", "--sem-db"]
    )
    assert (a.comando, a.inicio, a.fim, a.sem_db) == (
        "transform",
        date(2026, 11, 27),
        date(2026, 12, 3),
        True,
    )
    assert pipeline.construir_parser().parse_args(["load"]).comando == "load"


def test_transform_cli_sem_db_grava_processado(tmp_path):
    from tests.test_executar import cfg as cfg_transform
    from tests.test_executar import montar_raw

    montar_raw(tmp_path)
    c = cfg_transform(tmp_path)
    args = pipeline.construir_parser().parse_args(
        ["transform", "--inicio", "2026-11-27", "--fim", "2026-12-03", "--sem-db"]
    )
    assert pipeline.transformar(args, c) == 0
    assert (c.processado_dir / "partidos.jsonl").exists()


def test_transform_cli_sem_database_url_avisa_e_nao_falha(tmp_path):
    from tests.test_executar import cfg as cfg_transform
    from tests.test_executar import montar_raw

    montar_raw(tmp_path)
    args = pipeline.construir_parser().parse_args(
        ["transform", "--inicio", "2026-11-27", "--fim", "2026-12-03"]
    )
    assert pipeline.transformar(args, cfg_transform(tmp_path)) == 0  # database_url=None


def test_load_sem_processado_da_erro_2_sem_tocar_na_base(tmp_path, monkeypatch):
    from tests.test_executar import cfg as cfg_transform

    class Ligacao:
        def close(self):
            pass

    monkeypatch.setattr(pipeline.pg, "conectar", lambda url: Ligacao())
    monkeypatch.setattr(pipeline, "carregar_config", lambda: cfg_transform(tmp_path))
    assert pipeline.main(["load"]) == 2


def test_parser_init_db():
    assert pipeline.construir_parser().parse_args(["init-db"]).comando == "init-db"


def test_parser_classify_modos_exclusivos_e_amostra():
    p = pipeline.construir_parser()
    assert p.parse_args(["classify", "--limite", "10"]).limite == 10
    a = p.parse_args(["classify", "--tudo", "--lote", "50"])
    assert (a.tudo, a.lote) == (True, 50)
    assert p.parse_args(["classify", "--relatorio"]).relatorio is True
    with pytest.raises(SystemExit):
        p.parse_args(["classify"])  # exige um modo
    with pytest.raises(SystemExit):
        p.parse_args(["classify", "--limite", "10", "--tudo"])  # exclusivos
    am = p.parse_args(["amostra"])
    assert (am.nao_pdl, am.pdl, am.seed, am.sobrescrever) == (40, 10, 42, False)


def test_amostra_existente_da_erro_2_sem_traceback_nem_alterar_o_ficheiro(
    tmp_path, monkeypatch
):
    from tests.test_executar import cfg as cfg_base

    destino = tmp_path / "avaliacao" / "amostra.csv"
    destino.parent.mkdir()
    destino.write_text("preenchido", encoding="utf-8")
    c = cfg_base(tmp_path)
    object.__setattr__(c, "avaliacao_dir", destino.parent)

    class Ligacao:
        def close(self):
            pass

    linhas = [
        {
            "id": i,
            "sigla_tipo": "PDL" if i < 3 else "PL",
            "ementa": "x",
            "tema": "t",
            "score": 0.5,
            "margem": 0.1,
        }
        for i in range(60)
    ]
    monkeypatch.setattr(pipeline.pg, "conectar", lambda url: Ligacao())
    monkeypatch.setattr(pipeline.pg, "ler_classificadas", lambda conn: linhas)
    monkeypatch.setattr(pipeline, "carregar_config", lambda: c)
    assert pipeline.main(["amostra", "--nao-pdl", "5", "--pdl", "2"]) == 2
    assert destino.read_text(encoding="utf-8") == "preenchido"


def test_reclassify_recusa_temas_desatualizados_sem_chamar_api(tmp_path, monkeypatch):
    from tests.test_executar import cfg as cfg_base

    class Lig:
        def __init__(self, url):
            self.reconexoes = 0

        def chamar(self, f, *a, **k):
            return f(None, *a, **k)

        def fechar(self):
            pass

    monkeypatch.setattr(pipeline.pg, "LigacaoResiliente", Lig)
    monkeypatch.setattr(
        pipeline.pg,
        "ler_temas_db",
        lambda conn: [
            {
                "id": 1,
                "nome": "Saúde",
                "descricao": "nova",
                "descricao_hash": "velho",
                "tem_embedding": True,
            }
        ],
    )
    monkeypatch.setattr(pipeline, "carregar_config", lambda: cfg_base(tmp_path))
    assert (
        pipeline.main(["reclassify"]) == 2
    )  # pede load + embed-temas; nada foi recalculado
