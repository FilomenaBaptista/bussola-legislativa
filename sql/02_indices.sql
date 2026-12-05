-- Índices (spec.md §6). Idempotente.

CREATE INDEX IF NOT EXISTS idx_prop_data      ON proposicoes (data_apresentacao DESC);
CREATE INDEX IF NOT EXISTS idx_prop_tema      ON proposicoes (tema_id);
CREATE INDEX IF NOT EXISTS idx_prop_pendentes ON proposicoes (id) WHERE tema_id IS NULL;
CREATE INDEX IF NOT EXISTS idx_votacoes_data  ON votacoes (data DESC);
CREATE INDEX IF NOT EXISTS idx_despesas_dep   ON despesas (deputado_id, ano, mes);
CREATE INDEX IF NOT EXISTS idx_log_etapa      ON ingestao_log (etapa, iniciado_em DESC);
