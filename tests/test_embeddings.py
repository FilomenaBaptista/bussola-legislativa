"""Embeddings dos temas: normalização, hash e a regra de nunca recalcular (sem rede)."""

import pytest

from src.ai import embeddings as emb
from src.config import carregar_config

MODELO = "text-embedding-3-small"


class FalsoItem:
    def __init__(self, index, dim=emb.DIMENSOES):
        self.index = index
        self.embedding = [float(index + 1)] * dim


class FalsaResposta:
    def __init__(self, n, tokens=10, dim=emb.DIMENSOES, ordem_trocada=False):
        itens = [FalsoItem(i, dim) for i in range(n)]
        self.data = itens[::-1] if ordem_trocada else itens
        self.usage = type("U", (), {"total_tokens": tokens})()


class FalsoSdk:
    """Imita `cliente.embeddings.create(model=..., input=[...])`."""

    def __init__(self, **resposta):
        self.chamadas = []
        self.resposta = resposta
        self.embeddings = self

    def create(self, model, input):
        self.chamadas.append((model, list(input)))
        return FalsaResposta(len(input), **self.resposta)


def tema(i, nome="Saúde", descricao="SUS e vacinas.", h=None, tem=False):
    return {
        "id": i,
        "nome": nome,
        "descricao": descricao,
        "descricao_hash": h,
        "tem_embedding": tem,
    }


def test_normalizar_texto_troca_nbsp_e_colapsa_espacos_sem_mexer_no_resto():
    assert emb.normalizar_texto("nº\xa0200,\n\n de   2008 ") == "nº 200, de 2008"
    assert emb.normalizar_texto("ok") == "ok"
    assert emb.normalizar_texto("Lei nº?200") == "Lei nº?200"  # o '?' não é espaço


def test_texto_do_tema_e_nome_dois_pontos_descricao():
    assert emb.texto_tema("Saúde", "SUS\xa0e  vacinas.") == "Saúde: SUS e vacinas."


def test_hash_muda_com_texto_e_com_modelo_e_e_estavel():
    base = emb.hash_embedding(MODELO, "Saúde: SUS")
    assert base == emb.hash_embedding(MODELO, "Saúde: SUS")
    assert base != emb.hash_embedding(MODELO, "Saúde: SUS e vacinas")
    assert base != emb.hash_embedding("text-embedding-3-large", "Saúde: SUS")
    assert len(base) == 64


def test_custo_usd_a_dois_cêntimos_por_milhao():
    assert emb.custo_usd(1_000_000, 0.02) == pytest.approx(0.02)
    assert emb.custo_usd(900, 0.02) == pytest.approx(0.000018)


def test_vetor_para_pgvector():
    assert emb.vetor_para_pgvector([0.5, -1, 2.25]) == "[0.5,-1.0,2.25]"


def test_planear_sem_embedding_calcula_tudo():
    plano = emb.planear_temas([tema(1), tema(2, "Educação", "Escolas.")], MODELO)
    assert [a.nome for a in plano.a_calcular] == [
        "Saúde",
        "Educação",
    ] and plano.mantidos == 0


def test_planear_nao_recalcula_se_hash_igual_e_embedding_existe():
    h = emb.hash_embedding(MODELO, emb.texto_tema("Saúde", "SUS e vacinas."))
    plano = emb.planear_temas([tema(1, h=h, tem=True)], MODELO)
    assert plano.a_calcular == [] and plano.mantidos == 1


def test_planear_recalcula_se_descricao_mudou_ou_modelo_mudou_ou_embedding_falta():
    h_antigo = emb.hash_embedding(MODELO, emb.texto_tema("Saúde", "descrição antiga"))
    assert (
        len(emb.planear_temas([tema(1, h=h_antigo, tem=True)], MODELO).a_calcular) == 1
    )
    h = emb.hash_embedding(MODELO, emb.texto_tema("Saúde", "SUS e vacinas."))
    assert (
        len(emb.planear_temas([tema(1, h=h, tem=True)], "outro-modelo").a_calcular) == 1
    )
    assert len(emb.planear_temas([tema(1, h=h, tem=False)], MODELO).a_calcular) == 1


def test_planear_recusa_tema_sem_descricao():
    with pytest.raises(ValueError, match="sem descrição"):
        emb.planear_temas([tema(1, descricao="  ")], MODELO)


def test_calcular_temas_so_chama_a_api_para_os_em_falta_e_segunda_vez_nao_chama():
    sdk = FalsoSdk(tokens=42)
    cliente = emb.ClienteEmbeddings("chave-falsa", MODELO, cliente=sdk)
    temas = [tema(1), tema(2, "Educação", "Escolas.")]
    prontos, tokens = emb.calcular_temas(emb.planear_temas(temas, MODELO), cliente)
    assert tokens == 42 and len(sdk.chamadas) == 1
    assert sdk.chamadas[0][1] == ["Saúde: SUS e vacinas.", "Educação: Escolas."]
    assert [p.id for p in prontos] == [1, 2] and len(prontos[0].vetor) == emb.DIMENSOES

    # simula a base depois de gravar: hash + embedding presentes => nada a fazer
    gravados = [
        tema(p.id, p.nome, d, h=p.hash, tem=True)
        for p, d in zip(prontos, ["SUS e vacinas.", "Escolas."], strict=True)
    ]
    prontos2, tokens2 = emb.calcular_temas(emb.planear_temas(gravados, MODELO), cliente)
    assert (
        prontos2 == [] and tokens2 == 0 and len(sdk.chamadas) == 1
    )  # nenhuma chamada nova


def test_so_o_tema_alterado_e_recalculado():
    sdk = FalsoSdk()
    cliente = emb.ClienteEmbeddings("k", MODELO, cliente=sdk)
    h1 = emb.hash_embedding(MODELO, emb.texto_tema("Saúde", "SUS e vacinas."))
    temas = [
        tema(1, h=h1, tem=True),
        tema(2, "Educação", "Escolas, mudou.", h="antigo", tem=True),
    ]
    prontos, _ = emb.calcular_temas(emb.planear_temas(temas, MODELO), cliente)
    assert [p.id for p in prontos] == [2] and len(sdk.chamadas[0][1]) == 1


def test_resposta_fora_de_ordem_e_reordenada_por_index():
    sdk = FalsoSdk(ordem_trocada=True)
    lote = emb.ClienteEmbeddings("k", MODELO, cliente=sdk).gerar(["a", "b", "c"])
    assert [v[0] for v in lote.vetores] == [1.0, 2.0, 3.0]


def test_dimensao_errada_e_recusada():
    cliente = emb.ClienteEmbeddings("k", MODELO, cliente=FalsoSdk(dim=3))
    with pytest.raises(emb.ErroEmbeddings, match="dimensão"):
        cliente.gerar(["a"])


def test_lista_vazia_nao_chama_a_api():
    sdk = FalsoSdk()
    assert emb.ClienteEmbeddings("k", MODELO, cliente=sdk).gerar([]).tokens == 0
    assert sdk.chamadas == []


def test_sem_chave_da_erro_claro():
    with pytest.raises(emb.ErroEmbeddings, match="OPENAI_API_KEY"):
        emb.ClienteEmbeddings(None, MODELO)


def test_erro_da_openai_nao_vaza_a_chave():
    import httpx
    import openai

    class Explode:
        def __init__(self):
            self.embeddings = self

        def create(self, **kw):
            req = httpx.Request("POST", "https://api.openai.com/v1/embeddings")
            resp = httpx.Response(401, request=req)
            raise openai.AuthenticationError(
                "Incorrect API key provided: sk-SEGREDO123", response=resp, body=None
            )

    with pytest.raises(emb.ErroEmbeddings) as info:
        emb.ClienteEmbeddings("sk-SEGREDO123", MODELO, cliente=Explode()).gerar(["a"])
    assert "SEGREDO123" not in str(info.value) and info.value.__cause__ is None


def test_config_nao_mostra_a_chave_e_le_o_preco(monkeypatch):
    monkeypatch.setattr("src.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-SEGREDO123")
    monkeypatch.setenv("EMBEDDING_PRECO_USD_POR_MILHAO", "0.05")
    cfg = carregar_config()
    assert cfg.openai_api_key == "sk-SEGREDO123" and "SEGREDO123" not in repr(cfg)
    assert cfg.preco_embedding_usd_milhao == 0.05
    monkeypatch.setenv("EMBEDDING_PRECO_USD_POR_MILHAO", "0")
    with pytest.raises(ValueError, match="> 0"):
        carregar_config()


def test_erro_429_mostra_o_code_curto_mas_nunca_texto_livre():
    import httpx
    import openai

    def sdk_que_falha(codigo, mensagem):
        class Explode:
            def __init__(self):
                self.embeddings = self

            def create(self, **kw):
                req = httpx.Request("POST", "https://api.openai.com/v1/embeddings")
                resp = httpx.Response(429, request=req)
                raise openai.RateLimitError(
                    mensagem, response=resp, body={"code": codigo, "message": mensagem}
                )

        return Explode()

    with pytest.raises(emb.ErroEmbeddings, match="429.*code=insufficient_quota"):
        emb.ClienteEmbeddings(
            "k", MODELO, cliente=sdk_que_falha("insufficient_quota", "x")
        ).gerar(["a"])
    with pytest.raises(emb.ErroEmbeddings) as info:
        emb.ClienteEmbeddings(
            "k", MODELO, cliente=sdk_que_falha("sk-SEGREDO com espaços", "sk-SEGREDO")
        ).gerar(["a"])
    assert "SEGREDO" not in str(info.value) and "code=" not in str(info.value)


def test_embeber_pendentes_nunca_recalcula_o_que_ja_tem_embedding():
    sdk = FalsoSdk(tokens=7)
    cliente = emb.ClienteEmbeddings("k", MODELO, cliente=sdk)
    gravado = [9.0] * emb.DIMENSOES
    props = [
        {"id": 1, "ementa": "primeira\xa0ementa", "embedding": None},
        {"id": 2, "ementa": "já embebida", "embedding": gravado},
        {"id": 3, "ementa": "terceira", "embedding": None},
    ]
    vetores, tokens = emb.embeber_pendentes(props, cliente)
    assert sdk.chamadas == [(MODELO, ["primeira ementa", "terceira"])]  # só 2 vão à API
    assert vetores[1] is gravado and tokens == 7
    assert (
        vetores[0][0] == 1.0 and vetores[2][0] == 2.0
    )  # alinhados com as linhas certas


def test_embeber_pendentes_sem_trabalho_nao_chama_a_api():
    sdk = FalsoSdk()
    cliente = emb.ClienteEmbeddings("k", MODELO, cliente=sdk)
    v = [1.0] * emb.DIMENSOES
    vetores, tokens = emb.embeber_pendentes(
        [{"id": 1, "ementa": "x", "embedding": v}], cliente
    )
    assert sdk.chamadas == [] and tokens == 0 and vetores == [v]


def test_embeber_pendentes_trunca_ementas_gigantes_so_no_texto_enviado():
    sdk = FalsoSdk()
    cliente = emb.ClienteEmbeddings("k", MODELO, cliente=sdk)
    props = [{"id": 1, "ementa": "a" * 50, "embedding": None}]
    emb.embeber_pendentes(props, cliente, max_caracteres=10)
    assert sdk.chamadas[0][1] == ["a" * 10] and props[0]["ementa"] == "a" * 50


def test_config_limiares_de_confianca_por_defeito_e_validacao(monkeypatch):
    monkeypatch.setattr("src.config.load_dotenv", lambda *a, **k: None)
    for nome in ("CONFIANCA_ALTA_MARGEM", "CONFIANCA_MEDIA_MARGEM"):
        monkeypatch.delenv(nome, raising=False)
    cfg = carregar_config()
    assert (cfg.confianca_alta_margem, cfg.confianca_media_margem) == (0.05, 0.02)
    monkeypatch.setenv("CONFIANCA_ALTA_MARGEM", "0.10")
    monkeypatch.setenv("CONFIANCA_MEDIA_MARGEM", "0.03")
    cfg = carregar_config()
    assert (cfg.confianca_alta_margem, cfg.confianca_media_margem) == (0.10, 0.03)
    monkeypatch.setenv("CONFIANCA_MEDIA_MARGEM", "0.20")  # média >= alta
    with pytest.raises(ValueError, match="0 < CONFIANCA_MEDIA_MARGEM"):
        carregar_config()
    monkeypatch.setenv("CONFIANCA_MEDIA_MARGEM", "abc")
    with pytest.raises(ValueError, match="número"):
        carregar_config()
