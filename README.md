# Bússola Pública

Os analistas da Bússola Pública leem o site da Câmara dos Deputados à mão para montar um relatório semanal, sem base de dados, sem histórico e sem classificação consistente.
Este projeto é um pipeline ETL com IA que ingere os dados abertos da Câmara, classifica as proposições por tema e entrega alertas.

> 🚧 Em construção.

## Início rápido

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scriptsctivate
pip install -r requirements.txt
cp .env.example .env            # preencher DATABASE_URL (Supabase, Session pooler)

python -m src.pipeline init-db  # cria o schema (sql/01 a 06); idempotente, sem DROP
python -m src.pipeline extract   --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline transform --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline load
```

`init-db` aplica `sql/01_schema.sql`, `02_indices.sql`, `03_views_indicadores.sql`,
`04_seguranca.sql`, `05_ia_colunas.sql` e `06_proposicoes_margem.sql` por ordem (tudo `IF NOT EXISTS` / `CREATE OR REPLACE`), pode correr-se
quantas vezes for preciso e nunca mostra a `DATABASE_URL`. Atalho: `make init-db`.
O `04` ativa a Row Level Security sem policies, para bloquear a API pública do Supabase;
o pipeline liga pelo papel `postgres`, que não é afetado.
