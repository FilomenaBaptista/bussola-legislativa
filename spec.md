# SPEC — Especificação Técnica

> Complementa o `prd.md`. O PRD diz **o quê** e **porquê**; este documento diz **como**.
> Nomes de campos da API devem ser confirmados na Etapa 1 (exploração) antes de fixar o schema.

## 1. Stack

| Camada | Tecnologia | Justificação |
|---|---|---|
| Linguagem | Python 3.11+ | Requisito do curso |
| HTTP | `requests` | Simples, suficiente para a API |
| Transformação | `pandas` | Validação e normalização de JSON |
| Banco | PostgreSQL (Supabase) | Gerido, plano gratuito, `pgvector` incluído |
| ORM/driver | SQLAlchemy + `psycopg2-binary` | Upserts e carga em lote |
| IA | OpenAI `text-embedding-3-small` | Barato, 1536 dimensões |
| Orquestração | n8n | Agendamento e alertas |
| Config | `python-dotenv` | Segredos fora do código |
| Testes | `pytest` | Validar regras de qualidade |
| Versionamento | Git + GitHub | Requisito do curso |

## 2. Arquitetura

```
┌──────────────┐   ┌───────────┐   ┌──────────────┐   ┌──────────────┐   ┌──────────────┐
│ API Câmara   │──▶│ EXTRACT   │──▶│ data/raw/    │──▶│ TRANSFORM    │──▶│ LOAD         │
│ (REST/JSON)  │   │ requests  │   │ JSON bruto   │   │ pandas+valid.│   │ Postgres     │
└──────────────┘   └───────────┘   └──────────────┘   └──────────────┘   └──────┬───────┘
                                                                                │
                              ┌─────────────────────────────────────────────────┤
                              ▼                                                 ▼
                      ┌──────────────┐                                  ┌──────────────┐
                      │ IA: embeddings│── tema, score ─────────────────▶│ proposicoes  │
                      │ + cosseno     │                                  │ (classificada)│
                      └──────────────┘                                  └──────┬───────┘
                                                                               ▼
                                              ┌─────────────────────────────────────────┐
                                              │ n8n: cron 06h │ alerta Telegram │ email │
                                              └─────────────────────────────────────────┘
```

> Gerar versão visual no Excalidraw para o README.

## 3. Estrutura do repositório

```
bussola-publica/
├── README.md
├── AGENTS.md
├── requirements.txt
├── .env.example
├── .gitignore
├── Makefile
├── config/
│   └── temas.yaml                # taxonomia + descrições
├── data/
│   ├── raw/                      # JSON bruto (não versionado)
│   └── quarentena/               # registos inválidos (não versionado)
├── docs/
│   ├── diagrama.png
│   ├── modelo-dados.md
│   ├── prompts.md
│   └── prints/
├── notebooks/
│   └── 01_exploracao_api.ipynb
├── sql/
│   ├── 01_schema.sql
│   ├── 02_indices.sql
│   └── 03_views_indicadores.sql
├── src/
│   ├── config.py
│   ├── logging_setup.py
│   ├── extract/
│   │   ├── client.py             # sessão HTTP, retry, paginação
│   │   └── endpoints.py          # funções por recurso
│   ├── transform/
│   │   ├── normalize.py
│   │   └── validate.py
│   ├── load/
│   │   └── postgres.py           # engine + upserts
│   ├── ai/
│   │   ├── embeddings.py
│   │   └── classify.py
│   └── pipeline.py               # orquestra e expõe CLI
├── n8n/
│   └── workflow_diario.json
└── tests/
    ├── test_validate.py
    ├── test_classify.py
    └── fixtures/
```

## 4. Extração

### 4.1 Cliente HTTP

- `requests.Session` com `User-Agent` próprio e `timeout=(5, 30)`
- Retry com backoff exponencial (3–5 tentativas) para timeouts, `429` e `5xx`
- Pausa curta entre chamadas (ser educada com a API)

### 4.2 Paginação

```python
def paginar(session, url, params):
    params = {**params, "pagina": 1, "itens": 100}
    while True:
        r = session.get(url, params=params, timeout=(5, 30))
        r.raise_for_status()
        corpo = r.json()
        yield corpo["dados"]
        if not any(l["rel"] == "next" for l in corpo.get("links", [])):
            break
        params["pagina"] += 1
```

### 4.3 Endpoints e parâmetros (a validar)

| Recurso | Endpoint | Filtros principais |
|---|---|---|
| Partidos | `/partidos` | — |
| Deputados | `/deputados` | `siglaPartido`, `idLegislatura` |
| Proposições | `/proposicoes` | `dataApresentacaoInicio`, `dataApresentacaoFim`, `siglaTipo`, `ordem`, `ordenarPor` |
| Votações | `/votacoes` | `dataInicio`, `dataFim` |
| Despesas | `/deputados/{id}/despesas` | `ano`, `mes` |

### 4.4 Raw

- Um ficheiro por chamada de página:
  `data/raw/{recurso}/{AAAA-MM-DD}/{recurso}_{janela}_p{N}.json`
- Guardar também metadados (URL, parâmetros, timestamp) para auditoria
- O *transform* lê **sempre do raw**, nunca da API

### 4.5 Incremental

- Janela = `[max(data_ingerida) - 2 dias, hoje]` (sobreposição para apanhar atualizações)
- Upsert resolve duplicados
- Primeira execução: 7 dias → depois 30

## 5. Transformação e validação

### 5.1 Normalização

- `pd.json_normalize` com `sep="_"`
- Renomear colunas para `snake_case` em português
- Converter datas (`pd.to_datetime(..., errors="coerce")`) e valores (`pd.to_numeric`)

### 5.2 Regras de qualidade

| Regra | Aplicação | Ação se falhar |
|---|---|---|
| Chave primária não nula | todas | quarentena |
| Campos obrigatórios não nulos | `ementa`, `data_apresentacao` (proposições) | quarentena |
| Data em intervalo válido | `2019-01-01 ≤ data ≤ hoje` | quarentena |
| Valor monetário positivo | `despesas.valor_liquido > 0` (créditos/estornos tratados à parte) | quarentena |
| Duplicados | por chave natural | manter o mais recente |
| Integridade referencial | `deputado_id`, `partido_id` existem na dimensão | quarentena |

- Cada execução gera um resumo: lidos / válidos / quarentena / duplicados, gravado em `ingestao_log`

## 6. Modelo de dados (PostgreSQL)

```sql
-- Extensões
CREATE EXTENSION IF NOT EXISTS vector;

-- DIMENSÕES
CREATE TABLE partidos (
    id            INTEGER PRIMARY KEY,
    sigla         TEXT NOT NULL,
    nome          TEXT,
    uri           TEXT,
    atualizado_em TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE deputados (
    id            INTEGER PRIMARY KEY,
    nome          TEXT NOT NULL,
    partido_id    INTEGER REFERENCES partidos(id),
    sigla_uf      CHAR(2),
    id_legislatura INTEGER,
    email         TEXT,
    uri           TEXT,
    atualizado_em TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE temas (
    id            SERIAL PRIMARY KEY,
    nome          TEXT UNIQUE NOT NULL,
    descricao     TEXT NOT NULL,
    critico       BOOLEAN DEFAULT FALSE,   -- usado pelo alerta
    embedding     vector(1536)
);

-- FATOS
CREATE TABLE proposicoes (
    id                 INTEGER PRIMARY KEY,
    sigla_tipo         TEXT NOT NULL,
    numero             INTEGER,
    ano                INTEGER,
    ementa             TEXT NOT NULL,
    data_apresentacao  TIMESTAMPTZ NOT NULL,
    uri                TEXT,
    -- camada de IA
    tema_id            INTEGER REFERENCES temas(id),
    tema_score         REAL,
    embedding          vector(1536),
    classificado_em    TIMESTAMPTZ,
    modelo_embedding   TEXT,
    atualizado_em      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE votacoes (
    id               TEXT PRIMARY KEY,
    data             TIMESTAMPTZ NOT NULL,
    descricao        TEXT,
    aprovacao        SMALLINT,              -- 1 aprovada / 0 rejeitada / NULL
    sigla_orgao      TEXT,
    proposicao_id    INTEGER REFERENCES proposicoes(id),
    uri              TEXT
);

CREATE TABLE despesas (
    id               BIGSERIAL PRIMARY KEY,
    deputado_id      INTEGER NOT NULL REFERENCES deputados(id),
    ano              SMALLINT NOT NULL,
    mes              SMALLINT NOT NULL,
    tipo_despesa     TEXT,
    fornecedor       TEXT,
    cnpj_cpf         TEXT,
    data_documento   DATE,
    valor_liquido    NUMERIC(14,2) NOT NULL CHECK (valor_liquido > 0),
    cod_documento    TEXT,
    UNIQUE (deputado_id, cod_documento)
);

-- CONTROLO
CREATE TABLE ingestao_log (
    id             BIGSERIAL PRIMARY KEY,
    etapa          TEXT NOT NULL,           -- extract | transform | load | classify
    recurso        TEXT,
    janela_inicio  DATE,
    janela_fim     DATE,
    lidos          INTEGER,
    validos        INTEGER,
    quarentena     INTEGER,
    custo_usd      NUMERIC(10,6),
    estado         TEXT,                    -- ok | erro
    mensagem       TEXT,
    iniciado_em    TIMESTAMPTZ DEFAULT now(),
    terminado_em   TIMESTAMPTZ
);
```

> **Nota:** `votacoes` pode ligar-se a várias proposições; se a exploração mostrar relação N:N, criar `votacoes_proposicoes`. Se for incluir votos individuais, adicionar `votos(votacao_id, deputado_id, tipo_voto)`.

### Relacionamentos

```
partidos 1───N deputados 1───N despesas
temas    1───N proposicoes 1───N votacoes
```

### Índices

```sql
CREATE INDEX idx_prop_data       ON proposicoes (data_apresentacao DESC);
CREATE INDEX idx_prop_tema       ON proposicoes (tema_id);
CREATE INDEX idx_prop_pendentes  ON proposicoes (id) WHERE tema_id IS NULL;
CREATE INDEX idx_votacoes_data   ON votacoes (data DESC);
CREATE INDEX idx_despesas_dep    ON despesas (deputado_id, ano, mes);
```

## 7. Carga

- `INSERT ... ON CONFLICT (id) DO UPDATE` via SQLAlchemy (`insert().on_conflict_do_update`)
- Carga em lotes (ex.: 500 linhas) numa transação por lote
- Ordem: `partidos` → `deputados` → `temas` → `proposicoes` → `votacoes` → `despesas`
- Ligação ao Supabase via connection string (pooler) em `DATABASE_URL`

## 8. Camada de IA (Caminho A — embeddings)

### 8.1 Fluxo

1. Carregar `config/temas.yaml`; gerar embedding de `"{nome}: {descricao}"` para cada tema; guardar em `temas.embedding`
2. Selecionar proposições com `tema_id IS NULL`
3. Enviar ementas em lote à API de embeddings (ex.: 100 por chamada)
4. Calcular similaridade de cosseno com cada tema
5. Atribuir o tema de maior similaridade; se `score < LIMIAR` → tema "Outros"
6. Gravar `tema_id`, `tema_score`, `embedding`, `classificado_em`, `modelo_embedding`

### 8.2 Cosseno

```python
import numpy as np

def classificar(emb_props: np.ndarray, emb_temas: np.ndarray):
    a = emb_props / np.linalg.norm(emb_props, axis=1, keepdims=True)
    b = emb_temas / np.linalg.norm(emb_temas, axis=1, keepdims=True)
    sim = a @ b.T                      # (n_props, n_temas)
    return sim.argmax(axis=1), sim.max(axis=1)
```

> Alternativa: fazer o cálculo em SQL com `pgvector` (`1 - (embedding <=> t.embedding)`).

### 8.3 Controlo de custo

- Fase de teste com **10** proposições; registar tokens (`usage.total_tokens`)
- Estimativa: `custo ≈ tokens_totais / 1_000_000 × preço_por_milhão` (confirmar preço atual em platform.openai.com)
- Só classificar novos registos; nunca recalcular embeddings já gravados
- Registar custo em `ingestao_log.custo_usd`

### 8.4 Avaliação da qualidade

- Rotular manualmente ~50 proposições e medir acurácia/matriz de confusão
- Ajustar descrições dos temas e o limiar com base nos erros
- Registar a avaliação no README (mostra que a IA não é decoração)

### 8.5 Variante B (opcional) — resumo executivo

Prompt de partida (guardar em `docs/prompts.md`):

```
Você é analista de inteligência legislativa. Resuma a proposição abaixo em
até 3 linhas, em português claro, para um executivo sem formação jurídica.
Destaque: o que muda, quem é afetado e o setor impactado. Não invente fatos.

Ementa: {ementa}
```

Coluna: `proposicoes.resumo_executivo TEXT`.

## 9. Automação (n8n)

### Workflow 1 — Ingestão diária

| Nó | Função |
|---|---|
| Schedule Trigger | Cron `0 6 * * *`, timezone `America/Sao_Paulo` |
| Execute Command / HTTP Request | Dispara `python -m src.pipeline run --incremental` (ou endpoint/webhook que o execute) |
| Postgres | Consulta `ingestao_log` da última execução |
| IF | `estado != 'ok'` → notificar erro |
| Telegram/Email | Mensagem de falha ou resumo da execução |

### Workflow 2 — Alerta de tema crítico

| Nó | Função |
|---|---|
| Schedule Trigger | A cada 1–2 h (ou após o workflow 1) |
| Postgres | `SELECT ... FROM proposicoes p JOIN temas t ... WHERE t.critico AND p.alertado_em IS NULL` |
| IF | Existem resultados? |
| Telegram | Mensagem com tipo/número, tema, ementa, link |
| Postgres | `UPDATE ... SET alertado_em = now()` (evita repetição) |

> Adicionar a coluna `alertado_em TIMESTAMPTZ` em `proposicoes`.

### Workflow 3 (opcional) — Digest semanal

Segunda-feira, query top 5 da semana (por tema crítico e score) → email formatado em HTML.

### Entregáveis n8n

- Exportar `.json` para `n8n/`
- Print de execução bem-sucedida em `docs/prints/`
- Credenciais **nunca** no JSON exportado (verificar antes do commit)

## 10. Variáveis de ambiente (`.env.example`)

```
DATABASE_URL=postgresql+psycopg2://user:password@host:5432/postgres
OPENAI_API_KEY=sk-...
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
CAMARA_API_BASE=https://dadosabertos.camara.leg.br/api/v2
JANELA_DIAS=7
LIMIAR_SIMILARIDADE=0.30
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

## 11. Interface de linha de comando

```
python -m src.pipeline extract   --inicio 2026-11-01 --fim 2026-11-07
python -m src.pipeline transform --inicio 2026-11-01 --fim 2026-11-07
python -m src.pipeline load
python -m src.pipeline classify  --limite 10        # teste de custo
python -m src.pipeline run       --incremental      # tudo em sequência
```

## 12. Testes

| Teste | O que verifica |
|---|---|
| `test_validate.py` | Regras de qualidade com fixtures (nulos, datas fora do range, valores negativos, duplicados) |
| `test_classify.py` | Cosseno e atribuição com vetores sintéticos; limiar → "Outros" |
| Smoke test | Pipeline em janela de 1 dia contra banco de teste |

## 13. Observabilidade

- Módulo `logging` com nível configurável e saída em ficheiro + consola
- `ingestao_log` por etapa
- Views de qualidade: cobertura de classificação, quarentena por dia

## 14. Views de indicadores (`sql/03_views_indicadores.sql`)

```sql
CREATE VIEW vw_proposicoes_por_tema_semana AS
SELECT date_trunc('week', p.data_apresentacao)::date AS semana,
       t.nome AS tema,
       count(*) AS total
FROM proposicoes p
JOIN temas t ON t.id = p.tema_id
GROUP BY 1, 2;

CREATE VIEW vw_top_despesas_deputado AS
SELECT d.nome, sum(x.valor_liquido) AS total
FROM despesas x
JOIN deputados d ON d.id = x.deputado_id
GROUP BY d.nome;

CREATE VIEW vw_qualidade_classificacao AS
SELECT count(*) FILTER (WHERE tema_id IS NOT NULL) * 100.0 / count(*) AS pct_classificadas,
       avg(tema_score) AS score_medio
FROM proposicoes;
```

## 15. Convenções de Git

- Commits no formato `tipo: descrição` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`)
- Um commit por mudança lógica (nunca "projeto final")
- Branch `main` estável; branches curtas por funcionalidade (opcional)
- `.gitignore`: `.env`, `data/`, `__pycache__/`, `.venv/`, `*.ipynb_checkpoints`

## 16. Checklist de implementação

- [ ] Notebook de exploração com decisão de campos
- [ ] Cliente HTTP com paginação e retry
- [ ] Raw JSON a ser guardado
- [ ] Normalização e validações com quarentena
- [ ] Schema criado no Supabase
- [ ] Upserts idempotentes
- [ ] Embeddings de temas e proposições (teste com 10)
- [ ] Classificação e avaliação manual
- [ ] Workflow n8n diário a funcionar
- [ ] Alerta Telegram / email com tema
- [ ] Backfill até 30 dias
- [ ] README com diagrama, modelo, decisões, prompts e prints
- [ ] Apresentação de 6 slides
