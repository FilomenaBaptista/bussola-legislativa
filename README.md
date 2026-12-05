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

## Alertas diários (n8n)

O workflow `n8n/workflow_diario.json` corre todos os dias às **07h de `America/Sao_Paulo`** (11h em
Luanda), uma hora depois da rotina do GitHub Actions (09:00 UTC = 06h de Brasília), e tem dois ramos:

- **Saúde da ingestão:** lê `vw_ingestao_ultima` e envia um aviso no Telegram se alguma etapa
  (extract, transform, load, classify) estiver com estado diferente de `ok` ou se a última execução
  tiver mais de **26 h**. Se estiver tudo bem, não envia nada.
- **Alertas:** lê `vw_alertas_pendentes` (proposições de tema crítico, confiança alta, últimos 14 dias,
  ainda sem alerta), envia **no máximo 10 por mensagem**, agrupadas por tema, com tipo, número/ano,
  ementa e link para a Câmara. Só depois de o Telegram aceitar a mensagem chama
  `marcar_alertadas(ids)` com os ids enviados, para não os repetir. O que passar de 10 segue no
  envio do dia seguinte.

O n8n liga-se pelo papel **`n8n_alertas`** (`sql/10_papel_n8n.sql`), que só tem `SELECT` em
`vw_alertas_pendentes` e `vw_ingestao_ultima` e `EXECUTE` em `marcar_alertadas(integer[])`, sem acesso
às tabelas. `sql/09_alertas.sql` cria as views e a função. O papel é criado **sem password**: defina-a
fora do repositório com `ALTER ROLE n8n_alertas PASSWORD '...'`.

**Importar o workflow**

1. No n8n: *Workflows → Import from file* e escolha `n8n/workflow_diario.json`.
2. Crie as duas credenciais e associe-as aos nós: **Postgres** (Session pooler do Supabase, utilizador
   `n8n_alertas.<ref-do-projeto>`, SSL em *Require*; ver "Segurança e decisões") e **Telegram** (token do
   seu bot, criado no @BotFather).
3. Nos nós **Aviso de falha** e **Enviar alertas**, troque `COLOCA_AQUI_O_TEU_CHAT_ID` pelo seu
   `chat_id` (não o versione).
4. Em *Settings* do workflow, confirme o fuso `America/Sao_Paulo`: o nó só define "às 7h", e o
   fuso vem do workflow ou da instância.
5. Execute-o uma vez à mão e depois ative-o.

## Segurança e decisões

### Ligação do n8n ao Supabase

- O n8n cloud liga-se ao Supabase pelo Session pooler com o papel n8n_alertas
  e a validação do certificado SSL está desligada ("Ignore SSL Issues") na
  credencial do n8n. A ligação continua cifrada (SSL em modo Require), mas o
  n8n não verifica a identidade do servidor.
- Motivo: o n8n cloud não confia na cadeia de certificados do pooler do Supabase
  (erro "The SSL certificate is not trusted"). Optou-se por desligar a
  validação em vez de gerir o certificado CA durante o projeto.
- Risco mitigado: o papel n8n_alertas não acede às tabelas. Só tem SELECT em
  vw_alertas_pendentes e vw_ingestao_ultima e EXECUTE em marcar_alertadas; as
  tabelas têm RLS ativo sem policies; os dados são públicos (API da Câmara).
- Melhoria futura: descarregar o certificado CA do Supabase (Project Settings →
  Database → SSL Configuration) e colá-lo no campo "CA Certificate" da
  credencial, voltando a ativar a validação. Outra alternativa é usar n8n self-hosted
  (por exemplo, na mesma rede da base), onde a cadeia de certificados é configurável.
- A password do papel e os tokens (Telegram, OpenAI) não estão no repositório:
  ficam nas credenciais do n8n e nos secrets do GitHub.

## Limitações

- O **trial do n8n cloud é limitado no tempo**: sem plano pago (ou n8n self-hosted) os alertas
  param, e com eles o aviso de falha da ingestão. A rotina do GitHub Actions continua a carregar
  dados.
- O GitHub **desativa os workflows agendados** de repositórios públicos após 60 dias sem atividade
  no repositório; é preciso reativá-los em *Actions* (ou fazer um commit).
- A classificação tem acurácia de cerca de 74% nas proposições não-PDL avaliadas (n=70); os
  alertas só usam confiança alta, mas podem ter erros (ver `docs/avaliacao.md`).
