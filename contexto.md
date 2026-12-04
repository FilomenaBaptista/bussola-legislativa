# Contexto — Bússola Pública

> Pipeline de ETL com IA sobre dados abertos da Câmara dos Deputados.
> Projeto Integrador — Fase 1 (Python, Pandas, SQL, Git, n8n, IA Generativa).

## 1. Cenário

**Bússola Pública** é uma consultoria fictícia que vende inteligência legislativa a clientes corporativos (escritórios de advocacia, áreas de Relações Governamentais, associações setoriais). O relatório semanal é vendido a **R$ 15 mil/mês por cliente** e é produzido manualmente por dois analistas que leem o site da Câmara o dia todo.

O CEO pediu: *um pipeline automatizado que capture o que importa, classifique por tema com IA e entregue tudo pronto para virar produto.*

## 2. Problema

| Gargalo | Consequência |
|---|---|
| Não existe base de dados (planilhas pessoais) | Sem fonte única de verdade |
| Sem histórico organizado | Tudo o que foi consultado se perde |
| Classificação por tema inconsistente | Cada analista usa a sua taxonomia |
| Alertas dependem da memória do analista | Cliente pode ser apanhado de surpresa |
| Nenhum indicador medido | Ninguém sabe volume por tema, partido mais ativo, etc. |

> O problema não é falta de dado. É falta de **engenharia de dados**.

## 3. Fonte de dados

- **API Dados Abertos da Câmara dos Deputados** (gratuita, sem autenticação, atualizada diariamente)
- Base: `https://dadosabertos.camara.leg.br/api/v2`
- Documentação: https://dadosabertos.camara.leg.br/swagger/api.html
- Endpoints de interesse: `/deputados`, `/partidos`, `/proposicoes`, `/votacoes`, `/deputados/{id}/despesas`
- Resposta paginada (parâmetros `pagina` e `itens`; links `next`/`last` no corpo)

## 4. Objetivo do projeto

Construir um pipeline completo, de ponta a ponta, em **5 etapas**:

1. Exploração da API
2. Extração com Python (`requests`, paginação, `try/except`, JSON bruto guardado)
3. Transformação com Pandas e carga em PostgreSQL (modelo fato/dimensão)
4. Camada de IA (embeddings **ou** resumo executivo com LLM)
5. Automação com n8n e versionamento no GitHub

## 5. Entregáveis

- [ ] Repositório GitHub com pipeline, README, `requirements.txt`, `.gitignore`, commits frequentes
- [ ] PostgreSQL na nuvem (Supabase/Neon/Railway) com **≥ 30 dias de dados**, link de leitura no README
- [ ] Workflow n8n exportado (`.json`) + print de execução bem-sucedida
- [ ] Documentação técnica: diagrama, modelo de tabelas, decisões e porquês, prompts de IA
- [ ] Apresentação executiva (até 6 slides): problema → solução → demo → próximos passos

## 6. Critérios de avaliação

| Dimensão | Pergunta-chave |
|---|---|
| Funcionamento | O pipeline corre do início ao fim sem quebrar? |
| Modelagem | As tabelas estão organizadas de forma coerente? |
| IA aplicada | A IA agrega valor real ou é decoração? |
| Automação | O n8n está configurado e a funcionar? |
| Comunicação | O README é claro? A apresentação convence? |

## 7. Erros comuns a evitar

- Querer baixar a API inteira de uma vez → **começar com 7 dias, depois 30**
- Usar IA como decoração → o tema tem de aparecer no relatório/alerta/email
- Deixar o n8n para a última semana
- README ralo (sem prints, sem explicação do problema)
- Subir API key para o GitHub → `.env` + `.gitignore` sempre
- Não medir custo de IA → testar com 10, calcular, depois escalar

## 8. Glossário

| Termo | Significado |
|---|---|
| Proposição | Projeto de lei, PEC, MPV, requerimento, etc. |
| Ementa | Resumo oficial do conteúdo da proposição |
| Votação | Evento de votação em plenário ou comissão |
| Cota parlamentar (CEAP) | Verba de despesas do deputado, declarada e pública |
| Embedding | Vetor numérico que representa o significado de um texto |
| Similaridade de cosseno | Medida de proximidade entre dois vetores |
| ETL | Extract, Transform, Load |
| Ingestão incremental | Carregar apenas dados novos desde a última execução |

## 9. Restrições e premissas

- Custo de IA mínimo (embeddings `text-embedding-3-small` custam centavos); testar sempre com amostra de 10 antes de escalar
- Janela inicial de dados: 7 dias → 30 dias (mínimo exigido)
- Fuso horário: o workflow "06h" refere-se à hora de Brasília (UTC-3); em Luanda (UTC+1) corresponde às 10h
- Segredos apenas em `.env` (nunca versionado)
- Dados 100% públicos; sem dados pessoais sensíveis além dos já divulgados pela Câmara

## 10. Links de apoio

- Datacast: https://drive.google.com/file/d/1c6gNQcKOMbVnh9kLzjkHwT6OPKIVMgey/view?usp=sharing
- Swagger interativo: https://dadosabertos.camara.leg.br/api/v2
- Supabase: https://supabase.com · Neon: https://neon.tech · Railway: https://railway.app
- OpenAI API: https://platform.openai.com
