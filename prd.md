# PRD — Bússola Pública: Pipeline de Inteligência Legislativa

| Campo | Valor |
|---|---|
| Versão | 1.0 |
| Estado | Rascunho |
| Autora | Filomena Baptista |
| Contexto | Projeto Integrador — Pós-graduação em Engenharia de Dados e IA |

## 1. Resumo

Pipeline automatizado que ingere dados públicos da Câmara dos Deputados, armazena-os num PostgreSQL com modelo dimensional, **classifica cada proposição por tema com embeddings** e entrega sinais acionáveis (alertas e relatório semanal) via n8n.

## 2. Problema

Dois analistas leem o site da Câmara manualmente para montar um relatório semanal vendido a R$ 15 mil/mês por cliente. O processo **não escala**, não tem histórico, a classificação é inconsistente, os alertas dependem de memória humana e não há indicadores.

## 3. Objetivos

| # | Objetivo | Métrica de sucesso |
|---|---|---|
| O1 | Centralizar dados legislativos numa base única | ≥ 30 dias de proposições e votações em Postgres na nuvem (despesas: 1–2 meses) |
| O2 | Classificar proposições substantivas (PL, PLP, PEC, PDL, MPV) com taxonomia única | 100% das proposições substantivas do período com `tema` e `similaridade` |
| O3 | Eliminar dependência da memória do analista | Workflow n8n a correr diariamente sem intervenção |
| O4 | Medir indicadores de atividade legislativa | Queries/views prontas: proposições por tema/semana, partido, deputado |
| O5 | Entregar valor demonstrável | Alerta Telegram e/ou email semanal já com o tema incluído |

### Não-objetivos (v1)

- Histórico completo de anos anteriores (começar com 7 → 30 dias)
- Proposições procedimentais (RPD, PRL, PAR, DOC, SBT, requerimentos, emendas…): ~90% do volume da API, não são extraídas nem classificadas
- Votos nominais individuais (`/votacoes/{id}/votos`)
- Despesas além de 1–2 meses de referência
- Dashboard web completo (opcional/bónus)
- Análise de texto integral das proposições (v1 usa a ementa)
- Previsão de aprovação de projetos
- Multi-tenant / autenticação de clientes

## 4. Personas

| Persona | Necessidade | Como o produto ajuda |
|---|---|---|
| **CEO da Bússola** | Escalar o produto sem contratar mais analistas | Pipeline automatizado e relatório pronto |
| **Analista legislativo** | Parar de ler o site o dia todo | Base consultável por SQL, já classificada |
| **Cliente (RG / advocacia)** | Não ser surpreendido por projetos relevantes | Alertas por tema crítico + digest semanal |

## 5. Histórias de utilizador

1. Como **analista**, quero consultar proposições por tema e período em SQL para montar relatórios sem abrir o site.
2. Como **CEO**, quero saber quantas proposições entram por tema por semana para dimensionar o produto.
3. Como **cliente**, quero receber um alerta no Telegram quando uma proposição de tema crítico (ex.: Tecnologia) for apresentada.
4. Como **cliente**, quero um email semanal com as 5 proposições mais relevantes.
5. Como **engenheira**, quero que a ingestão seja idempotente e incremental para poder re-executar sem duplicar dados.
6. Como **recrutador**, quero um README claro com diagrama, prints e instruções para entender o projeto em 2 minutos.

## 6. Requisitos funcionais

### Extração
- **RF01** Consumir `/deputados`, `/partidos`, `/proposicoes` (só `siglaTipo` ∈ PL, PLP, PEC, PDL, MPV, filtrado no servidor), `/votacoes` (+ `/votacoes/{id}` para a relação com proposições) e `/deputados/{id}/despesas` (1–2 meses).
- **RF02** Tratar paginação até esgotar os resultados.
- **RF03** Tratar timeout/erros HTTP com `try/except` e *retry*.
- **RF04** Guardar o JSON bruto em disco (`data/raw/`) antes de qualquer transformação.
- **RF05** Suportar janela de datas configurável (7 → 30 dias) e modo incremental. Datas da API sem fuso são tratadas como `America/Sao_Paulo`.

### Transformação e carga
- **RF06** Normalizar JSON em DataFrames (`json_normalize`).
- **RF07** Validar: campos obrigatórios não nulos (ementa vazia conta como nula), datas num intervalo válido, `despesas.valor_documento > 0`, deduplicação por `id`. `valorLiquido` negativo é anomalia conhecida da API e não é validado (spec §17).
- **RF08** Registos inválidos vão para quarentena/relatório de qualidade (não são descartados em silêncio).
- **RF09** Carregar no PostgreSQL com *upsert* (idempotente).
- **RF10** Modelo: fatos `proposicoes`, `votacoes`, `despesas` (+ `votacoes_proposicoes`, N:N); dimensões `deputados`, `partidos`, `temas`.

### IA
- **RF11** Gerar embedding da ementa de cada proposição (`text-embedding-3-small`).
- **RF12** Gerar embeddings dos 17 temas (ver §8), descritos de forma rica; só se recalculam se a descrição mudar.
- **RF13** Classificar por similaridade de cosseno; gravar `tema_id`, `tema_score` na tabela `proposicoes`.
- **RF13a** Gravar `tema_margem` (score do 1.º tema menos o do 2.º) e `tema_confianca`: **alta** se margem ≥ 0,05, **media** se 0,02 ≤ margem < 0,05, **baixa** se margem < 0,02 (limiares configuráveis em `CONFIANCA_ALTA_MARGEM` e `CONFIANCA_MEDIA_MARGEM`). Alertas e relatórios devem mostrar o nível, e a revisão humana prioriza a confiança baixa.
- **RF14** Processar apenas proposições ainda não classificadas (custo controlado).
- **RF15** Registar tokens/custo estimado por execução.

### Automação e entrega
- **RF16** Workflow n8n diário às 06h (Brasília) que dispara a ingestão incremental.
- **RF17** Workflow de alerta (Telegram) para temas críticos e/ou email semanal com top 5.
- **RF18** O tema deve aparecer na saída do alerta/email (IA com efeito real).

## 7. Requisitos não-funcionais

| Área | Requisito |
|---|---|
| Fiabilidade | Pipeline re-executável sem duplicar dados; falha numa etapa não perde o raw |
| Custo | Teste em 10 itens antes de escalar; custo total de IA documentado |
| Segurança | Segredos em `.env`; `.gitignore` correto; chave nunca no repositório |
| Observabilidade | Logs por etapa; tabela `ingestao_log` com contagens e estado |
| Reprodutibilidade | `requirements.txt`, instruções de execução no README |
| Manutenibilidade | Código modular, commits pequenos e descritivos |

## 8. Taxonomia de temas (v1)

Saúde · Tributário · Trabalho e Previdência · Tecnologia e IA · Meio Ambiente · Educação · Segurança Pública · Economia e Finanças · Infraestrutura e Saneamento · Agronegócio · Direitos e Cidadania · **Comunicações e Radiodifusão** · **Relações Internacionais e Tratados** · **Cultura, Turismo e Homenagens** · **Política, Eleições e Transparência** · **Administração Pública** · Outros

**17 temas** (12 iniciais + 5 novos, a negrito). Os PDL ficam no escopo da v1.

> **Achado (backfill de 04/11 a 03/12/2026, 683 proposições):** 299 PDL "Aprova o ato que…" são atos de radiodifusão (outorga, renovação, autorização), ou seja **44% do corpus** e 93% dos PDL; 208 deram entrada no mesmo dia (12/11, PDL n.º 1036–1243). Sem um tema próprio iriam para "Outros" ou, pior, para "Tecnologia e IA" (as ementas dizem "em tecnologia digital"). Daí "Comunicações e Radiodifusão". Os outros quatro temas novos cobrem lacunas vistas nas ementas sem tema: tratados internacionais (PDL "Aprova o texto do Acordo…"), homenagens e datas comemorativas, regras eleitorais e transparência, e organização do serviço público. Detalhe e números no `spec.md` §17.

> Cada tema recebe uma descrição para gerar um embedding mais discriminativo. **Na v1 não se aplica limiar de similaridade**: o score absoluto separa mal acertos e erros, por isso grava-se sempre o tema de maior score com um nível de confiança baseado na margem (RF13a). Avaliação manual (v1 → v2, 80 proposições rotuladas) em `docs/avaliacao.md`.

## 9. Indicadores (KPIs analíticos)

- Proposições por tema por semana
- Proposições por tipo (PL, PEC, MPV, PLP, ...)
- Partidos com mais votações/participação
- Deputados mais ativos (autoria de proposições)
- Top despesas da cota parlamentar por categoria/deputado (sobre `valor_documento`)
- Cobertura da classificação (% classificadas), distribuição por nível de confiança e custo médio por proposição

## 10. Plano por fases

| Fase | Entrega | Foco |
|---|---|---|
| 0 | Exploração da API | Notebook de exploração, decisão de campos |
| 1 | Extração (7 dias) | Script com paginação, retry e raw JSON |
| 2 | Transformação + Postgres | Validações, modelo, upserts |
| 3 | Camada de IA | Embeddings, classificação, medição de custo |
| 4 | n8n | Workflow diário + alerta/email (começar cedo!) |
| 5 | Escala para 30 dias | Backfill controlado, verificação de qualidade |
| 6 | Documentação e pitch | README, diagrama, prints, 6 slides |

## 11. Riscos e mitigação

| Risco | Prob. | Impacto | Mitigação |
|---|---|---|---|
| API lenta/instável | Média | Médio | Retry com backoff, raw em disco, janelas pequenas |
| Estrutura do JSON difere do esperado | Média | Médio | Etapa de exploração; validação de schema |
| Custo de IA acima do previsto | Baixa | Baixo | Amostra de 10, classificar só novos |
| Classificação fraca em ementas ambíguas | Média | Médio | Descrições ricas dos temas, limiar e categoria "Outros", revisão manual de amostra |
| n8n deixado para o fim | Alta | Alto | Montar workflow logo após a primeira extração |
| Fuga de API key | Baixa | Alto | `.env`, `.gitignore`, revisão antes de cada push |
| Limites do plano gratuito do Supabase | Baixa | Médio | Armazenar só campos necessários |

## 12. Critérios de aceitação (Definition of Done)

- [ ] Pipeline corre do início ao fim com um único comando
- [ ] ≥ 30 dias de proposições e votações no Postgres na nuvem (despesas: 1–2 meses), link de leitura no README
- [ ] 100% das proposições **substantivas** (PL, PLP, PEC, PDL, MPV) do período com tema atribuído
- [ ] Workflow n8n exportado e com print de execução bem-sucedida
- [ ] Alerta/email mostra o tema da proposição
- [ ] README com problema, diagrama, modelo de dados, decisões, prompts e prints
- [ ] Histórico Git com commits frequentes; sem segredos
- [ ] Apresentação de 6 slides pronta

## 13. Estrutura da apresentação (6 slides)

1. O problema da Bússola Pública
2. A solução: visão geral do pipeline
3. Arquitetura e modelo de dados
4. A camada de IA e o seu impacto
5. Demo (prints do banco, n8n, alerta/email)
6. Próximos passos

## 14. Próximos passos (pós-v1)

Resumo executivo com LLM (Caminho B) · texto integral das proposições · dashboard (Metabase/Streamlit) · alertas por cliente/tema · acompanhamento de tramitação · busca semântica com pgvector
