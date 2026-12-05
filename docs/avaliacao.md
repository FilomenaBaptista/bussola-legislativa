# Avaliação da classificação por tema

Como medimos se a classificação por embeddings acerta, o que mudou da v1 para a v2 e o que ainda falha.
Números calculados por `python -m src.pipeline avaliar --rotulada docs/avaliacao/amostra_v2_rotulada.csv docs/avaliacao/amostra_v1_rotulada.csv`.

## 1. Metodologia

- **Método avaliado:** embedding da ementa (`text-embedding-3-small`) vs. embedding de "nome: descrição" de cada um dos 17 temas; cosseno; grava-se sempre o tema de maior score (sem limiar). Margem = score do 1.º tema − score do 2.º.
- **Amostra 1 (50):** estratificada, 40 não-PDL + 10 PDL, `seed=42`, extraída das 683 proposições (04/11 a 03/12/2026). Os PDL são 47% do corpus, quase todos radiodifusão, e dominariam uma amostra simples; por isso o estrato separado.
- **Amostra 2 (30):** só não-PDL, `seed=7`, **sem repetir nenhum id da amostra 1**. É independente: as descrições da v2 foram ajustadas olhando para os erros da amostra 1, por isso a v2 medida nessa amostra é otimista. A amostra 2 é o teste honesto.
- **Rotulagem às cegas:** o CSV traz o tema previsto, mas a rotulagem de `tema_correto` foi feita sem consultar a v1 nem a v2 como referência, a partir da ementa. Os rótulos e as notas da rotuladora estão versionados em `docs/avaliacao/amostra_v1_rotulada.csv` e `amostra_v2_rotulada.csv`.
- **v1:** previsões guardadas em `data/avaliacao/v1_previsoes.csv` (local, não versionado). **v2:** descrições finais de `config/temas.yaml`; as previsões vêm da base, recalculadas com `reclassify` a partir dos embeddings gravados (sem API).
- **Decisão:** a v2 é a versão final; não se alteram descrições nem temas depois de ver a amostra 2 (ajustar de novo contaminaria o teste).

## 2. Resultados: v1 vs v2

| Amostra | n | v1 | v2 |
|---|---|---|---|
| 1 global | 50 | 36 (72,0%) | 41 (82,0%) *otimista, ajustada nesta amostra* |
| 1 PDL | 10 | 10 (100%) | 10 (100%) |
| 1 não-PDL | 40 | 26 (65,0%) | 31 (77,5%) *otimista* |
| **2 não-PDL (independente)** | 30 | 22 (73,3%) | **21 (70,0%)** |
| **Combinado não-PDL** | 70 | 48 (68,6%) | **52 (74,3%)** |

Mudanças de tema v1 → v2 no combinado: 11 itens; 7 errado→certo, 3 certo→errado, 1 errado→outro errado; **saldo +4**.
Na amostra independente o saldo foi **−1** (1 errado→certo, 2 certo→errado: dois PL de Código de Trânsito passaram de Segurança Pública para Infraestrutura).

Intervalos de confiança de 95% (Wilson): combinado v2 63–83%; combinado v1 57–78%. **A melhora de 68,6% para 74,3% está dentro do ruído**, e na amostra independente a v2 não melhorou. O que se pode afirmar é que a v2 não é pior no total e que corrigiu erros de tratados, radiodifusão e administração pública.

## 3. Acurácia por faixa de margem (não-PDL, v2)

| Margem | Amostra 1 | Amostra 2 | Combinado | IC 95% (comb.) |
|---|---|---|---|---|
| < 0,02 | 6/12 | 2/8 | **8/20 = 40%** | 22–61% |
| 0,02 a 0,05 | 8/11 | 6/7 | **14/18 = 78%** | 55–91% |
| ≥ 0,05 | 17/17 | 13/15 | **30/32 = 94%** | 80–98% |

A margem separa acertos de erros muito melhor do que o score. Daí a regra de confiança (spec §8.1): **alta** se margem ≥ 0,05, **media** se 0,02 ≤ margem < 0,05, **baixa** se margem < 0,02 (configurável em `CONFIANCA_ALTA_MARGEM` / `CONFIANCA_MEDIA_MARGEM`). Os limiares foram escolhidos olhando para estas mesmas amostras, portanto também são otimistas; confirmar com nova amostra se forem usados para decisões automáticas.

Distribuição nas 683 proposições:

| Confiança | PDL | não-PDL | total |
|---|---|---|---|
| alta | 309 | 166 | 475 (69,5%) |
| media | 3 | 92 | 95 (13,9%) |
| baixa | 9 | 104 | 113 (16,5%) |
| total | 321 | 362 | 683 |

Só 46% dos não-PDL (166/362) têm confiança alta; os PDL (radiodifusão e tratados) são quase todos de confiança alta. Em alertas e relatórios, mostrar o nível, e revisar primeiro os de confiança baixa.

## 4. Erros da v2 na amostra independente (9 de 30)

Os erros concentram-se em ementas sem tema próprio ou genuinamente transversais. Resumo (notas completas no CSV):

| Proposição | Previsto | Correto | Margem | Causa (nota da rotuladora) |
|---|---|---|---|---|
| PL 2661632 (passagens aéreas, preços algorítmicos) | Política, Eleições e Transparência | Direitos e Cidadania | 0,019 | consumo digital: sem categoria própria |
| PL 2661158 (CTB, prova fotográfica de infrações) | Infraestrutura e Saneamento | Segurança Pública | 0,025 | trânsito: sem categoria própria |
| PL 2660730 (CTB, saída segura e alcoolemia) | Infraestrutura e Saneamento | Segurança Pública | 0,058 | trânsito: sem categoria própria |
| PL 2660958 (audiodescrição em redes sociais) | Comunicações e Radiodifusão | Direitos e Cidadania | 0,009 | acessibilidade vs. plataformas |
| PL 2660028 (violência contra a mulher no ensino) | Segurança Pública | Educação | 0,003 | tema transversal |
| PL 2660934 (burca, extremismo) | Segurança Pública | Direitos e Cidadania | 0,008 | caso genuinamente controverso |
| MPV 2651386 (Auxílio Gás do Povo) | Administração Pública | Direitos e Cidadania | 0,053 | assistência social: sem categoria própria |
| PL 2655021 (cigarros eletrónicos) | Direitos e Cidadania | Saúde | 0,016 | saúde pública vs. proteção de menores |
| PL 2659110 (Bolsa-Atleta, Amazônia Legal) | Meio Ambiente | Outros | 0,018 | desporto: sem categoria própria |

Dos 9 erros, 6 têm margem < 0,02 (confiança baixa) e 1 tem margem 0,025 (média). Os dois de confiança alta (PL 2660730 e MPV 2651386) são lacunas da taxonomia (trânsito, assistência social), não falhas do embedding.

## 5. Limitações

- **n pequeno:** 70 não-PDL rotulados; os intervalos de confiança são largos (±10 pontos no total, ±15 a ±20 nas faixas). Diferenças de poucos pontos não são significativas.
- **Um só rotulador:** sem concordância entre avaliadores; vários casos são discutíveis (as próprias notas dizem "transversal" ou "potencialmente controverso"). O teto real de acurácia com um único tema por proposição é inferior a 100%.
- **Temas multi-label:** uma ementa pode pertencer a vários temas (consumo + tecnologia; bullying = educação + segurança). A avaliação com um único tema correto penaliza respostas defensáveis.
- **Otimismo da amostra 1 e dos limiares:** descrições e limiares de confiança foram escolhidos com base em amostras já vistas.
- **Corpus de uma janela de 30 dias:** viés de composição (208 PDL entraram num só dia).
- Ementas com `?` literal vindo da API (2 em 683) não são tratadas.

## 6. Melhorias futuras

1. Novos temas, ou subtemas, para as lacunas vistas nos erros: **Trânsito**, **Consumo e Direitos Digitais**, **Assistência Social**, **Desporto**.
2. **Segundo tema por proposição** (top-2 com score) para tratar temas multi-label.
3. Mais amostras e um segundo rotulador, para medir concordância e estreitar os intervalos; recalibrar os limiares de confiança com amostra nova.
4. Alertas só automáticos para confiança alta; fila de revisão para confiança baixa.
