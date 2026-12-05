# Modelo de dados

Dicionário de dados da base PostgreSQL (Supabase). A fonte de verdade é [`sql/01_schema.sql`](../sql/01_schema.sql) e as migrações aditivas `sql/05` a `sql/10`; este documento descreve o que lá está e não acrescenta nada. Contagens de linhas e contexto de uso estão no [`README.md`](../README.md).

## Diagrama ER

O diagrama mostra as colunas reais. A relação `votacoes_proposicoes` → `proposicoes` está a tracejado porque **não existe como chave estrangeira** (ver [Decisões de desenho](#decisões-de-desenho)).

```mermaid
erDiagram
    partidos ||--o{ deputados : "partido_id"
    deputados ||--o{ despesas : "deputado_id"
    temas ||--o{ proposicoes : "tema_id"
    votacoes ||--o{ votacoes_proposicoes : "votacao_id"
    proposicoes ||..o{ votacoes_proposicoes : "proposicao_id (sem FK)"

    partidos {
        int id PK
        text sigla
        text nome
        text uri
        timestamptz atualizado_em
    }
    deputados {
        int id PK
        text nome
        int partido_id FK
        char sigla_uf
        int id_legislatura
        text email
        text uri
        timestamptz atualizado_em
    }
    temas {
        serial id PK
        text nome UK
        text descricao
        boolean critico
        vector embedding
        text descricao_hash
    }
    proposicoes {
        int id PK
        text sigla_tipo
        int numero
        int ano
        text ementa
        timestamptz data_apresentacao
        text uri
        int tema_id FK
        real tema_score
        real tema_margem
        text tema_confianca
        vector embedding
        timestamptz classificado_em
        text modelo_embedding
        timestamptz alertado_em
        timestamptz atualizado_em
    }
    votacoes {
        text id PK
        timestamptz data
        text descricao
        smallint aprovacao
        text sigla_orgao
        text uri
    }
    votacoes_proposicoes {
        text votacao_id PK, FK
        int proposicao_id PK
    }
    despesas {
        bigserial id PK
        int deputado_id FK
        smallint ano
        smallint mes
        text tipo_despesa
        text fornecedor
        text cnpj_cpf
        date data_documento
        numeric valor_documento
        numeric valor_glosa
        numeric valor_liquido
        text cod_documento
    }
    ingestao_log {
        bigserial id PK
        text etapa
        text recurso
        date janela_inicio
        date janela_fim
        int lidos
        int validos
        int quarentena
        numeric custo_usd
        text estado
        text mensagem
        timestamptz iniciado_em
        timestamptz terminado_em
    }
```

`ingestao_log` não tem relações: regista as execuções do pipeline. Em `votacoes_proposicoes` as duas colunas formam em conjunto a chave primária. Nos tipos do diagrama, `vector` é `vector(1536)`, `numeric` é `NUMERIC(14,2)` (`NUMERIC(10,6)` em `custo_usd`) e `char` é `CHAR(2)`.

## Dimensões

### `partidos`
Partidos políticos. **PK:** `id`.

| Coluna | Tipo | Descrição |
|---|---|---|
| `id` | INTEGER | id do partido na API da Câmara |
| `sigla` | TEXT NOT NULL | sigla do partido |
| `nome` | TEXT | nome completo |
| `uri` | TEXT | endereço do recurso na API |
| `atualizado_em` | TIMESTAMPTZ | última alteração (por defeito `now()`; o upsert atualiza-a só se algo mudou) |

### `deputados`
Deputados. **PK:** `id`. **FK:** `partido_id` → `partidos(id)`.

| Coluna | Tipo | Descrição |
|---|---|---|
| `id` | INTEGER | id do deputado na API |
| `nome` | TEXT NOT NULL | nome |
| `partido_id` | INTEGER | partido (extraído da URI do partido na API) |
| `sigla_uf` | CHAR(2) | estado |
| `id_legislatura` | INTEGER | legislatura |
| `email` | TEXT | email |
| `uri` | TEXT | recurso na API |
| `atualizado_em` | TIMESTAMPTZ | última alteração |

### `temas`
Taxonomia de 17 temas (carregada de `config/temas.yaml`). **PK:** `id` (serial). **Único:** `nome`.

| Coluna | Tipo | Descrição |
|---|---|---|
| `id` | SERIAL | identificador interno |
| `nome` | TEXT NOT NULL UNIQUE | nome do tema; é a chave do upsert |
| `descricao` | TEXT NOT NULL | descrição que, com o nome, é transformada em embedding |
| `critico` | BOOLEAN | `true` nos temas que geram alerta |
| `embedding` | vector(1536) | embedding de `"{nome}: {descricao}"` (modelo `text-embedding-3-small`) |
| `descricao_hash` | TEXT | hash do texto e do modelo embebidos (`sql/05`); só se recalcula o embedding se mudar |

O upsert de `temas` atualiza apenas `descricao` e `critico`: nunca toca em `embedding`.

## Factos

### `proposicoes`
Proposições legislativas (PL, PLP, PEC, PDL, MPV) apresentadas. **PK:** `id`. **FK:** `tema_id` → `temas(id)`.

| Coluna | Tipo | Descrição |
|---|---|---|
| `id` | INTEGER | id da proposição na API |
| `sigla_tipo` | TEXT NOT NULL | tipo (PL, PLP, PEC, PDL, MPV) |
| `numero`, `ano` | INTEGER | número e ano; `ano` pode ser 0 na API e não faz parte da chave |
| `ementa` | TEXT NOT NULL | resumo oficial; não pode ser vazio (`CHECK`) |
| `data_apresentacao` | TIMESTAMPTZ NOT NULL | a API não envia fuso: assume-se `America/Sao_Paulo` |
| `uri` | TEXT | recurso na API |
| `atualizado_em` | TIMESTAMPTZ | última alteração dos dados da API |
| *colunas de IA e de alerta* | | ver a secção seguinte |

### `votacoes`
Votações. **PK:** `id` (texto).

| Coluna | Tipo | Descrição |
|---|---|---|
| `id` | TEXT | id da votação na API |
| `data` | TIMESTAMPTZ NOT NULL | data e hora |
| `descricao` | TEXT | descrição |
| `aprovacao` | SMALLINT | 1 aprovada, 0 rejeitada, `NULL` desconhecido |
| `sigla_orgao` | TEXT | órgão que votou |
| `uri` | TEXT | recurso na API |

### `despesas`
Despesas da cota parlamentar, extraídas só dos últimos `MESES_DESPESAS` meses. **PK:** `id` (bigserial). **FK:** `deputado_id` → `deputados(id)`. **Único:** `(deputado_id, cod_documento)`, que é a chave do upsert.

| Coluna | Tipo | Descrição |
|---|---|---|
| `id` | BIGSERIAL | identificador interno |
| `deputado_id` | INTEGER NOT NULL | deputado |
| `ano`, `mes` | SMALLINT NOT NULL | mês de referência do pedido à API |
| `tipo_despesa`, `fornecedor` | TEXT | categoria e fornecedor |
| `cnpj_cpf` | TEXT | CNPJ (14 dígitos) ou CPF (11) |
| `data_documento` | DATE | data do documento; pode ser nula e cair fora do mês de referência |
| `valor_documento` | NUMERIC(14,2) NOT NULL | valor do documento; a validação exige `> 0` |
| `valor_glosa` | NUMERIC(14,2) | valor glosado |
| `valor_liquido` | NUMERIC(14,2) | **como vem da API**, sem `CHECK`: na maioria das linhas é negativo (anomalia conhecida, `spec.md` §17) |
| `cod_documento` | TEXT NOT NULL | código do documento |

## Tabela-ponte

### `votacoes_proposicoes`
Relação N:N entre votações e proposições (uma votação pode afetar várias proposições). **PK composta:** `(votacao_id, proposicao_id)`. **FK:** `votacao_id` → `votacoes(id)`. `proposicao_id` (INTEGER NOT NULL) **não tem FK**.

## Controlo

### `ingestao_log`
Registo das execuções do pipeline, uma linha por etapa e recurso. **PK:** `id` (bigserial). Sem FK.

| Coluna | Tipo | Descrição |
|---|---|---|
| `etapa` | TEXT NOT NULL | `extract`, `transform`, `load` ou `classify` |
| `recurso` | TEXT | recurso ou tabela (ou `incremental` na rotina diária) |
| `janela_inicio`, `janela_fim` | DATE | janela de datas processada, quando aplicável |
| `lidos`, `validos`, `quarentena` | INTEGER | contagens da etapa |
| `custo_usd` | NUMERIC(10,6) | custo em embeddings (só no `classify`) |
| `estado` | TEXT | `ok` ou `erro` |
| `mensagem` | TEXT | detalhe (JSON com contagens, ou o motivo do erro, sem segredos) |
| `iniciado_em`, `terminado_em` | TIMESTAMPTZ | início (por defeito `now()`) e fim |

## Colunas de IA e de alerta em `proposicoes`

| Coluna | Tipo | Significado |
|---|---|---|
| `embedding` | vector(1536) | vetor da ementa (`text-embedding-3-small`, 1536 dimensões). Calculado uma só vez; nunca se recalcula |
| `modelo_embedding` | TEXT | modelo que gerou o `embedding` |
| `tema_id` | INTEGER → `temas` | tema atribuído: o de maior similaridade de cosseno com a ementa. `NULL` = ainda por classificar |
| `tema_score` | REAL | cosseno entre a ementa e o tema atribuído (quanto maior, mais parecidos) |
| `tema_margem` | REAL | `score do 1.º tema − score do 2.º` (`sql/06`): mede o quão decidida foi a classificação |
| `tema_confianca` | TEXT | `alta`, `media` ou `baixa`, derivada da `tema_margem` com os limiares de `CONFIANCA_ALTA_MARGEM` (0,05) e `CONFIANCA_MEDIA_MARGEM` (0,02) (`sql/07`, `CHECK`) |
| `classificado_em` | TIMESTAMPTZ | quando foi classificada (ou reclassificada) |
| `alertado_em` | TIMESTAMPTZ | quando foi incluída num alerta do n8n; `NULL` = ainda não alertada |

O upsert da carga **nunca atualiza** estas colunas: só são escritas pelo `classify`, pelo `reclassify` e por `marcar_alertadas`.

## Índices

| Índice | Tabela e colunas | Para quê |
|---|---|---|
| `idx_prop_data` | `proposicoes (data_apresentacao DESC)` | proposições mais recentes primeiro |
| `idx_prop_tema` | `proposicoes (tema_id)` | agrupar por tema |
| `idx_prop_pendentes` | `proposicoes (id) WHERE tema_id IS NULL` | índice parcial: encontrar as por classificar |
| `idx_votacoes_data` | `votacoes (data DESC)` | votações recentes |
| `idx_despesas_dep` | `despesas (deputado_id, ano, mes)` | despesas por deputado e mês |
| `idx_log_etapa` | `ingestao_log (etapa, iniciado_em DESC)` | última execução por etapa |

Além destes, as chaves primárias e as restrições `UNIQUE` criam os seus índices. Não há índice vetorial (`pgvector`) nos embeddings: a comparação de cosseno é feita em Python, não na base.

## Views e função

| Objeto | Definida em | Para que serve | Quem usa |
|---|---|---|---|
| `vw_proposicoes_por_tema_semana` | `sql/08` | total de proposições por semana, tema, tipo e confiança (`semana`, `tema`, `total`, `sigla_tipo`, `confianca`) | análise (indicador "proposições por tema por semana") |
| `vw_top_despesas_deputado` | `sql/03` | soma de `valor_documento` por deputado | análise |
| `vw_qualidade_classificacao` | `sql/08` | % classificadas, score médio e % por nível de confiança | acompanhamento da IA |
| `vw_alertas_pendentes` | `sql/09` | proposições dos **últimos 14 dias**, de tema crítico, confiança `alta` e `alertado_em IS NULL`, com `id`, `tipo`, `numero`, `ano`, `tema`, `ementa` (máx. 300 caracteres) e `link` para a Câmara | **papel `n8n_alertas`** (alertas) |
| `vw_ingestao_ultima` | `sql/09` | última execução registada de cada etapa, com estado e datas | **papel `n8n_alertas`** (aviso de falha da ingestão) |
| `marcar_alertadas(ids integer[])` | `sql/09` | função `SECURITY DEFINER`: preenche `alertado_em` só onde está vazio e devolve os ids marcados | **papel `n8n_alertas`**, depois de enviar a mensagem |

O papel `n8n_alertas` (`sql/10`) só tem `SELECT` nas duas views de alertas e `EXECUTE` na função, e nenhum acesso às tabelas. As views e a função retiram o acesso a `PUBLIC`, `anon` e `authenticated`.

## Decisões de desenho

- **Sem FK em `votacoes_proposicoes.proposicao_id`.** As votações referem proposições antigas, fora da janela carregada: numa verificação feita na altura (comentário em `sql/01_schema.sql`), só 17 de 116 objetos de votação estavam nas proposições da janela. Com FK, quase todas as ligações seriam rejeitadas. A consequência é que `proposicao_id` pode não existir em `proposicoes`.
- **RLS ativo, sem policies** (`sql/04_seguranca.sql`) em todas as tabelas. Bloqueia qualquer acesso pela API pública do Supabase (`anon`, `authenticated`). O pipeline liga como dono (`postgres`), que não é afetado. O n8n acede por views e por uma função que correm com os privilégios do dono, e por isso o RLS não o afeta, ao contrário do acesso direto às tabelas, que o papel `n8n_alertas` não tem.
- **Upsert com `IS DISTINCT FROM`.** A carga usa `INSERT ... ON CONFLICT DO UPDATE ... WHERE ROW(colunas antigas) IS DISTINCT FROM ROW(novas)`. Só atualiza a linha se algum valor mudou, e é o que torna a carga idempotente: repetir sobre os mesmos dados dá 0 inseridas e 0 atualizadas. `NULL` compara-se corretamente (um `=` daria sempre falso). Uma transação por lote de 500.
- **Colunas de IA fora do upsert.** Recarregar uma proposição nunca apaga o tema nem o embedding.
- **Migrações aditivas.** `sql/05` a `07` usam `ADD COLUMN IF NOT EXISTS`, e os ficheiros `sql/` não têm `DROP`, `TRUNCATE` nem `DELETE`: o `init-db` pode correr-se várias vezes.
- **Datas com fuso.** Colunas de data e hora são `TIMESTAMPTZ`; a API não envia fuso e assume-se `America/Sao_Paulo`.

## Limitações

- **Sem dados de autoria:** não há tabela nem coluna com os autores de cada proposição, porque o pipeline não os extrai. Não é possível, por isso, saber que deputado ou partido apresentou uma proposição.
- `votacoes_proposicoes.proposicao_id` pode referir proposições que não estão na base (ver acima).
- `valor_liquido` das despesas guarda-se como vem da API e é negativo na maioria das linhas; os totais usam `valor_documento`.
- `ano` de `proposicoes` pode ser 0 na API.
