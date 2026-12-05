"""Rotina diária: janela, despesas, bloqueio, orquestração (fakes) e SQL de alertas."""

import argparse
import contextlib
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from src import incremental as inc
from src import pipeline as pl
from src.load import postgres as pg

HOJE = date(2026, 12, 5)


# ---------------------------------------------------------------- janela


def test_primeira_execucao_usa_7_dias():
    assert inc.calcular_janela(None, HOJE) == (date(2026, 11, 29), HOJE)


def test_janela_e_ultima_carga_menos_2_dias_ate_hoje():
    assert inc.calcular_janela(date(2026, 12, 4), HOJE) == (date(2026, 12, 2), HOJE)
    assert inc.calcular_janela(HOJE, HOJE) == (date(2026, 12, 3), HOJE)


def test_janela_tem_limite_de_31_dias():
    inicio, fim = inc.calcular_janela(date(2026, 6, 1), HOJE)
    assert fim == HOJE and (fim - inicio).days + 1 == 31


def test_ultima_carga_no_futuro_nao_inverte_a_janela():
    inicio, fim = inc.calcular_janela(HOJE + timedelta(days=3), HOJE)
    assert inicio <= fim == HOJE


def test_hoje_usa_o_fuso_de_brasilia():
    # 01:30 UTC de 6/12 ainda é 5/12 em Brasília (UTC-3)
    assert inc.hoje_brasilia(datetime(2026, 12, 6, 1, 30, tzinfo=UTC)) == HOJE


def test_despesas_so_no_dia_1_ou_com_flag():
    assert inc.extrair_despesas_hoje(date(2026, 12, 1), 2, False)
    assert not inc.extrair_despesas_hoje(HOJE, 2, False)
    assert inc.extrair_despesas_hoje(HOJE, 2, True)
    assert not inc.extrair_despesas_hoje(date(2026, 12, 1), 0, True)


# ---------------------------------------------------------------- bloqueio


def test_bloqueio_impede_segunda_execucao_e_e_libertado(tmp_path):
    f = tmp_path / "run.lock"
    with inc.Bloqueio(f):
        assert f.exists()
        with pytest.raises(inc.BloqueioOcupado), inc.Bloqueio(f):
            pass
        assert f.exists()  # o 2.º não apaga o bloqueio do 1.º
    assert not f.exists()
    with inc.Bloqueio(f):  # volta a ser possível
        pass


def test_bloqueio_libertado_mesmo_com_erro(tmp_path):
    f = tmp_path / "run.lock"
    with pytest.raises(RuntimeError), inc.Bloqueio(f):
        raise RuntimeError("falhou")
    assert not f.exists()


def test_bloqueio_antigo_e_substituido(tmp_path):
    f = tmp_path / "run.lock"
    f.write_text("pid=1")
    mais_tarde = datetime.now(UTC) + timedelta(hours=7)
    with inc.Bloqueio(f, agora=lambda: mais_tarde):
        assert f.exists()
    assert not f.exists()


# ---------------------------------------------------------------- orquestração


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    chamadas, logs = [], []

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(pl.pg, "conectar", lambda url: Conn())
    monkeypatch.setattr(pl.pg, "ultima_carga", lambda c: date(2026, 12, 4))
    monkeypatch.setattr(pl.pg, "registar_log", lambda c, **k: logs.append(k))
    monkeypatch.setattr(pl.pg, "contar_alertas_pendentes", lambda c: 3)
    monkeypatch.setattr(pl.inc, "hoje_brasilia", lambda *a: HOJE)

    def extrair(ns, cfg):
        chamadas.append(("extract", ns.inicio, ns.fim, tuple(ns.recursos)))
        return 0, [SimpleNamespace(registos=10, falhas=[])]

    def transformar(i, f, cfg, sem_db):
        chamadas.append(("transform", sem_db))
        return [SimpleNamespace(lidos=10)]

    def carregar(cfg):
        chamadas.append(("load",))
        return [SimpleNamespace(inseridas=4, atualizadas=1)]

    def classificar(lote, cfg):
        chamadas.append(("classify", lote))
        return {"classificadas": 4, "tokens": 100, "custo_usd": 0.000002}

    monkeypatch.setattr(pl, "_extrair", extrair)
    monkeypatch.setattr(pl, "_transformar", transformar)
    monkeypatch.setattr(pl, "_carregar", carregar)
    monkeypatch.setattr(pl, "classificar_pendentes", classificar)
    cfg = SimpleNamespace(
        database_url="x", meses_despesas=2, processado_dir=tmp_path / "processado"
    )
    return cfg, chamadas, logs


def _args(**k):
    return argparse.Namespace(incremental=True, despesas=False, **k)


def test_run_executa_as_etapas_pela_ordem_e_resume(fakes, caplog):
    cfg, chamadas, logs = fakes
    with caplog.at_level("INFO", logger="pipeline"):
        assert pl.rotina_incremental(_args(), cfg) == 0
    assert [c[0] for c in chamadas] == ["extract", "transform", "load", "classify"]
    assert chamadas[0][1:] == (
        date(2026, 12, 2),
        HOJE,
        ("partidos", "deputados", "proposicoes", "votacoes"),
    )
    assert [(x["etapa"], x["estado"]) for x in logs] == [("extract", "ok")]
    resumo = next(r.message for r in caplog.records if r.message.startswith("RESUMO"))
    assert "lidos=10" in resumo and "novos=4" in resumo and "classificados=4" in resumo
    assert "custo=US$ 0.000002" in resumo and "alertas pendentes=3" in resumo
    assert not (cfg.processado_dir.parent / "run.lock").exists()


def test_run_inclui_despesas_com_flag(fakes):
    cfg, chamadas, _ = fakes
    assert pl.rotina_incremental(_args_desp(), cfg) == 0
    assert "despesas" in chamadas[0][3]


def _args_desp():
    return argparse.Namespace(incremental=True, despesas=True)


def test_run_para_se_o_extract_tem_falhas_e_nao_carrega(fakes, monkeypatch):
    cfg, chamadas, logs = fakes
    monkeypatch.setattr(
        pl, "_extrair", lambda ns, c: (1, [SimpleNamespace(registos=5, falhas=["x"])])
    )
    assert pl.rotina_incremental(_args(), cfg) == 1
    assert chamadas == []  # nada de transform/load/classify
    assert logs[0]["etapa"] == "extract" and logs[0]["estado"] == "erro"


def test_run_etapa_com_erro_regista_e_sai_com_2(fakes, monkeypatch):
    cfg, chamadas, logs = fakes

    def mau(cfg):
        raise pl.pg.ErroCarga("tabela x: lote 1 revertido")

    monkeypatch.setattr(pl, "_carregar", mau)
    assert pl.rotina_incremental(_args(), cfg) == 2
    assert [c[0] for c in chamadas] == ["extract", "transform"]  # classify não corre
    erro = logs[-1]
    assert erro["etapa"] == "load" and erro["estado"] == "erro"
    assert "revertido" in erro["mensagem"]


def test_run_com_bloqueio_ocupado_sai_com_3(fakes):
    cfg, chamadas, _ = fakes
    with inc.Bloqueio(cfg.processado_dir.parent / "run.lock"):
        assert pl.rotina_incremental(_args(), cfg) == pl.SAIDA_BLOQUEADO
    assert chamadas == []


def test_erro_da_base_nao_expoe_o_texto_do_driver():
    class E(pg.psycopg2.Error):
        pass

    assert pl._texto_erro(E("host=segredo.supabase.co password=abc")) == "E"


def test_parser_run_exige_incremental():
    p = pl.construir_parser()
    assert p.parse_args(["run", "--incremental", "--despesas"]).despesas is True
    with pytest.raises(SystemExit):
        p.parse_args(["run"])
    assert p.parse_args(["marcar-alertadas", "--ids", "1", "2"]).ids == [1, 2]
    with pytest.raises(SystemExit):
        p.parse_args(["marcar-alertadas"])


# ---------------------------------------------------------------- SQL de alertas


def test_view_de_alertas_filtra_critico_alta_e_nao_alertado():
    from src.config import RAIZ

    sql = (RAIZ / "sql" / "09_alertas.sql").read_text(encoding="utf-8")
    codigo = "\n".join(linha.split("--")[0] for linha in sql.splitlines())
    assert "CREATE OR REPLACE VIEW vw_alertas_pendentes" in codigo
    for parte in (
        "t.critico",
        "p.tema_confianca = 'alta'",
        "p.alertado_em IS NULL",
        "https://www.camara.leg.br/propostas-legislativas/' || p.id",
        "300",
    ):
        assert parte in codigo
    assert not any(p in codigo.upper() for p in ("DROP ", "TRUNCATE", "DELETE "))


def test_marcar_alertadas_so_atualiza_as_ainda_nao_alertadas(monkeypatch):
    assert "alertado_em IS NULL" in pg.SQL_MARCAR_ALERTADAS
    assert "id = ANY(%s)" in pg.SQL_MARCAR_ALERTADAS
    assert "WHERE" in pg.SQL_MARCAR_ALERTADAS.upper()

    visto = {}

    class Cur:
        def execute(self, sql, params):
            visto.update(sql=sql, params=params)

        def fetchall(self):
            return [(7,), (3,)]

    class Conn(contextlib.AbstractContextManager):
        def __exit__(self, *a):
            return False

        def cursor(self):
            return contextlib.nullcontext(Cur())

    assert pg.marcar_alertadas(Conn(), [3, 7, 9]) == [3, 7]
    assert visto["params"] == ([3, 7, 9],)
    assert pg.marcar_alertadas(Conn(), []) == []


# ---------------------------------------------------------------- classify sem chave


def test_classify_sem_pendentes_nao_exige_a_chave(monkeypatch):
    import numpy as np

    class Lig:
        reconexoes = 0

        def __init__(self, url):
            pass

        def chamar(self, fn, *a, **k):
            if fn is pl.pg.ler_embeddings_temas:
                return [{"vetor": [1.0, 0.0]}]
            if fn is pl.pg.ler_proposicoes_pendentes:
                return []
            return None  # registar_log

        def fechar(self):
            pass

    monkeypatch.setattr(pl.pg, "LigacaoResiliente", Lig)
    cfg = SimpleNamespace(
        database_url="x",
        openai_api_key=None,  # sem chave
        modelo_embedding="m",
        preco_embedding_usd_milhao=0.02,
        confianca_alta_margem=0.05,
        confianca_media_margem=0.02,
    )
    r = pl.classificar_pendentes(100, cfg)
    assert r["classificadas"] == 0 and r["custo_usd"] == 0
    assert np is not None


def test_classify_com_pendentes_sem_embedding_e_sem_chave_falha_sem_expor_nada(
    monkeypatch,
):
    class Lig:
        reconexoes = 0

        def __init__(self, url):
            pass

        def chamar(self, fn, *a, **k):
            if fn is pl.pg.ler_embeddings_temas:
                return [{"id": 1, "vetor": [1.0, 0.0]}]
            return [{"id": 5, "sigla_tipo": "PL", "ementa": "x", "embedding": None}]

        def fechar(self):
            pass

    monkeypatch.setattr(pl.pg, "LigacaoResiliente", Lig)
    cfg = SimpleNamespace(database_url="x", openai_api_key=None, modelo_embedding="m")
    with pytest.raises(pl.emb.ErroEmbeddings, match="OPENAI_API_KEY"):
        pl.classificar_pendentes(100, cfg)


def test_embeber_pendentes_sem_cliente_so_funciona_se_todas_tem_embedding():
    from src.ai import embeddings as emb

    ok, tokens = emb.embeber_pendentes([{"embedding": [0.1], "ementa": "x"}], None)
    assert ok == [[0.1]] and tokens == 0
    with pytest.raises(emb.ErroEmbeddings):
        emb.embeber_pendentes([{"embedding": None, "ementa": "x"}], None)


# ---------------------------------------------------------------- SQL 09 / 10 e workflow


def _codigo_sql(nome):
    from src.config import RAIZ

    texto = (RAIZ / "sql" / nome).read_text(encoding="utf-8")
    return "\n".join(linha.split("--")[0] for linha in texto.splitlines())


def test_view_de_alertas_limita_aos_ultimos_14_dias():
    assert "p.data_apresentacao >=" in _codigo_sql("09_alertas.sql")
    assert "- 14" in _codigo_sql("09_alertas.sql")


def test_sql_09_funcao_security_definer_e_view_de_ingestao():
    c = _codigo_sql("09_alertas.sql")
    assert "FUNCTION marcar_alertadas(ids integer[])" in c
    assert "SECURITY DEFINER" in c and "SET search_path" in c
    assert "alertado_em IS NULL" in c
    assert "CREATE OR REPLACE VIEW vw_ingestao_ultima" in c
    assert "DISTINCT ON (etapa)" in c
    assert "FROM PUBLIC" in c and "'anon'" in c  # fecha a API pública do Supabase


def test_sql_10_papel_minimo_privilegio_sem_password_nem_acesso_a_tabelas():
    c = _codigo_sql("10_papel_n8n.sql")
    assert "CREATE ROLE n8n_alertas LOGIN" in c and "NOSUPERUSER" in c
    assert "PASSWORD" not in c.upper()  # nenhuma password (nem placeholder) em código
    assert (
        "GRANT SELECT ON vw_alertas_pendentes, vw_ingestao_ultima TO n8n_alertas" in c
    )
    assert "GRANT EXECUTE ON FUNCTION marcar_alertadas(integer[]) TO n8n_alertas" in c
    grants = [ln for ln in c.splitlines() if ln.strip().upper().startswith("GRANT")]
    assert len(grants) == 3
    assert not any("proposicoes" in g or "ALL TABLES" in g for g in grants)
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM n8n_alertas" in c


def test_workflow_diario():
    from src.config import RAIZ

    w = (RAIZ / ".github/workflows/pipeline_diario.yml").read_text(encoding="utf-8")
    for parte in (
        'cron: "0 9 * * *"',
        "workflow_dispatch:",
        'python-version: "3.11"',
        "pip install -r requirements.txt",
        "python -m src.pipeline run --incremental",
        "secrets.DATABASE_URL",
        "secrets.OPENAI_API_KEY",
        "path: data/raw",
        "retention-days: 30",
    ):
        assert parte in w
    assert "sk-" not in w and "postgresql://" not in w
