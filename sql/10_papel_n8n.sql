-- Papel de mínimo privilégio para o n8n (alertas). Idempotente.
--
-- O n8n só precisa de: ler os alertas pendentes, ver o estado da última ingestão e
-- marcar alertas enviados. Por isso o papel NÃO tem acesso às tabelas.
--
-- Porque é que o RLS (sql/04) não o afeta: as tabelas têm RLS ligado e sem políticas,
-- o que bloqueia qualquer papel que as aceda diretamente (exceto o dono e papéis com
-- BYPASSRLS). As duas views correm com os privilégios do DONO (o PostgreSQL só usa os
-- do chamador se a view tiver security_invoker, que aqui não está ativo), e a função
-- marcar_alertadas é SECURITY DEFINER (corre como o dono). O dono não está sujeito ao
-- RLS das suas tabelas. Logo, o n8n_alertas lê e marca através desses três objetos, e
-- uma consulta direta a `proposicoes` continua a falhar com "permission denied".
--
-- PASSWORD: o ficheiro não contém nenhuma. O papel é criado com LOGIN mas sem password,
-- por isso não consegue autenticar-se até alguém definir uma, fora do repositório:
--     ALTER ROLE n8n_alertas PASSWORD '<password-forte-gerada-por-si>';
-- (no pooler do Supabase o utilizador de ligação é n8n_alertas.<ref-do-projeto>)

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n8n_alertas') THEN
        CREATE ROLE n8n_alertas LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

-- Garante que não há privilégios herdados nas tabelas (idempotente, só retira).
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM n8n_alertas;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM n8n_alertas;

GRANT USAGE ON SCHEMA public TO n8n_alertas;
GRANT SELECT ON vw_alertas_pendentes, vw_ingestao_ultima TO n8n_alertas;
GRANT EXECUTE ON FUNCTION marcar_alertadas(integer[]) TO n8n_alertas;
