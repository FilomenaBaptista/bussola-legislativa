-- Camada de alertas (n8n). Idempotente: CREATE OR REPLACE, sem DROP.
-- Depende de sql/07 (tema_confianca). Os privilégios do papel do n8n estão em sql/10.

-- Proposições dos últimos 14 dias, de tema crítico, com confiança alta e ainda não
-- alertadas (alertado_em IS NULL). Quem alerta chama marcar_alertadas(ids) depois.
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
  AND p.alertado_em IS NULL
  AND p.data_apresentacao >= (now() AT TIME ZONE 'America/Sao_Paulo')::date - 14;

-- Última execução registada de cada etapa (extract, transform, load, classify).
CREATE OR REPLACE VIEW vw_ingestao_ultima AS
SELECT DISTINCT ON (etapa)
       etapa,
       estado,
       recurso,
       lidos,
       validos,
       custo_usd,
       iniciado_em,
       terminado_em,
       mensagem
FROM ingestao_log
ORDER BY etapa, iniciado_em DESC NULLS LAST, id DESC;

-- Marca como alertadas as proposições indicadas que ainda não o estavam e devolve os
-- ids realmente marcados. SECURITY DEFINER: corre com os privilégios do dono, para o
-- papel do n8n não precisar de UPDATE nas tabelas. search_path fixo (boa prática).
CREATE OR REPLACE FUNCTION marcar_alertadas(ids integer[])
RETURNS SETOF integer
LANGUAGE sql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    UPDATE proposicoes
       SET alertado_em = now()
     WHERE id = ANY(ids)
       AND alertado_em IS NULL
    RETURNING id;
$$;

-- Por defeito o PostgreSQL dá EXECUTE a PUBLIC, e o Supabase dá privilégios aos papéis
-- da API REST (anon, authenticated) em objetos novos: retira-os, para que estes objetos
-- não fiquem expostos pela API pública. Só o dono e quem receber GRANT (sql/10) os usa.
REVOKE ALL ON FUNCTION marcar_alertadas(integer[]) FROM PUBLIC;
REVOKE ALL ON vw_alertas_pendentes, vw_ingestao_ultima FROM PUBLIC;
DO $$
DECLARE papel text;
BEGIN
    FOREACH papel IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = papel) THEN
            EXECUTE format('REVOKE ALL ON FUNCTION marcar_alertadas(integer[]) FROM %I', papel);
            EXECUTE format('REVOKE ALL ON vw_alertas_pendentes, vw_ingestao_ultima FROM %I', papel);
        END IF;
    END LOOP;
END
$$;
