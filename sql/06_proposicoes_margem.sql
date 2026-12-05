-- Margem entre o 1.º e o 2.º tema (score1 - score2) por proposição: diz o quão
-- "decidida" foi a classificação. Aditivo e idempotente.

ALTER TABLE proposicoes ADD COLUMN IF NOT EXISTS tema_margem REAL;
