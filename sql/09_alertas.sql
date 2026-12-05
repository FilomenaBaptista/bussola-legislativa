-- Alertas pendentes: proposições de tema crítico, classificadas com confiança alta e
-- ainda não alertadas (proposicoes.alertado_em IS NULL). Depende de sql/07.
-- Depois de enviar o alerta, `marcar-alertadas --ids ...` preenche alertado_em.
CREATE OR REPLACE VIEW vw_alertas_pendentes AS
SELECT p.id,
       p.sigla_tipo AS tipo,
       p.numero,
       p.ano,
       t.nome AS tema,
       CASE WHEN length(p.ementa) > 300 THEN left(p.ementa, 299) || '…' ELSE p.ementa END AS ementa,
       'https://www.camara.leg.br/propostas-legislativas/' || p.id AS link
FROM proposicoes p
JOIN temas t ON t.id = p.tema_id
WHERE t.critico
  AND p.tema_confianca = 'alta'
  AND p.alertado_em IS NULL;
