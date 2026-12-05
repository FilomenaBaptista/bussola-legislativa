-- Nível de confiança da classificação, derivado da margem entre o 1.º e o 2.º tema
-- (limiares em configuração; ver spec §8). Aditivo e idempotente.

ALTER TABLE proposicoes
    ADD COLUMN IF NOT EXISTS tema_confianca TEXT
    CHECK (tema_confianca IN ('alta', 'media', 'baixa'));
