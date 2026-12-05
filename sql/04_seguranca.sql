-- Row Level Security em todas as tabelas, SEM policies: bloqueia o acesso pela
-- API pública do Supabase (anon/authenticated). O pipeline liga pelo papel
-- postgres, que contorna a RLS. Idempotente (ENABLE repetido é inofensivo).

ALTER TABLE partidos             ENABLE ROW LEVEL SECURITY;
ALTER TABLE deputados            ENABLE ROW LEVEL SECURITY;
ALTER TABLE temas                ENABLE ROW LEVEL SECURITY;
ALTER TABLE proposicoes          ENABLE ROW LEVEL SECURITY;
ALTER TABLE votacoes             ENABLE ROW LEVEL SECURITY;
ALTER TABLE votacoes_proposicoes ENABLE ROW LEVEL SECURITY;
ALTER TABLE despesas             ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestao_log         ENABLE ROW LEVEL SECURITY;
