# AGENTES.md — Instruções para agentes de IA

> Este ficheiro orienta agentes de código (Claude Code, Cursor, Copilot, etc.) a trabalhar neste repositório.
> Ao colocar no repositório, pode ser copiado/renomeado para `AGENTS.md` (convenção) ou `CLAUDE.md`.
> Leia primeiro: `contexto.md` → `prd.md` → `spec.md`.

## 1. O projeto em uma frase

Pipeline ETL com IA que ingere dados abertos da Câmara dos Deputados, guarda-os em PostgreSQL (Supabase), classifica proposições por tema com embeddings e dispara alertas/relatórios via n8n.

## 2. Regras inegociáveis

1. **Nunca** escrever, mostrar ou fazer commit de segredos (API keys, connection strings, tokens). Usar `.env` e `python-dotenv`. Manter `.env.example` sem valores reais.
2. **Nunca** apagar ou alterar ficheiros em `data/raw/`. O raw é a fonte para re-transformar.
   - **Única exceção:** `python -m src.pipeline extract --force`, que volta a pedir à API e substitui (escrita atómica) apenas as páginas do recurso/janela pedidos. Só com o flag explícito; nunca apagar, e nunca usar sem a utilizadora saber que o raw dessa janela será reescrito.
3. **Idempotência**: toda carga usa upsert. Re-executar não pode duplicar dados.
4. **Custo de IA**: nunca correr embeddings/LLM em massa sem antes testar com `--limite 10` e reportar tokens e custo estimado. Nunca recalcular embeddings já gravados.
5. **Sem alterações destrutivas no banco** (`DROP`, `TRUNCATE`, `DELETE` sem `WHERE`) sem confirmação explícita da utilizadora.
6. **Escopo gradual**: janelas de 7 dias → 30 dias. Nunca tentar baixar anos de histórico.
7. **Não inventar campos da API.** Confirmar no Swagger ou numa chamada real antes de usar um campo.
8. **Registos inválidos vão para quarentena**, não são descartados em silêncio.

## 3. Comandos

```bash
# Ambiente
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # preencher valores reais

# Pipeline
python -m src.pipeline extract   --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline transform --inicio AAAA-MM-DD --fim AAAA-MM-DD
python -m src.pipeline load
python -m src.pipeline classify  --limite 10
python -m src.pipeline run --incremental

# Qualidade
python -m pytest -q
python -m ruff check .
python -m ruff format src tests notebooks
```

## 4. Estrutura e responsabilidades

| Caminho | Responsabilidade |
|---|---|
| `src/extract/` | Chamadas HTTP, paginação, retry, gravação do raw. **Não transforma dados.** |
| `src/transform/` | Normalização e validação. **Lê só do raw, nunca da API.** |
| `src/load/` | Conexão ao Postgres e upserts. |
| `src/ai/` | Embeddings, similaridade, classificação, registo de custo. |
| `src/pipeline.py` | CLI e orquestração. Sem lógica de negócio. |
| `sql/` | Schema, índices, views. Fonte de verdade do modelo. |
| `config/temas.yaml` | Taxonomia de temas e descrições. |
| `n8n/` | Workflows exportados (sem credenciais). |
| `docs/` | Diagrama, modelo de dados, prompts, prints. |

## 5. Convenções de código

- Python 3.11+, tipagem nas assinaturas públicas, funções pequenas e puras sempre que possível
- Nomes de tabelas, colunas e variáveis em **português, `snake_case`** (alinhado ao modelo)
- Docstrings e comentários em português, curtos e úteis
- Logging com `logging` (nunca `print` em código de `src/`)
- Tratar erros de rede com `try/except` específicos (`requests.Timeout`, `requests.HTTPError`) — não `except Exception` solto
- Configuração via variáveis de ambiente; sem valores *hardcoded*
- Consultas SQL parametrizadas (nunca concatenar strings com input)

## 6. Convenções de Git

- Commits pequenos e descritivos, no formato `tipo: descrição` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`)
  - Exemplo: `feat: adiciona paginação ao cliente da API`
- Um commit por mudança lógica; nunca um único commit "projeto final"
- Antes de cada commit: confirmar que `.env`, `data/` e credenciais do n8n não estão no *staging*
- Não fazer `push --force` nem reescrever histórico sem pedido explícito

## 7. Papéis de agente (para fluxos multi-agente)

Quando houver vários agentes ou sessões, dividir assim:

| Agente | Missão | Entrada | Saída | Limites |
|---|---|---|---|---|
| **Explorador** | Mapear a API e propor campos a usar | Swagger, chamadas de teste | Notebook + lista de campos | Não escreve no banco |
| **Extrator** | Implementar cliente, paginação, retry, raw | Especificação da API | `src/extract/` + testes | Não transforma |
| **Transformador** | Normalizar e validar | Raw JSON | `src/transform/` + quarentena + testes | Não chama a API |
| **Modelador/Loader** | Schema SQL e upserts | DataFrames validados | `sql/` + `src/load/` | Sem ações destrutivas |
| **Classificador (IA)** | Embeddings, cosseno, avaliação | Ementas + temas | `src/ai/` + métricas de qualidade e custo | Teste com 10 antes de escalar |
| **Automatizador** | Workflows n8n | Banco populado | `n8n/*.json` + prints | Sem credenciais no JSON |
| **Documentador** | README, diagrama, prompts, slides | Todo o repositório | `README.md`, `docs/` | Não inventar resultados; usar números reais |
| **Revisor** | Rever PRs/commits e segurança | Diff | Comentários e checklist | Bloqueia segredos e mudanças destrutivas |

## 8. Fluxo de trabalho esperado

1. Ler `contexto.md`, `prd.md` e `spec.md`; confirmar o requisito atendido pela tarefa
2. Propor o plano em poucos passos antes de implementar mudanças grandes
3. Implementar de forma incremental, com testes onde houver regra de negócio
4. Executar `python -m pytest` e `python -m ruff` antes de dar a tarefa como concluída
5. Resumir: o que mudou, como foi testado, o que falta e riscos
6. Se algo for ambíguo (campo da API, regra de negócio, tema), **perguntar** em vez de assumir

## 9. Definition of Done por tarefa

- [ ] Funciona com o comando documentado
- [ ] Idempotente (segunda execução não altera nada)
- [ ] Testes passam e cobrem as regras novas
- [ ] Logs úteis e `ingestao_log` atualizado (quando aplicável)
- [ ] Sem segredos no diff
- [ ] Documentação atualizada (README/`docs/`) se o comportamento mudou

## 10. Armadilhas conhecidas

- A API devolve dados paginados: não assumir que a primeira página é tudo
- Campos podem vir nulos ou com formatos de data diferentes entre endpoints
- `despesas.valorLiquido` vem **negativo** na maioria das linhas (anomalia conhecida, `spec.md` §17): guardar como vem, sem `CHECK`; a validação é `valor_documento > 0`
- Ementas curtas ou genéricas dão classificações fracas → usar limiar e tema "Outros"
- O cron "06h" é hora de Brasília (`America/Sao_Paulo`); configurar timezone no n8n
- Exportação do n8n pode conter IDs de credenciais: rever antes de commit

## 11. O que NÃO fazer

- Não adicionar dependências pesadas sem necessidade (manter `requirements.txt` enxuto)
- Não refatorar fora do escopo da tarefa
- Não criar dashboards, autenticação ou multi-tenant na v1 (fora do escopo)
- Não afirmar que algo funciona sem ter executado
- Não usar IA como decoração: o tema classificado deve aparecer na saída (alerta, email, relatório)
