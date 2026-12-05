-- Schema da Bússola Legislativa (spec.md §6).
-- Idempotente: só CREATE ... IF NOT EXISTS. Sem DROP, TRUNCATE nem DELETE.

CREATE EXTENSION IF NOT EXISTS vector;

-- DIMENSÕES
CREATE TABLE IF NOT EXISTS partidos (
    id            INTEGER PRIMARY KEY,
    sigla         TEXT NOT NULL,
    nome          TEXT,
    uri           TEXT,
    atualizado_em TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS deputados (
    id             INTEGER PRIMARY KEY,
    nome           TEXT NOT NULL,
    partido_id     INTEGER REFERENCES partidos(id),
    sigla_uf       CHAR(2),
    id_legislatura INTEGER,
    email          TEXT,
    uri            TEXT,
    atualizado_em  TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS temas (
    id        SERIAL PRIMARY KEY,
    nome      TEXT UNIQUE NOT NULL,
    descricao TEXT NOT NULL,
    critico   BOOLEAN DEFAULT FALSE,   -- usado pelo alerta
    embedding vector(1536)
);

-- FATOS
CREATE TABLE IF NOT EXISTS proposicoes (
    id                INTEGER PRIMARY KEY,
    sigla_tipo        TEXT NOT NULL,
    numero            INTEGER,
    ano               INTEGER,               -- pode ser 0 na API; não faz parte da chave
    ementa            TEXT NOT NULL CHECK (btrim(ementa) <> ''),
    data_apresentacao TIMESTAMPTZ NOT NULL,  -- API sem fuso -> America/Sao_Paulo
    uri               TEXT,
    -- camada de IA
    tema_id           INTEGER REFERENCES temas(id),
    tema_score        REAL,
    embedding         vector(1536),
    classificado_em   TIMESTAMPTZ,
    modelo_embedding  TEXT,
    -- alerta n8n (spec.md §9)
    alertado_em       TIMESTAMPTZ,
    atualizado_em     TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS votacoes (
    id          TEXT PRIMARY KEY,
    data        TIMESTAMPTZ NOT NULL,
    descricao   TEXT,
    aprovacao   SMALLINT,                    -- 1 aprovada / 0 rejeitada / NULL
    sigla_orgao TEXT,
    uri         TEXT
);

-- N:N: uma votação afeta várias proposições. SEM FK para proposicoes: as votações
-- referem proposições antigas (só 17 de 116 objetos estavam nas proposições da janela).
CREATE TABLE IF NOT EXISTS votacoes_proposicoes (
    votacao_id    TEXT NOT NULL REFERENCES votacoes(id),
    proposicao_id INTEGER NOT NULL,
    PRIMARY KEY (votacao_id, proposicao_id)
);

CREATE TABLE IF NOT EXISTS despesas (
    id              BIGSERIAL PRIMARY KEY,
    deputado_id     INTEGER NOT NULL REFERENCES deputados(id),
    ano             SMALLINT NOT NULL,       -- mês de referência do pedido
    mes             SMALLINT NOT NULL,
    tipo_despesa    TEXT,
    fornecedor      TEXT,
    cnpj_cpf        TEXT,                    -- 14 dígitos (CNPJ) ou 11 (CPF)
    data_documento  DATE,                    -- pode ser nula e cair fora do mês de referência
    valor_documento NUMERIC(14,2) NOT NULL,  -- validado: > 0
    valor_glosa     NUMERIC(14,2),
    valor_liquido   NUMERIC(14,2),           -- como vem da API; sem CHECK (ver spec §17)
    cod_documento   TEXT NOT NULL,
    UNIQUE (deputado_id, cod_documento)
);

-- CONTROLO
CREATE TABLE IF NOT EXISTS ingestao_log (
    id            BIGSERIAL PRIMARY KEY,
    etapa         TEXT NOT NULL,             -- extract | transform | load | classify
    recurso       TEXT,
    janela_inicio DATE,
    janela_fim    DATE,
    lidos         INTEGER,
    validos       INTEGER,
    quarentena    INTEGER,
    custo_usd     NUMERIC(10,6),
    estado        TEXT,                      -- ok | erro
    mensagem      TEXT,
    iniciado_em   TIMESTAMPTZ DEFAULT now(),
    terminado_em  TIMESTAMPTZ
);
