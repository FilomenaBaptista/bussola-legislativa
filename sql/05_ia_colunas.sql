-- Camada de IA (spec §8): hash do texto embebido, para só recalcular o embedding
-- de um tema se a descrição (ou o modelo) mudar. Aditivo e idempotente.

ALTER TABLE temas ADD COLUMN IF NOT EXISTS descricao_hash TEXT;
