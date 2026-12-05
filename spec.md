# SPEC — Especificação Técnica

> Complementa o `prd.md`. O PRD diz **o quê** e **porquê**; este documento diz **como**.
> Nomes de campos da API confirmados na Etapa 1 (`notebooks/01_exploracao_api.ipynb`, janela 2026-11-27 → 2026-12-03). Ver §17 (anomalias conhecidas).

## 1. Stack

| Camada | Tecnologia | Justificação |
|---|---|---|
| Linguagem | Python 3.11+ | Requisito do curso |
| HTTP | `requests` | Simples, suficiente para a API |
| Transformação | `pandas` | Validação e normalização de JSON |
| Banco | PostgreSQL (Supabase) | Gerido, plano gratuito, `pgvector` incluído |
| Driver | `psycopg2-binary` direto (`execute_values` + `ON CONFLICT`) | Sem SQLAlchemy: a extensão Cython dele é bloqueada pela política de aplicações do Windows da autora; carga em lote é simples com psycopg2 |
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
├── requirements.txt              # sem sqlalchemy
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
│   │   └── postgres.py           # ligação psycopg2 + upserts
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

### 4.3 Endpoints e parâmetros (confirmados na Etapa 1)

| Recurso | Endpoint | Filtros principais |
|---|---|---|
| Partidos | `/partidos` | — (21 registos, 1 página) |
| Deputados | `/deputados` | `siglaPartido`, `idLegislatura` (513 registos, 6 páginas; só a legislatura 57) |
| Proposições | `/proposicoes` | `dataApresentacaoInicio`, `dataApresentacaoFim` (**fim inclusivo**), `siglaTipo`, `ordem`, `ordenarPor` |
| Votações | `/votacoes` | `dataInicio`, `dataFim` (**fim exclusivo**) |
| Votação (detalhe) | `/votacoes/{id}` | devolve `proposicoesAfetadas` (relação N:N) |
| Despesas | `/deputados/{id}/despesas` | `ano`, `mes` |

**Escopo de proposições (v1):** extrair só `siglaTipo` ∈ {`PL`, `PLP`, `PEC`, `PDL`, `MPV`}, com o filtro `siglaTipo` **no servidor** (uma chamada paginada por tipo). Na janela de 7 dias estes tipos são 168 de 1757 proposições (9,6%); o resto é procedimental (RPD, PRL, PAR, DOC, SBT…) e não é classificado nem guardado. A lista vive em configuração (`TIPOS_PROPOSICAO`).

**Armadilhas confirmadas:**

- `dataFim` de `/votacoes` é **exclusivo**: `02→02` devolve vazio. O extrator envia `fim + 1 dia`. Em `/proposicoes` o fim é inclusivo (não somar).
- `/votacoes/{id}/votos` rejeita o parâmetro `itens` (HTTP 400) e veio vazio na amostra → votos nominais ficam fora da v1.
- Detalhe de votação: ~393 chamadas extra por semana (ver §6, `votacoes_proposicoes`).
- Despesas: uma chamada por deputado e por mês (513/mês). **Limitar a 1–2 meses** de referência na v1.
- Observado um `ReadTimeout` de 30 s numa execução → o retry do §4.1 é necessário, não opcional.

### 4.4 Raw

- Um ficheiro por chamada de página:
  `data/raw/{recurso}/{AAAA-MM-DD}/{recurso}_{janela}_p{N}.json`
- Guardar também metadados (URL, parâmetros, timestamp) para auditoria
- O *transform* lê **sempre do raw**, nunca da API

### 4.5 Incremental

- Janela = `[max(data_ingerida) - 2 dias, hoje]` (sobreposição para apanhar atualizações)
- Upsert resolve duplicados
- Primeira execução: 7 dias → depois 30 (proposições e votações). Despesas: 1–2 meses de referência, não 30 dias
- Datas da API sem fuso são interpretadas como `America/Sao_Paulo` (ver §5.1)

## 5. Transformação e validação

### 5.1 Normalização

- `pd.json_normalize` com `sep="_"`
- Renomear colunas para `snake_case` em português
- Converter datas (`pd.to_datetime(..., errors="coerce")`) e valores (`pd.to_numeric`)
- **Fuso:** `dataApresentacao` (`2026-11-27T07:33`, 16 caracteres) e `dataDocumento` (19 caracteres) vêm **sem fuso**; localizar em `America/Sao_Paulo` (`tz_localize`) e só então gravar em `TIMESTAMPTZ`. `votacoes.data` é só data
- `deputados.partido_id`: extrair de `uriPartido` com `/partidos/(\d+)` (a API não devolve o id) e validar contra `partidos`
- `votacoes.aprovacao` vem como float com NaN → converter para `Int64` (nulável)
- `despesas.ano` e `despesas.mes` vêm do **pedido** (mês de referência), não de `dataDocumento` (27% dos documentos têm data fora do mês)

### 5.2 Regras de qualidade

| Regra | Aplicação | Ação se falhar |
|---|---|---|
| Chave primária não nula | todas | quarentena |
| Campos obrigatórios não nulos | `ementa`, `data_apresentacao` (proposições); **string vazia ou só espaços conta como nula** (15 casos na amostra) | quarentena |
| Data em intervalo válido | `2019-01-01 ≤ data ≤ hoje` | quarentena |
| Valor monetário positivo | `despesas.valor_documento > 0` (**não** se valida `valor_liquido`, ver §17) | quarentena |
| `cod_documento` utilizável | `despesas.cod_documento` não vazio e ≠ `'0'` (3 em 159 na amostra) | quarentena |
| Duplicados | proposições/votações/deputados/partidos por **`id`**; despesas por `(deputado_id, cod_documento)`. **Não** usar `(tipo, numero, ano)`: `ano = 0` em 67% das proposições da API | manter o mais recente |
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
    ano                INTEGER,                 -- pode ser 0 na API; não faz parte da chave
    ementa             TEXT NOT NULL CHECK (btrim(ementa) <> ''),
    data_apresentacao  TIMESTAMPTZ NOT NULL,    -- API sem fuso → America/Sao_Paulo
    uri                TEXT,
    -- camada de IA
    tema_id            INTEGER REFERENCES temas(id),
    tema_score         REAL,
    tema_margem        REAL,                    -- score do 1.º tema menos o do 2.º (sql/06)
    tema_confianca     TEXT CHECK (tema_confianca IN ('alta','media','baixa')),  -- pela margem (sql/07)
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
    uri              TEXT
);

-- N:N: uma votação afeta várias proposições. SEM FK para proposicoes: as votações
-- referem proposições antigas (só 17 de 116 objetos estavam nas proposições da janela).
CREATE TABLE votacoes_proposicoes (
    votacao_id       TEXT NOT NULL REFERENCES votacoes(id),
    proposicao_id    INTEGER NOT NULL,
    PRIMARY KEY (votacao_id, proposicao_id)
);

CREATE TABLE despesas (
    id               BIGSERIAL PRIMARY KEY,
    deputado_id      INTEGER NOT NULL REFERENCES deputados(id),
    ano              SMALLINT NOT NULL,         -- mês de referência do pedido
    mes              SMALLINT NOT NULL,
    tipo_despesa     TEXT,
    fornecedor       TEXT,
    cnpj_cpf         TEXT,                      -- 14 dígitos (CNPJ) ou 11 (CPF)
    data_documento   DATE,                      -- pode ser nula e cair fora do mês de referência
    valor_documento  NUMERIC(14,2) NOT NULL,    -- validado: > 0
    valor_glosa      NUMERIC(14,2),
    valor_liquido    NUMERIC(14,2),             -- como vem da API; sem CHECK (ver §17)
    cod_documento    TEXT NOT NULL,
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

> **Nota:** a relação votação↔proposição é N:N (confirmado na Etapa 1). Votos individuais ficam fora da v1; se entrarem, adicionar `votos(votacao_id, deputado_id, tipo_voto)`.

### Relacionamentos

```
partidos 1───N deputados 1───N despesas
temas    1───N proposicoes
votacoes N───N proposicoes   (via votacoes_proposicoes, sem FK)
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

- `psycopg2` direto: `psycopg2.extras.execute_values` com `INSERT ... ON CONFLICT (chave) DO UPDATE SET ...` (SQL parametrizado, nunca concatenado)
- Carga em lotes (ex.: 500 linhas, `page_size=500`) numa transação por lote (`with conn:`)
- Chaves de conflito: `id` (partidos, deputados, proposicoes, votacoes), `(votacao_id, proposicao_id)` (`votacoes_proposicoes`, `DO NOTHING`), `(deputado_id, cod_documento)` (despesas)
- Ordem: `partidos` → `deputados` → `temas` → `proposicoes` → `votacoes` → `votacoes_proposicoes` → `despesas`
- Ligação ao Supabase via connection string (pooler) em `DATABASE_URL`, formato libpq: `postgresql://user:password@host:5432/postgres`

## 8. Camada de IA (Caminho A — embeddings)

### 8.1 Fluxo

1. Carregar `config/temas.yaml`; gerar embedding de `"{nome}: {descricao}"` para cada tema; guardar em `temas.embedding`
2. Selecionar proposições com `tema_id IS NULL`
3. Enviar ementas em lote à API de embeddings (ex.: 100 por chamada)
4. Calcular similaridade de cosseno com cada tema
5. Atribuir o tema de maior similaridade; se `score < LIMIAR` → tema "Outros"
   (**o limiar ainda não está definido**: a primeira classificação grava sempre o tema de maior score e o limiar será decidido a partir da distribuição de scores e margens)
6. Gravar `tema_id`, `tema_score`, `tema_margem` (score do 1.º tema menos o do 2.º; acrescentada porque o teste com 10 ementas mostrou margens de 0,004 a 0,03 em ementas ambíguas), `tema_confianca` (ver abaixo), `embedding`, `classificado_em`, `modelo_embedding`

   **Nível de confiança** (`tema_confianca`, derivado da margem, sem chamadas à API): `alta` se margem ≥ 0,05; `media` se 0,02 ≤ margem < 0,05; `baixa` se margem < 0,02. Os limiares são configuráveis (`CONFIANCA_ALTA_MARGEM`, `CONFIANCA_MEDIA_MARGEM`) e `classify` e `reclassify` preenchem-no. Escolhido porque, na avaliação manual, a margem separa acertos de erros muito melhor do que o score (ver `docs/avaliacao.md`). **Não há limiar de score → "Outros" na v1**: grava-se sempre o tema de maior score.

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

> **Alterações ao modelo (Etapa 4):** `temas.descricao_hash` (`sql/05`: só recalcula o embedding de um tema se o texto ou o modelo mudar), `proposicoes.tema_margem` (`sql/06`) e `proposicoes.tema_confianca` (`sql/07`). As views que dependem das colunas de IA estão em `sql/08`. O texto enviado à API é normalizado (`\xa0` e espaços repetidos → um espaço); a ementa guardada não muda.

### 8.3 Controlo de custo

- Fase de teste com **10** proposições; registar tokens (`usage.total_tokens`)
- Estimativa: `custo ≈ tokens_totais / 1_000_000 × preço_por_milhão` (confirmar preço atual em platform.openai.com)
- Só classificar novos registos; nunca recalcular embeddings já gravados
- Registar custo em `ingestao_log.custo_usd`

### 8.4 Avaliação da qualidade

- Rotular manualmente ~50 proposições e medir acurácia/matriz de confusão
- Ajustar descrições dos temas com base nos erros (o limiar de score não foi adotado: ver §8.1 passo 6)
- Registar a avaliação no README (mostra que a IA não é decoração)
- **Feito (v1 → v2):** amostra 1 de 50 (40 não-PDL + 10 PDL, seed 42) e amostra 2 independente de 30 não-PDL (seed 7). Não-PDL combinados (n=70): 68,6% → 74,3% (IC 95% 63–83%); por margem (v2): < 0,02 → 40%, 0,02–0,05 → 78%, ≥ 0,05 → 94%. Metodologia, tabelas, limitações e melhorias futuras em **`docs/avaliacao.md`**.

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
DATABASE_URL=postgresql://user:password@host:5432/postgres
OPENAI_API_KEY=sk-...
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
CAMARA_API_BASE=https://dadosabertos.camara.leg.br/api/v2
JANELA_DIAS=7
TIPOS_PROPOSICAO=PL,PLP,PEC,PDL,MPV
MESES_DESPESAS=2
LIMIAR_SIMILARIDADE=0.30          # não usado na v1 (ver §8.1 passo 6)
CONFIANCA_ALTA_MARGEM=0.05
CONFIANCA_MEDIA_MARGEM=0.02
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
| `test_validate.py` | Regras de qualidade com fixtures (nulos, ementa vazia, datas fora do range, `valor_documento <= 0`, `cod_documento` vazio/`'0'`, duplicados por `id`) |
| `test_classify.py` | Cosseno e atribuição com vetores sintéticos; limiar → "Outros" |
| Smoke test | Pipeline em janela de 1 dia contra banco de teste |

## 13. Observabilidade

- Módulo `logging` com nível configurável e saída em ficheiro + consola
- `ingestao_log` por etapa
- Views de qualidade: cobertura de classificação, quarentena por dia

## 14. Views de indicadores (`sql/03_views_indicadores.sql` e `sql/08_views_confianca.sql`)

```sql
-- definida em sql/08 (depende de colunas de IA): + sigla_tipo e confianca
CREATE VIEW vw_proposicoes_por_tema_semana AS
SELECT date_trunc('week', p.data_apresentacao)::date AS semana,
       t.nome AS tema,
       count(*) AS total,
       p.sigla_tipo,
       p.tema_confianca AS confianca
FROM proposicoes p
JOIN temas t ON t.id = p.tema_id
GROUP BY 1, 2, 4, 5;

CREATE VIEW vw_top_despesas_deputado AS
SELECT d.nome, sum(x.valor_documento) AS total   -- valor_liquido tem sinal anómalo (§17)
FROM despesas x
JOIN deputados d ON d.id = x.deputado_id
GROUP BY d.nome;

-- definida em sql/08: + % por nível de confiança (somam 100 entre as classificadas)
CREATE VIEW vw_qualidade_classificacao AS
SELECT count(*) FILTER (WHERE tema_id IS NOT NULL) * 100.0 / NULLIF(count(*), 0) AS pct_classificadas,
       avg(tema_score) AS score_medio,
       count(*) FILTER (WHERE tema_confianca = 'alta')  * 100.0 / NULLIF(count(*) FILTER (WHERE tema_id IS NOT NULL), 0) AS pct_confianca_alta,
       count(*) FILTER (WHERE tema_confianca = 'media') * 100.0 / NULLIF(count(*) FILTER (WHERE tema_id IS NOT NULL), 0) AS pct_confianca_media,
       count(*) FILTER (WHERE tema_confianca = 'baixa') * 100.0 / NULLIF(count(*) FILTER (WHERE tema_id IS NOT NULL), 0) AS pct_confianca_baixa
FROM proposicoes;
```

## 15. Convenções de Git

- Commits no formato `tipo: descrição` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`)
- Um commit por mudança lógica (nunca "projeto final")
- Branch `main` estável; branches curtas por funcionalidade (opcional)
- `.gitignore`: `.env`, `data/`, `__pycache__/`, `.venv/`, `*.ipynb_checkpoints`

## 16. Checklist de implementação

- [x] Notebook de exploração com decisão de campos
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

## 17. Anomalias conhecidas da API e melhorias futuras

### Anomalia: `valorLiquido` negativo nas despesas

- Na Etapa 1, 151 de 159 linhas (2026-10) vieram com `valorLiquido < 0` e `valorDocumento > 0`. Nas negativas, `valorLiquido == -(valorDocumento - valorGlosa)` em 100% dos casos.
- O padrão repete-se em 2025-03, 2026-03, 2026-09 e 2026-11 (5 deputados cada): quase todas as despesas regulares vêm negativas.
- **Não sabemos se é convenção da API ou sinal invertido.** Decisão: guardar `valor_documento`, `valor_glosa` e `valor_liquido` como vêm, sem `CHECK` em `valor_liquido`; validar apenas `valor_documento > 0`; indicadores usam `valor_documento`.
- Um `CHECK (valor_liquido > 0)` rejeitaria ~95% dos dados. Reabrir a interpretação se algum indicador precisar do líquido.

### Achado: PDL de radiodifusão dominam o corpus (backfill 04/11–03/12/2026)

- Das 683 proposições guardadas (PL, PLP, PEC, PDL, MPV): **PDL = 321 (47,0%)**, PL = 316, PLP = 40, MPV = 5, PEC = 1.
- Dos 321 PDL, **299 (93%) são "Aprova o ato que…" sobre radiodifusão** (renova permissão 76, renova outorga 74, autoriza associação 64, renova autorização 46, renova concessão 21, outorga permissão/concessão 9, outros 9), isto é, **43,8% de todo o corpus**. Os restantes PDL: 7 "Aprova o texto do/da…" (acordos e tratados), 11 "Susta…" e 3 "Revoga o Decreto Legislativo…".
- O pico semanal de 09/11 (284 proposições) é um único dia: **12/11, 218 proposições, 208 delas PDL** com números contíguos 1036–1243. Entrada em bloco real, não artefacto da extração.
- Sem duplicados reais: 0 ids repetidos e 0 `(tipo, numero, ano)` repetidos; as 3 ementas idênticas com ids diferentes são proposições distintas. `ano = 0` não ocorre nestes 5 tipos.
- Consequência para a taxonomia: os 12 temas iniciais não cobrem este grupo. Passámos a **17 temas** (ver `prd.md` §8). Com palavras-chave grosseiras (não é classificação), 66 das 362 proposições não-PDL ficaram sem tema e 47% encaixavam em mais de um: as descrições dos temas têm de ter âmbito explícito, sobretudo "Direitos e Cidadania".

### Outras limitações observadas

- Ementas com `?` literal: 2 de 683 (0,3%). A API já envia o byte `?` (o raw não tem U+FFFD nem ` ` no sítio): 6 casos `nº?200` (espaço perdido a montante) numa PLP e `Nh?nore` num PDL (letra perdida num nome próprio, irrecuperável). A ementa guardada fica como vem; qualquer normalização é só no texto enviado para embeddings.

- `/deputados` devolve só a legislatura 57 (513): despesas de ex-deputados não são cobertas.
- Votações da janela de 7 dias concentraram-se num único dia (2026-12-02); não assumir distribuição uniforme.

### Melhoria futura (fora da v1)

- `/proposicoes/{id}/temas` devolve os **temas oficiais** da Câmara (2–3 por PL, ex.: "Educação", "Defesa e Segurança"). Poderiam servir de referência para a avaliação da §8.4 em vez de, ou além de, rotular 50 à mão. Custa 1 chamada por proposição e a taxonomia deles difere da nossa.
- `keywords` no detalhe da proposição (1 chamada cada) podem reforçar ementas curtas.
