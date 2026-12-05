"""Carga no Postgres: SQL gerado, lotes/transações e idempotência (sem base real).

`execute_values` é substituído por um simulador em memória que aplica a
semântica de `ON CONFLICT DO UPDATE ... WHERE ... IS DISTINCT FROM` sobre as
mesmas `Tabela` do módulo. Prova a lógica do carregador (lotes, contagens,
rollback); a semântica real do Postgres é verificada na carga ao Supabase.
"""

import contextlib
import json

import psycopg2
import pytest

from src.config import Config, carregar_config
from src.load import postgres as pg


class BancoFalso:
    """Tabelas em memória: {tabela: {chave: linha}}."""

    def __init__(self):
        self.tabelas: dict[str, dict] = {}
        self.commits = 0
        self.rollbacks = 0
        self.falhar_no_lote: int | None = None
        self.lotes_vistos = 0

    def cursor(self):
        return contextlib.nullcontext()

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, tb):
        if tipo:
            self.rollbacks += 1
        else:
            self.commits += 1
        return False


@pytest.fixture
def banco(monkeypatch):
    b = BancoFalso()

    def falso_execute_values(cur, sql, valores, page_size, fetch):
        assert fetch is True and page_size == len(valores)
        nome = sql.split('"')[1]
        t = pg.TABELAS[nome]
        b.lotes_vistos += 1
        if b.falhar_no_lote == b.lotes_vistos:
            raise psycopg2.IntegrityError("falha simulada")
        tabela = b.tabelas.setdefault(nome, {})
        devolvidas = []
        for v in valores:
            linha = dict(zip(t.colunas, v, strict=True))
            chave = tuple(linha[c] for c in t.conflito)
            if chave not in tabela:
                tabela[chave] = linha
                devolvidas.append((True,))
            elif not t.atualizar:
                continue  # DO NOTHING
            elif any(tabela[chave][c] != linha[c] for c in t.atualizar):
                tabela[chave] = linha
                devolvidas.append((False,))
        return devolvidas

    monkeypatch.setattr(pg, "execute_values", falso_execute_values)
    return b


def partidos(n):
    return [
        {"id": i, "sigla": f"P{i}", "nome": f"Partido {i}", "uri": None}
        for i in range(n)
    ]


def test_sql_tem_on_conflict_update_com_guarda_e_sem_colunas_de_ia():
    sql = pg.construir_sql(pg.TABELAS["proposicoes"])
    assert 'ON CONFLICT ("id") DO UPDATE SET' in sql
    assert "IS DISTINCT FROM" in sql and "VALUES %s" in sql
    for coluna_ia in ("tema_id", "tema_score", "embedding", "classificado_em"):
        assert coluna_ia not in sql
    assert "atualizado_em = now()" in sql
    assert "embedding" not in pg.construir_sql(pg.TABELAS["temas"])


def test_sql_de_votacoes_proposicoes_e_do_nothing_e_despesas_usa_chave_composta():
    assert "DO NOTHING" in pg.construir_sql(pg.TABELAS["votacoes_proposicoes"])
    assert 'ON CONFLICT ("deputado_id", "cod_documento")' in pg.construir_sql(
        pg.TABELAS["despesas"]
    )


def test_sql_nao_tem_comandos_destrutivos():
    for t in pg.TABELAS.values():
        sql = pg.construir_sql(t).upper()
        assert not any(p in sql for p in ("DROP", "TRUNCATE", "DELETE"))


def test_identificador_invalido_e_recusado():
    with pytest.raises(ValueError):
        pg._ident('x"; DROP TABLE partidos; --')


def test_lotes_uma_transacao_por_lote(banco):
    r = pg.upsert(banco, pg.TABELAS["partidos"], partidos(1200), tamanho_lote=500)
    assert banco.lotes_vistos == 3 and banco.commits == 3
    assert (r.enviadas, r.inseridas, r.atualizadas, r.inalteradas) == (1200, 1200, 0, 0)


def test_upsert_idempotente_segunda_carga_nao_altera_nada(banco):
    t = pg.TABELAS["partidos"]
    pg.upsert(banco, t, partidos(10))
    segunda = pg.upsert(banco, t, partidos(10))
    assert (segunda.inseridas, segunda.atualizadas, segunda.inalteradas) == (0, 0, 10)
    assert len(banco.tabelas["partidos"]) == 10


def test_upsert_atualiza_so_o_que_mudou(banco):
    t = pg.TABELAS["partidos"]
    pg.upsert(banco, t, partidos(3))
    novas = partidos(3)
    novas[1]["nome"] = "Mudou"
    r = pg.upsert(banco, t, novas)
    assert (r.inseridas, r.atualizadas, r.inalteradas) == (0, 1, 2)
    assert banco.tabelas["partidos"][(1,)]["nome"] == "Mudou"


def test_do_nothing_nao_duplica(banco):
    t = pg.TABELAS["votacoes_proposicoes"]
    linhas = [{"votacao_id": "v", "proposicao_id": i} for i in range(4)]
    pg.upsert(banco, t, linhas)
    r = pg.upsert(banco, t, linhas)
    assert (r.inseridas, r.inalteradas) == (0, 4)
    assert len(banco.tabelas["votacoes_proposicoes"]) == 4


def test_falha_num_lote_faz_rollback_e_levanta_erro_claro(banco):
    banco.falhar_no_lote = 2
    with pytest.raises(pg.ErroCarga, match=r"partidos: lote 2 revertido"):
        pg.upsert(banco, pg.TABELAS["partidos"], partidos(1000), tamanho_lote=500)
    assert banco.commits == 1 and banco.rollbacks == 1
    assert len(banco.tabelas["partidos"]) == 500  # só o 1.º lote ficou


def test_ler_temas_do_yaml_sem_embedding_e_valida(tmp_path):
    f = tmp_path / "t.yaml"
    f.write_text(
        'temas:\n  - {nome: "Saúde", descricao: "", critico: true}\n  - {nome: "Outros"}\n',
        encoding="utf-8",
    )
    assert pg.ler_temas(f) == [
        {"nome": "Saúde", "descricao": "", "critico": True},
        {"nome": "Outros", "descricao": "", "critico": False},
    ]
    f.write_text('temas:\n  - {nome: "A"}\n  - {nome: "A"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="repetido"):
        pg.ler_temas(f)


def test_carregar_tudo_segue_a_ordem_do_spec_e_e_idempotente(banco, tmp_path):
    for nome in pg.ORDEM_CARGA:
        if nome == "temas":
            continue
        (tmp_path / f"{nome}.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "partidos.jsonl").write_text(
        "\n".join(json.dumps(p) for p in partidos(3)) + "\n", encoding="utf-8"
    )
    yaml_ = tmp_path / "temas.yaml"
    yaml_.write_text('temas:\n  - {nome: "Saúde", descricao: "d"}\n', encoding="utf-8")

    primeira = list(pg.carregar_tudo(banco, tmp_path, yaml_))
    assert [r.tabela for r in primeira] == list(pg.ORDEM_CARGA)
    assert [r.tabela for r in primeira][:3] == ["partidos", "deputados", "temas"]
    segunda = list(pg.carregar_tudo(banco, tmp_path, yaml_))
    assert all(r.inseridas == 0 and r.atualizadas == 0 for r in segunda)
    assert {r.tabela: r.enviadas for r in primeira} == {
        r.tabela: r.enviadas for r in segunda
    }


def test_carregar_tudo_falha_antes_de_tocar_na_base_se_faltar_processado(
    banco, tmp_path
):
    with pytest.raises(FileNotFoundError, match="transform"):
        list(pg.carregar_tudo(banco, tmp_path, tmp_path / "t.yaml"))
    assert banco.lotes_vistos == 0


# ------------------------------------------------------------------ segredos


def test_erro_de_ligacao_nao_vaza_a_url(monkeypatch):
    segredo = "postgresql://utilizador:SEGREDO123@db.exemplo.supabase.co:5432/postgres"

    def explode(url, **kw):
        raise psycopg2.OperationalError(f"could not connect to {url}")

    monkeypatch.setattr(pg.psycopg2, "connect", explode)
    with pytest.raises(pg.ErroLigacao) as info:
        pg.conectar(segredo)
    texto = str(info.value) + repr(info.value.__cause__) + repr(info.value.__context__)
    assert "SEGREDO123" not in str(info.value) and "supabase" not in str(info.value)
    assert info.value.__cause__ is None
    assert "OperationalError" in texto


def test_sem_database_url_da_erro_claro():
    with pytest.raises(pg.ErroLigacao, match="DATABASE_URL"):
        pg.conectar(None)


def test_config_nao_mostra_database_url_no_repr(monkeypatch):
    monkeypatch.setattr("src.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:SEGREDO123@h/db")
    cfg = carregar_config()
    assert (
        cfg.database_url
        and "SEGREDO123" not in repr(cfg)
        and "SEGREDO123" not in str(cfg)
    )
    assert isinstance(cfg, Config)


# ------------------------------------------------------------------ init-db


class LigacaoSql:
    def __init__(self, falhar_em=None):
        self.executados: list[str] = []
        self.falhar_em = falhar_em
        self.commits = self.rollbacks = 0

    def cursor(self):
        return self

    def execute(self, texto):
        if self.falhar_em and self.falhar_em in texto:
            raise psycopg2.ProgrammingError("erro simulado")
        self.executados.append(texto)

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, tb):
        if tipo:
            self.rollbacks += 1
        else:
            self.commits += 1
        return False


def test_aplicar_sql_por_ordem_de_nome_um_ficheiro_por_transacao(tmp_path):
    for nome in ("03_c.sql", "01_a.sql", "02_b.sql", "notas.txt", "x_nao.sql"):
        (tmp_path / nome).write_text(f"-- {nome}", encoding="utf-8")
    conn = LigacaoSql()
    assert pg.aplicar_sql(conn, tmp_path) == ["01_a.sql", "02_b.sql", "03_c.sql"]
    assert conn.executados == ["-- 01_a.sql", "-- 02_b.sql", "-- 03_c.sql"]
    assert conn.commits == 6  # cursor + ligação por ficheiro


def test_aplicar_sql_para_no_primeiro_erro_sem_vazar_nada(tmp_path):
    (tmp_path / "01_a.sql").write_text("OK", encoding="utf-8")
    (tmp_path / "02_b.sql").write_text("FALHA", encoding="utf-8")
    (tmp_path / "03_c.sql").write_text("OK", encoding="utf-8")
    conn = LigacaoSql(falhar_em="FALHA")
    with pytest.raises(pg.ErroCarga, match="02_b.sql: revertido"):
        pg.aplicar_sql(conn, tmp_path)
    assert conn.executados == ["OK"]


def test_sql_do_repositorio_e_idempotente_e_nao_destrutivo():
    from src.config import RAIZ

    ficheiros = sorted((RAIZ / "sql").glob("[0-9][0-9]_*.sql"))
    assert [f.name[:2] for f in ficheiros] == [
        "01",
        "02",
        "03",
        "04",
        "05",
        "06",
        "07",
        "08",
        "09",
        "10",
    ]
    for f in ficheiros:
        codigo = " ".join(
            linha.split("--")[0] for linha in f.read_text(encoding="utf-8").splitlines()
        ).upper()
        for proibido in ("DROP ", "TRUNCATE", "DELETE "):
            assert proibido not in codigo, f"{f.name}: {proibido}"
        sem_ok = codigo.replace("CREATE TABLE IF NOT EXISTS", "")
        assert "CREATE TABLE" not in sem_ok


def test_temas_yaml_do_repositorio_tem_17_temas_completos():
    from src.config import RAIZ

    temas = pg.ler_temas(RAIZ / "config" / "temas.yaml")
    assert len(temas) == 17 and temas[-1]["nome"] == "Outros"
    assert all(t["descricao"] for t in temas)
    assert {t["nome"] for t in temas if t["critico"]} == {
        "Tributário",
        "Trabalho e Previdência",
        "Tecnologia e IA",
        "Economia e Finanças",
    }
    assert not next(t for t in temas if t["nome"] == "Comunicações e Radiodifusão")[
        "critico"
    ]


# ------------------------------------------------------------ ligação resiliente


def test_ligacao_resiliente_reabre_e_repete_uma_vez(monkeypatch):
    abertas = []

    class Conn:
        def __init__(self):
            self.fechada = False

        def close(self):
            self.fechada = True

    def conectar(url):
        abertas.append(Conn())
        return abertas[-1]

    monkeypatch.setattr(pg, "conectar", conectar)
    lig = pg.LigacaoResiliente("x")
    tentativas = []

    def operacao(conn, valor):
        tentativas.append(conn)
        if len(tentativas) == 1:
            raise psycopg2.OperationalError("server closed the connection unexpectedly")
        return valor * 2

    assert lig.chamar(operacao, 21) == 42
    assert lig.reconexoes == 1 and len(abertas) == 2 and abertas[0].fechada
    assert tentativas[0] is abertas[0] and tentativas[1] is abertas[1]


def test_ligacao_resiliente_nao_esconde_a_segunda_falha_nem_erros_de_dados(monkeypatch):
    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(pg, "conectar", lambda url: Conn())
    lig = pg.LigacaoResiliente("x")

    def sempre_cai(conn):
        raise psycopg2.OperationalError("caiu")

    with pytest.raises(psycopg2.OperationalError):
        lig.chamar(sempre_cai)
    assert lig.reconexoes == 1  # tentou uma vez, não em ciclo

    def erro_de_dados(conn):
        raise psycopg2.IntegrityError("violação")

    with pytest.raises(psycopg2.IntegrityError):
        lig.chamar(erro_de_dados)
    assert lig.reconexoes == 1  # erros que não são de ligação não reabrem nada


def test_views_com_colunas_de_ia_so_sao_definidas_no_08():
    """Redefinir uma view com menos colunas falha; o init-db reaplica tudo."""
    from src.config import RAIZ

    def codigo(nome):
        texto = (RAIZ / "sql" / nome).read_text(encoding="utf-8")
        return "\n".join(linha.split("--")[0] for linha in texto.splitlines())

    for view in ("vw_proposicoes_por_tema_semana", "vw_qualidade_classificacao"):
        assert view not in codigo("03_views_indicadores.sql")
        assert f"CREATE OR REPLACE VIEW {view}" in codigo("08_views_confianca.sql")
    assert "tema_confianca" in codigo("08_views_confianca.sql")
