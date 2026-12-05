-- Views que dependem da camada de IA (proposicoes.tema_id/tema_score/tema_confianca, sql/07).
-- CREATE OR REPLACE: re-executável; novas colunas só podem entrar no fim (sem DROP VIEW).

-- Por semana, tema, tipo e confiança (alta | media | baixa): `total` conta cada combinação.
-- Colunas: semana, tema, total, sigla_tipo, confianca.
CREATE OR REPLACE VIEW vw_proposicoes_por_tema_semana AS
SELECT date_trunc('week', p.data_apresentacao)::date AS semana,
       t.nome AS tema,
       count(*) AS total,
       p.sigla_tipo,
       p.tema_confianca AS confianca
FROM proposicoes p
JOIN temas t ON t.id = p.tema_id
GROUP BY 1, 2, 4, 5;

-- Cobertura da classificação e % de classificadas por nível de confiança (as três somam 100).
CREATE OR REPLACE VIEW vw_qualidade_classificacao AS
SELECT count(*) FILTER (WHERE tema_id IS NOT NULL) * 100.0 / NULLIF(count(*), 0) AS pct_classificadas,
       avg(tema_score) AS score_medio,
       count(*) FILTER (WHERE tema_confianca = 'alta') * 100.0
           / NULLIF(count(*) FILTER (WHERE tema_id IS NOT NULL), 0) AS pct_confianca_alta,
       count(*) FILTER (WHERE tema_confianca = 'media') * 100.0
           / NULLIF(count(*) FILTER (WHERE tema_id IS NOT NULL), 0) AS pct_confianca_media,
       count(*) FILTER (WHERE tema_confianca = 'baixa') * 100.0
           / NULLIF(count(*) FILTER (WHERE tema_id IS NOT NULL), 0) AS pct_confianca_baixa
FROM proposicoes;
