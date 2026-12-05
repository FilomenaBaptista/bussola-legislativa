-- Views de indicadores (spec.md §14). CREATE OR REPLACE: re-executável sem DROP.

-- sigla_tipo vem no fim: CREATE OR REPLACE VIEW só aceita colunas novas no fim
-- (mudar a ordem exigiria DROP VIEW, que não fazemos sem confirmação).
CREATE OR REPLACE VIEW vw_proposicoes_por_tema_semana AS
SELECT date_trunc('week', p.data_apresentacao)::date AS semana,
       t.nome AS tema,
       count(*) AS total,
       p.sigla_tipo
FROM proposicoes p
JOIN temas t ON t.id = p.tema_id
GROUP BY 1, 2, 4;

CREATE OR REPLACE VIEW vw_top_despesas_deputado AS
SELECT d.nome, sum(x.valor_documento) AS total   -- valor_liquido tem sinal anómalo (spec §17)
FROM despesas x
JOIN deputados d ON d.id = x.deputado_id
GROUP BY d.nome;

CREATE OR REPLACE VIEW vw_qualidade_classificacao AS
SELECT count(*) FILTER (WHERE tema_id IS NOT NULL) * 100.0 / NULLIF(count(*), 0) AS pct_classificadas,
       avg(tema_score) AS score_medio
FROM proposicoes;
