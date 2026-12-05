-- Views de indicadores (spec.md §14). CREATE OR REPLACE: re-executável sem DROP.
--
-- vw_proposicoes_por_tema_semana e vw_qualidade_classificacao dependem de colunas
-- da camada de IA (tema_confianca, sql/07) e por isso são definidas em
-- sql/08_views_confianca.sql. Não as redefinir aqui: CREATE OR REPLACE VIEW não
-- aceita remover colunas, e o init-db volta a aplicar todos os ficheiros.

CREATE OR REPLACE VIEW vw_top_despesas_deputado AS
SELECT d.nome, sum(x.valor_documento) AS total   -- valor_liquido tem sinal anómalo (spec §17)
FROM despesas x
JOIN deputados d ON d.id = x.deputado_id
GROUP BY d.nome;
