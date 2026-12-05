# Bússola Pública

Os analistas da Bússola Pública leem o site da Câmara dos Deputados à mão para montar um relatório semanal, sem base de dados, sem histórico e sem classificação consistente.
Este projeto é um pipeline ETL com IA que ingere os dados abertos da Câmara, classifica as proposições por tema e entrega alertas.

> 🚧 Em construção.

## Início rápido

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # preencher DATABASE_URL (Supabase, Session pooler)

python -m src.pipeline init-db  # cria o schema (sql/01 a 10); idempotente, sem DROP
python -m src.pipeline extract   --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline transform --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline load
```

`init-db` aplica todos os `sql/NN_*.sql` por ordem (tudo `IF NOT EXISTS` / `CREATE OR REPLACE`), pode correr-se
quantas vezes for preciso e nunca mostra a `DATABASE_URL`. Atalho: `make init-db`.
O `04` ativa a Row Level Security sem policies, para bloquear a API pública do Supabase;
o pipeline liga pelo papel `postgres`, que não é afetado.

## Rotina diária (GitHub Actions)

`python -m src.pipeline run --incremental` faz extract, transform, load e classify da janela
"última carga − 2 dias até hoje" (máx. 31 dias; 1.ª vez 7 dias). Idempotente; só gasta API de
embeddings nas proposições novas, e só exige `OPENAI_API_KEY` se houver alguma por classificar.
Códigos de saída: 0 ok, 1 extract com falhas, 2 erro numa etapa, 3 já há uma execução em curso.

O workflow `.github/workflows/pipeline_diario.yml` corre-o todos os dias às 09:00 UTC (06:00 em
Brasília) e à mão (*Run workflow*). Falha se o pipeline falhar e guarda `data/raw` como artefacto
durante 30 dias.

**Secrets** (Settings → Secrets and variables → Actions → *New repository secret*):

| Secret | Valor |
|---|---|
| `DATABASE_URL` | connection string do Supabase em **Session pooler** (a ligação direta é só IPv6 e falha nos runners do GitHub) |
| `OPENAI_API_KEY` | chave da OpenAI com acesso a `text-embedding-3-small` |

Nunca os escreva no código nem em `.env.example`; o pipeline não os imprime.

## Alertas (n8n)

`sql/09_alertas.sql` cria `vw_alertas_pendentes` (tema crítico, confiança alta, últimos 14 dias,
ainda sem `alertado_em`), `vw_ingestao_ultima` (última execução de cada etapa) e a função
`marcar_alertadas(ids integer[])`. `sql/10_papel_n8n.sql` cria o papel `n8n_alertas`, que só vê essas
duas views e só executa essa função (sem acesso às tabelas). O papel é criado **sem password**:
defina-a fora do repositório com `ALTER ROLE n8n_alertas PASSWORD '...'`.
