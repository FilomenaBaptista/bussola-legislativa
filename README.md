# Bússola Pública

Pipeline de dados com IA sobre os dados abertos da Câmara dos Deputados. Ingere proposições, votações, deputados, partidos e despesas, guarda-os em PostgreSQL (Supabase), classifica cada proposição por tema com embeddings e envia alertas diários no Telegram.

**Para quem:** uma consultoria legislativa (cenário fictício do Projeto Integrador, ver `contexto.md`) cujos dois analistas leem hoje o site da Câmara à mão para montar um relatório semanal, sem base de dados, sem histórico e sem uma classificação por tema consistente.
**Problema que resolve:** dar-lhes uma fonte única de dados, atualizada todos os dias, com tema atribuído por IA e alerta automático das proposições de temas críticos, para que o analista reveja em vez de procurar.

O projeto é uma prova de conceito: a classificação acerta cerca de três em cada quatro proposições não-PDL avaliadas e **não substitui a revisão humana** (ver [Avaliação](#avaliação-da-classificação) e [Limitações](#limitações)).

## Arquitetura

```mermaid
flowchart LR
    API["API de Dados Abertos<br/>da Câmara (REST/JSON)"]

    subgraph PIPE["python -m src.pipeline run --incremental"]
        direction LR
        E["extract<br/>requests, paginação, retry<br/>grava data/raw (JSON)"]
        T["transform<br/>Python: normalização<br/>e validação"]
        L["load<br/>psycopg2, upsert<br/>idempotente"]
        C["classify<br/>embeddings OpenAI<br/>+ cosseno (numpy)"]
        E --> T --> L --> C
    end

    Q[("quarentena<br/>data/quarentena")]
    DB[("PostgreSQL (Supabase)<br/>+ pgvector")]
    V["views SQL<br/>indicadores e alertas"]
    GH["GitHub Actions<br/>cron 09:00 UTC"]
    N8N["n8n cloud<br/>07h America/Sao_Paulo"]
    TG["Telegram<br/>alertas e avisos"]

    API --> E
    T -.registos inválidos.-> Q
    L --> DB
    C <--> DB
    DB --> V
    GH --> PIPE
    V --> N8N --> TG
    N8N -.marcar_alertadas.-> DB
```

| Passo | Tecnologia | O que faz |
|---|---|---|
| `extract` | Python, `requests` | Pede a API por janela de datas, com paginação e retry; grava cada página em `data/raw/` (nunca alterado depois) |
| `transform` | Python | Normaliza e valida só a partir do raw; registos inválidos vão para `data/quarentena/` com o motivo |
| `load` | `psycopg2`, `ON CONFLICT DO UPDATE` | Carrega em lotes, uma transação por lote; repetir a carga não duplica nada |
| `classify` | OpenAI `text-embedding-3-small`, numpy | Embebe só as proposições sem tema e atribui o tema por cosseno |
| Base | PostgreSQL no Supabase, extensão `pgvector` | Guarda os dados, os vetores (1536 dimensões) e o `ingestao_log` |
| Agenda | GitHub Actions | Corre a rotina todos os dias às 09:00 UTC (06h de Brasília) |
| Alertas | n8n cloud, Telegram | Lê as views às 07h de Brasília e envia a mensagem |

## Modelo de dados

O esquema está em [`sql/01_schema.sql`](sql/01_schema.sql) (fonte de verdade; as colunas e views de IA e de alertas vêm em `sql/05` a `sql/10`).

| Tipo | Tabela | Conteúdo | Linhas em 05/12/2026 |
|---|---|---|---|
| Dimensão | `partidos` | partidos | 21 |
| Dimensão | `deputados` | deputados (FK para `partidos`) | 513 |
| Dimensão | `temas` | os 17 temas, com descrição, marca `critico` e embedding | 17 |
| Facto | `proposicoes` | tipo, número, ano, ementa, data; tema, score, margem, confiança, embedding e `alertado_em` | 717 |
| Facto | `votacoes` | votações com aprovação e órgão | 2152 |
| Facto | `despesas` | cota parlamentar (FK para `deputados`; só os últimos `MESES_DESPESAS` meses) | 5713 |
| Ponte | `votacoes_proposicoes` | N:N entre votações e proposições, **sem FK** para `proposicoes` (as votações referem proposições antigas, fora da janela) | 1490 |
| Controlo | `ingestao_log` | uma linha por etapa/recurso: lidos, válidos, quarentena, custo, estado | 146 |

Views: `vw_proposicoes_por_tema_semana`, `vw_top_despesas_deputado`, `vw_qualidade_classificacao`, `vw_alertas_pendentes` e `vw_ingestao_ultima`. Todas as tabelas têm Row Level Security ativo, sem policies (`sql/04_seguranca.sql`).

**Limitação:** a base **não tem dados de autoria** (quem apresentou cada proposição). O pipeline não os extrai, por isso indicadores como "deputados mais ativos em autoria" (previstos no `prd.md`) não existem. O ficheiro `docs/modelo-dados.md` ainda é um esboço; vale o `sql/01_schema.sql`.

## Classificação por temas com IA

1. Cada um dos **17 temas** (`config/temas.yaml`) tem um nome e uma descrição. O texto `"{nome}: {descrição}"` é transformado em embedding uma única vez e guardado em `temas.embedding`; só se recalcula se a descrição mudar (hash em `temas.descricao_hash`).
2. A **ementa** de cada proposição nova é transformada em embedding (`text-embedding-3-small`, 1536 dimensões) e guardada em `proposicoes.embedding`. Um embedding já gravado nunca é recalculado.
3. O **cosseno** entre a ementa e cada tema é calculado em Python (numpy). O `pgvector` guarda os vetores, mas a comparação não é feita na base.
4. Fica o tema de maior score. Não há limiar de score: "Outros" é só mais um tema. Grava-se também a **margem** = score do 1.º tema − score do 2.º.
5. A **confiança** deriva da margem (`src/ai/classify.py`, limiares em `.env` / `src/config.py`):

| Confiança | Regra (valores em vigor) | Variável |
|---|---|---|
| alta | margem ≥ 0,05 | `CONFIANCA_ALTA_MARGEM=0.05` |
| media | 0,02 ≤ margem < 0,05 | `CONFIANCA_MEDIA_MARGEM=0.02` |
| baixa | margem < 0,02 | |

Quatro temas são marcados como **críticos** (Tributário, Trabalho e Previdência, Tecnologia e IA, Economia e Finanças). Só as proposições desses temas com confiança **alta** geram alerta. `reclassify` recalcula tema, margem e confiança a partir dos embeddings gravados, sem chamadas à API.

Os 17 temas incluem cinco acrescentados depois de ver o corpus real: 299 das 683 proposições do primeiro mês (44%) são PDL "Aprova o ato que…" sobre radiodifusão, o que justificou o tema "Comunicações e Radiodifusão" (`spec.md` §17).

**Custo:** os embeddings custam US$ 0,02 por milhão de tokens. A soma de `ingestao_log` para a etapa `classify` é de cerca de **US$ 0,0011** até hoje.

## Avaliação da classificação

Detalhe completo, tabelas e os 9 erros comentados em [`docs/avaliacao.md`](docs/avaliacao.md).

**Método**
- Amostra 1: 50 proposições (40 não-PDL e 10 PDL), estratificada, `seed=42`.
- Amostra 2: 30 não-PDL, `seed=7`, **sem nenhum id da amostra 1**, ou seja, independente.
- Rotulagem manual às cegas, por uma única pessoa. Os CSV rotulados estão em `docs/avaliacao/`.
- A **v1** são as descrições iniciais dos temas; a **v2** são as descrições ajustadas depois de ver os erros da amostra 1.

**Resultados** (acertos / total)

| Amostra | v1 | v2 |
|---|---|---|
| 1, global (50) | 36 (72,0%) | 41 (82,0%), *otimista: ajustada nesta amostra* |
| 1, PDL (10) | 10 | 10 |
| 2, não-PDL independente (30) | 22 (73,3%) | **21 (70,0%)** |
| Não-PDL combinados (70) | 48 (68,6%) | 52 (74,3%), IC 95% 63 a 83% |

Acurácia por faixa de margem, não-PDL combinados, v2:

| Margem | Acertos | Acurácia |
|---|---|---|
| < 0,02 | 8 / 20 | 40% |
| 0,02 a 0,05 | 14 / 18 | 78% |
| ≥ 0,05 | 30 / 32 | 94% |

**Conclusão honesta**
- Ajustar as descrições **não melhorou** o resultado na amostra independente (73,3% → 70,0%). A subida no combinado (68,6% → 74,3%) está dentro do ruído estatístico dada a dimensão das amostras.
- A **margem é o sinal fiável**: a confiança alta acerta cerca de 94% e a baixa cerca de 40%. O score absoluto separa mal acertos e erros, por isso não há limiar de score.
- Os limiares de confiança foram escolhidos olhando para estas mesmas amostras, portanto o 94% é **otimista** e ainda não foi confirmado com uma amostra nova.
- Muitos erros vêm de lacunas na taxonomia (trânsito, consumo digital, assistência social, desporto) e de proposições genuinamente multi-tema.

Distribuição da confiança nas 683 proposições do primeiro mês: alta 475 (69,5%), media 95 (13,9%), baixa 113 (16,5%). Entre os não-PDL só 166 de 362 (46%) têm confiança alta.

## Como correr

**Pré-requisitos:** Python 3.11+; um projeto Supabase (a extensão `vector` é criada pelo `init-db`); uma chave da OpenAI com acesso a `text-embedding-3-small`.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env     # preencher DATABASE_URL (Supabase, Session pooler) e OPENAI_API_KEY
```

O `.env` nunca vai para o Git (`.gitignore`). `.env.example` tem só placeholders e os valores por defeito (janela de 7 dias, tipos `PL,PLP,PEC,PDL,MPV`, `MESES_DESPESAS=2`, limiares de confiança).

**Primeira carga, passo a passo** (janelas de 7 a 31 dias; nunca anos de histórico):

```bash
python -m src.pipeline init-db                                  # schema (sql/01 a 10), idempotente, sem DROP
python -m src.pipeline extract   --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline transform --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline load                                     # upsert; também carrega os temas
python -m src.pipeline embed-temas                              # embeddings dos 17 temas (só os novos)
python -m src.pipeline classify --limite 10                     # TESTE: mostra tokens, custo e top-3, não grava
python -m src.pipeline classify --tudo                          # classifica as proposições sem tema
```

**Rotina diária** (o que o GitHub Actions executa):

```bash
python -m src.pipeline run --incremental              # extract, transform, load e classify da janela nova
python -m src.pipeline run --incremental --despesas   # inclui as despesas (por defeito só no dia 1 do mês)
```

**Outros comandos:**

```bash
python -m src.pipeline classify --relatorio    # percentis, tema x tipo, confiança (só leitura)
python -m src.pipeline reclassify              # recalcula tema/margem/confiança sem API nem custo
python -m src.pipeline avaliar --rotulada docs/avaliacao/amostra_v2_rotulada.csv docs/avaliacao/amostra_v1_rotulada.csv
python -m src.pipeline amostra --nao-pdl 30 --pdl 0 --seed 7 --excluir docs/avaliacao/amostra_v1_rotulada.csv --saida data/avaliacao/nova.csv
python -m src.pipeline marcar-alertadas --ids ID [ID ...]
```

`extract --force` volta a pedir à API e substitui as páginas já gravadas da janela pedida; é a única exceção à regra de não alterar o `data/raw/`.

**Testes e qualidade:**

```bash
python -m pytest -q          # 187 testes, sem rede nem base de dados
python -m ruff check .
```

Os mesmos comandos existem no `Makefile` (`make test`, `make lint`, `make init-db`).

## Automação

### Rotina diária (GitHub Actions)

`python -m src.pipeline run --incremental` faz extract, transform, load e classify da janela
"última carga − 2 dias até hoje" (máx. 31 dias; 1.ª vez 7 dias). Idempotente; só gasta API de
embeddings nas proposições novas, e só exige `OPENAI_API_KEY` se houver alguma por classificar.
Pára na primeira etapa que falha, para a janela seguinte não avançar sobre dados incompletos.
Códigos de saída: 0 ok, 1 extract com falhas, 2 erro numa etapa, 3 já há uma execução em curso.

O workflow `.github/workflows/pipeline_diario.yml` corre-o todos os dias às 09:00 UTC (06:00 em
Brasília) e à mão (*Run workflow*). Falha se o pipeline falhar e guarda `data/raw` como artefacto
durante 30 dias.

**Secrets** (Settings → Secrets and variables → Actions → *New repository secret*):

| Secret | Valor |
|---|---|
| `DATABASE_URL` | connection string do Supabase em **Session pooler** (a ligação direta é só IPv6 e falha nos runners do GitHub) |
| `OPENAI_API_KEY` | chave da OpenAI com acesso a `text-embedding-3-small` |

Nunca os escreva no código nem em `.env.example`; o pipeline não os imprime.

### Alertas (n8n)

Uma hora depois, às 07h de Brasília, o n8n lê as views e envia os alertas no Telegram. Ver a
secção seguinte.

## Alertas diários (n8n)

O workflow `n8n/workflow_diario.json` corre todos os dias às **07h de `America/Sao_Paulo`** (11h em
Luanda), uma hora depois da rotina do GitHub Actions (09:00 UTC = 06h de Brasília), e tem dois ramos:

- **Saúde da ingestão:** lê `vw_ingestao_ultima` e envia um aviso no Telegram se alguma etapa
  (extract, transform, load, classify) estiver com estado diferente de `ok` ou se a última execução
  tiver mais de **26 h**. Se estiver tudo bem, não envia nada.
- **Alertas:** lê `vw_alertas_pendentes` (proposições de tema crítico, confiança alta, últimos 14 dias,
  ainda sem alerta), envia **no máximo 10 por mensagem**, agrupadas por tema, com tipo, número/ano,
  ementa e link para a Câmara. Só depois de o Telegram aceitar a mensagem chama
  `marcar_alertadas(ids)` com os ids enviados, para não os repetir. O que passar de 10 segue no
  envio do dia seguinte.

O n8n liga-se pelo papel **`n8n_alertas`** (`sql/10_papel_n8n.sql`), que só tem `SELECT` em
`vw_alertas_pendentes` e `vw_ingestao_ultima` e `EXECUTE` em `marcar_alertadas(integer[])`, sem acesso
às tabelas. `sql/09_alertas.sql` cria as views e a função. O papel é criado **sem password**: defina-a
fora do repositório com `ALTER ROLE n8n_alertas PASSWORD '...'`.

**Importar o workflow**

1. No n8n: *Workflows → Import from file* e escolha `n8n/workflow_diario.json`.
2. Crie as duas credenciais e associe-as aos nós: **Postgres** (Session pooler do Supabase, utilizador
   `n8n_alertas.<ref-do-projeto>`, SSL em *Require*; ver "Segurança e decisões") e **Telegram** (token do
   seu bot, criado no @BotFather).
3. Nos nós **Aviso de falha** e **Enviar alertas**, troque `COLOCA_AQUI_O_TEU_CHAT_ID` pelo seu
   `chat_id` (não o versione).
4. Em *Settings* do workflow, confirme o fuso `America/Sao_Paulo`: o nó só define "às 7h", e o
   fuso vem do workflow ou da instância.
5. Execute-o uma vez à mão e depois ative-o.

## Demonstração

Tabelas e views no Supabase:

![Tabelas e views no Supabase (Table Editor)](docs/prints/supabase_tabelas.png)

Execução manual do workflow diário no GitHub Actions (concluída com sucesso em 2 min):

![Execução do pipeline-diario no GitHub Actions](docs/prints/actions_run_verde.png)

Workflow no n8n, com os dois ramos (saúde da ingestão e alertas):

![Canvas do workflow no n8n](docs/prints/n8n_canvas.png)

Execução agendada no n8n:

<!-- ![Execução agendada no n8n](docs/prints/n8n_execucao_agendada.png) -->

Alerta recebido no Telegram, agrupado por tema:

![Mensagem de alerta no Telegram](docs/prints/telegram_alerta.png)

## Segurança e decisões

- **Segredos:** `DATABASE_URL` e `OPENAI_API_KEY` ficam no `.env` (fora do Git) e nos secrets do GitHub; o código nunca os imprime e os erros do SDK da OpenAI são reduzidos ao tipo e ao código HTTP.
- **Base fechada à API pública:** RLS ativo em todas as tabelas, sem policies. O pipeline liga como dono (`postgres`), que não é afetado.
- **Idempotência:** toda a carga é upsert; repetir uma execução não duplica nada, e o `classify` só toca em proposições sem tema.
- **Alterações destrutivas:** os ficheiros `sql/` não têm `DROP`, `TRUNCATE` nem `DELETE`.
- **Custo de IA controlado:** teste com `--limite 10` antes de classificar em massa, embeddings nunca recalculados.

### Ligação do n8n ao Supabase

- O n8n cloud liga-se ao Supabase pelo Session pooler com o papel n8n_alertas
  e a validação do certificado SSL está desligada ("Ignore SSL Issues") na
  credencial do n8n. A ligação continua cifrada (SSL em modo Require), mas o
  n8n não verifica a identidade do servidor.
- Motivo: o n8n cloud não confia na cadeia de certificados do pooler do Supabase
  (erro "The SSL certificate is not trusted"). Optou-se por desligar a
  validação em vez de gerir o certificado CA durante o projeto.
- Risco mitigado: o papel n8n_alertas não acede às tabelas. Só tem SELECT em
  vw_alertas_pendentes e vw_ingestao_ultima e EXECUTE em marcar_alertadas; as
  tabelas têm RLS ativo sem policies; os dados são públicos (API da Câmara).
- Melhoria futura: descarregar o certificado CA do Supabase (Project Settings →
  Database → SSL Configuration) e colá-lo no campo "CA Certificate" da
  credencial, voltando a ativar a validação. Outra alternativa é usar n8n self-hosted
  (por exemplo, na mesma rede da base), onde a cadeia de certificados é configurável.
- A password do papel e os tokens (Telegram, OpenAI) não estão no repositório:
  ficam nas credenciais do n8n e nos secrets do GitHub.

## Limitações

- O **trial do n8n cloud é limitado no tempo**: sem plano pago (ou n8n self-hosted) os alertas
  param, e com eles o aviso de falha da ingestão. A rotina do GitHub Actions continua a carregar
  dados.
- O GitHub **desativa os workflows agendados** de repositórios públicos após 60 dias sem atividade
  no repositório; é preciso reativá-los em *Actions* (ou fazer um commit).
- A classificação tem acurácia de cerca de 74% nas proposições não-PDL avaliadas (n=70); os
  alertas só usam confiança alta, mas podem ter erros (ver `docs/avaliacao.md`).
- A avaliação tem **amostras pequenas** (70 não-PDL), **um único rotulador** e temas que se sobrepõem
  (uma proposição pode caber em dois), por isso os intervalos de confiança são largos.
- **Sem dados de autoria**: não se sabe quem apresentou cada proposição.
- A base foi construída sobre **uma janela de cerca de 30 dias** (04/11 a 03/12/2026) mais a rotina diária; 44% do primeiro mês são PDL de radiodifusão, o que enviesa as proporções.
- **Ementas com `?` literal** vindas da API (2 em 683) não são tratadas (limitação conhecida, `spec.md` §17).
- A taxonomia não tem tema para trânsito, consumo digital, assistência social nem desporto.

## Melhorias futuras

- Novos temas: **Trânsito**, **Consumo e Direitos Digitais**, **Assistência Social** e **Desporto**.
- **Segundo tema por proposição** (top-2), para os casos multi-tema.
- Extrair **dados de autoria** das proposições e criar os indicadores de deputados e partidos mais ativos.
- **n8n self-hosted**, ou importar o certificado CA do Supabase e voltar a validar o SSL.
- **Validar o limiar de confiança** com uma amostra nova de 30 itens de confiança "alta" fora dos PDL, e um segundo rotulador.
- Preencher `docs/modelo-dados.md` com o dicionário de dados.

## Estrutura do repositório

```text
.
├── config/temas.yaml          # os 17 temas, descrições e marca de crítico
├── sql/                       # schema, índices, views, RLS, IA, alertas, papel n8n (01 a 10)
├── src/
│   ├── extract/               # cliente HTTP, paginação, retry, gravação do raw
│   ├── transform/             # normalização, validação, quarentena
│   ├── load/                  # ligação ao Postgres e upserts
│   ├── ai/                    # embeddings, cosseno, confiança, avaliação
│   ├── incremental.py         # janela da rotina diária e bloqueio
│   ├── config.py
│   └── pipeline.py            # CLI e orquestração
├── n8n/workflow_diario.json   # workflow exportado, sem credenciais nem chat_id
├── .github/workflows/         # pipeline_diario.yml (cron diário)
├── docs/                      # avaliacao.md, amostras rotuladas, prints, modelo-dados.md
├── tests/                     # 187 testes (pytest)
├── notebooks/                 # exploração da API
└── contexto.md, prd.md, spec.md, AGENTS.md
```

## Autoria

Filomena Baptista. Projeto Integrador da pós-graduação em Engenharia de Dados e IA (Xperiun). O repositório não tem ficheiro de licença: é um trabalho académico e não está licenciado para reutilização.
