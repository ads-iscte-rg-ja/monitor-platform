# ADR-0017: Com 30 dias de dados, consultas do *dashboard* com custo limitado e um *bulkhead* no *pool*; particionar só se a retenção o exigir

* **Estado:** Aceite
* **Data:** 2026-11-21
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Scalability, Performance
* **Cenários relacionados:** SC4; SC1 (a ingestão não pode degradar)

## Contexto
SC4: com **30 dias de dados de 1.000 *hosts*** e a retenção ativa, o *dashboard* responde com **p95 < 1 s** e a
retenção **não degrada a ingestão**. A resposta habitual para tabelas de telemetria é particionar
`machine_stats` e `error_logs` por dia e fazer a retenção com `DROP PARTITION`. A regra de trabalho da equipa é
medir primeiro e só então decidir.

**Medição** (`docs/metrics/iter-6/sc4-antes/`; `loadtest/correr.sh iter-6/sc4-antes dashboard-30d`).
`loadtest/historico.py` gera 31 dias ao ritmo e com o perfil de logs do k6: **89,3 M estatísticas, 238,8 M
erros e 328,1 M recibos, 143 GB**. Por cima disso corre a carga nominal (SC1) durante 10 min, com uma consulta
do *dashboard* por segundo, à vez por 7 páginas e APIs. Há duas fases sobre os mesmos dados: sem retenção, e
com a retenção a 30 dias a cada minuto, com o maior lote permitido (10.000). O central e o PostgreSQL têm
2 vCPU / 4 GB cada. Com as consultas da primeira versão do *dashboard*:

| Medida | Sem retenção | Com retenção | Alvo |
|---|---|---|---|
| p95 das 7 consultas do *dashboard* | **29–74 s** | **33–74 s** | < 1 s |
| p95 da ingestão (agente) | 1.594 ms | 2.182 ms | < 300 ms (SC1) |
| Pedidos de ingestão rejeitados por sobrecarga | 58 % | 61 % | — |
| Esperas por uma ligação do *pool* (25/25 em uso) | 9.057 | 9.874 | — |
| Execuções da retenção: duração média / p95 | — | 7,4 s / 27 s | — |

**SC4 falhava nas duas partes, e a ingestão falhava logo na fase sem retenção.** Não se perdeu nenhum registo:
o que não entrou ficou nos agentes. Cada consulta foi medida **isolada**, com `EXPLAIN (ANALYZE, BUFFERS)`:

| Consulta (página) | Tempo | Porquê |
|---|---|---|
| CPU médio do último registo de cada *host* (`/summary`, `/dashboard`) | **55,0 s** | `DISTINCT ON (host_id)` percorre os 89 M de estatísticas |
| Nomes de aplicação distintos (`/errors`) | **17,1 s** | `SELECT DISTINCT` percorre os 239 M de erros |
| Total de erros, sem filtro (`/errors`) | **13,3 s** | `COUNT(*)` da tabela inteira |
| Métricas de 1 mês de um *host* (`/metrics?range=1m`) | **5,3 s** | 86 mil linhas espalhadas pelo disco: uma leitura aleatória do *heap* por linha |
| Erros de hoje (`/summary`) | 0,97 s, e a crescer ao longo do dia | `COUNT(*)` de ~5 M linhas |
| Último registo de cada *host* (`/hosts`), métricas de 24 h, lista de erros | 0,6–88 ms | índice |

**O mecanismo:** quatro consultas tinham um custo proporcional ao volume total, não ao que mostram, e nenhuma
tinha um limite temporal que um particionamento pudesse usar. Cada uma prendia uma ligação durante dezenas de
segundos e, com uma consulta por segundo, ocupavam as 25 ligações. A partir daí tudo esperava: as consultas
rápidas, a ingestão e o `/health/ready`. O ADR-0006 limita a ingestão a 60 % do *pool*, mas nada limitava o
*dashboard*. A retenção, por seu lado, acompanhava o débito (remove 2,6 vezes o que entra); a sua duração vinha
da espera por ligações.

## Decisão
A decisão tem duas partes. A segunda depende de uma medição cujo critério fica fixado aqui, antes de se ver o
resultado.

**Parte 1: cada consulta do *dashboard* com custo limitado, e um *bulkhead* no *pool*.**
1. **Último registo de cada *host* por *lateral***: para cada *host*, o registo mais recente pelo índice, em vez
   de ordenar a tabela toda; custa uma pesquisa no índice por *host*.
2. **Nomes de aplicação por *loose index scan*** (CTE recursiva sobre `idx_error_logs_app_name`): uma pesquisa no
   índice por nome distinto, em vez de ler todas as linhas.
3. **Contagem de erros com teto** (`/errors`): conta-se no máximo até 10.001. Acima de 10.000, a página mostra
   "10000+" e pagina até à página 500.
4. **Contadores de erros por hora** (`error_counts_hourly`: hora em UTC, *host*, nível, contagem), mantidos por
   *triggers* de instrução no `error_logs` (inserção, atualização e remoção, com tabelas de transição), na mesma
   transação que a escrita. Os erros de hoje são a soma de, no máximo, 24 × *hosts* × níveis linhas. A retenção
   limpa as horas expiradas.
5. **Índice de cobertura** para as métricas: `idx_machine_stats_host_collected` inclui (`INCLUDE`) as cinco
   colunas que o *dashboard* agrega; as métricas de um *host* leem só o índice, sem uma leitura aleatória por
   linha. É o índice da chave `(host_id, collected_at)`, por isso não acrescenta um índice à escrita.
6. ***Bulkhead* do *dashboard*:** as rotas autenticadas do *browser* têm um número máximo de pedidos em curso
   (`DASHBOARD_MAX_INFLIGHT`, por omissão 20 % do *pool*) e um prazo por pedido para o trabalho na base de dados
   (`DASHBOARD_QUERY_TIMEOUT`, por omissão 10 s, abaixo do `WriteTimeout` de 30 s). Um pedido que não consiga
   vaga em 2 s recebe 503 com `Retry-After`. Com o prazo, o PostgreSQL cancela a consulta (o `lib/pq` envia o
   cancelamento quando o contexto expira). Somados, ingestão (60 %) e *dashboard* (20 %) deixam 20 % do *pool*
   para os *jobs* e as sessões.

**Parte 2: a retenção.** Com a Parte 1 feita, repete-se a mesma medição, sobre o mesmo volume. **Critério,
fixado antes da medição:** particionar por dia com `DROP PARTITION` se, na fase com retenção, se verificar
qualquer uma das três condições:
* o p95 da ingestão sobe mais de 20 % face à fase sem retenção;
* uma execução da retenção passa de 15 s (metade do *timeout*);
* os registos expirados continuam a crescer.

Se nenhuma se verificar, fica a retenção por `DELETE` em lotes, com a medição e um gatilho. Em qualquer dos
casos, a retenção está ativa por omissão, com um intervalo e um lote que acompanhem 1.000 *hosts*.

## Fundamentação teórica
* **Performance → *Increase Resource Efficiency*** (melhorar o algoritmo da consulta): *lateral* e *loose index
  scan* passam o custo de "proporcional à tabela" a "proporcional ao que se mostra".
* **Performance → *Bound Execution Times*:** a contagem com teto e o prazo por pedido limitam o pior caso de
  cada consulta, incluindo as que não se conseguem tornar rápidas (pesquisa por texto).
* **Performance → *Maintain Multiple Copies of Computations*:** os contadores por hora são uma cópia agregada
  de `error_logs`, mantida na mesma transação, por isso nunca divergem.
* **Performance → *Reduce Overhead*:** o índice de cobertura elimina uma leitura do *heap* por linha.
* **Performance → *Limit/Schedule Resources* e Availability → *bulkhead*:** o *pool* tem três compartimentos
  (ingestão, *dashboard*, resto). Uma consulta lenta não pode parar a ingestão nem os *jobs*, como o ADR-0006
  garante no sentido inverso.
* **Modifiability → *Encapsulate*:** os contadores e o índice vivem atrás do repositório; nenhum *handler* nem
  serviço sabe que existem.
* **Análise por medição** (slide 04): a intuição apontava para o volume e para a retenção; a medição mostrou que
  o estrangulamento era a forma das consultas.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Particionar já | Nenhuma das quatro consultas lentas tem um filtro temporal: o planeador leria todas as partições. O particionamento resolve a retenção, não estas consultas. Fica para a Parte 2, se a medição o pedir |
| TimescaleDB (*hypertables* e *continuous aggregates*) | Resolveria os agregados, mas troca a imagem `postgres:16` por uma extensão e muda a operação, para um problema que se resolve com SQL e um índice. Fica em E2, com o gatilho |
| *Cache* em memória do resumo no central | Com N instâncias (ADR-0007), cada uma teria a sua cópia e o primeiro pedido depois de expirar continuaria a custar dezenas de segundos. Os contadores dão o valor exato com custo constante |
| Contadores mantidos no código da ingestão, em vez de *triggers* | O `seed-demo`, os testes e qualquer escrita futura teriam de se lembrar de os atualizar; um *trigger* vale para todas as escritas |
| Contagem exata no `/errors`, com estimativa do planeador (`reltuples`) | Rápido, mas falso com filtros, que é o caso comum. O teto é exato até 10.000, que é o que um operador lê |
| Baixar o `statement_timeout` de 30 s que o central põe em todas as ligações | Uma consulta lenta prende a ligação até ao limite; baixá-lo o suficiente para proteger o *pool* cortaria também a retenção e as escritas em lote. O prazo do *bulkhead* aplica-se só às rotas do *browser* |
| Mais ligações no *pool* | O PostgreSQL é o estrangulamento (ADR-0018, SC3). Mais ligações dariam mais consultas lentas em paralelo no mesmo CPU |

## Consequências
* **Positivas:**
  * O custo das consultas do *dashboard* não cresce com os dias guardados: depende do número de *hosts*, de nomes
    de aplicação e do teto da contagem.
  * Uma consulta lenta não consegue parar a ingestão nem os *jobs*.
  * A Parte 2 decide o particionamento com um número, não por antecipação.
* **Negativas / *trade-offs*:**
  * **Escrita mais cara:** cada lote de erros faz também um *upsert* nos contadores, e o índice das estatísticas
    é maior (as cinco colunas). Medido na Parte 2, contra SC1.
  * **Migração lenta numa base grande:** criar o índice e preencher os contadores lê as tabelas inteiras: **4 min
    12 s** sobre os 143 GB, com o central parado (o serviço `migrate` corre antes do arranque). A migração corre
    com `SET LOCAL statement_timeout = 0`, limitada pelo prazo configurável do `cmd/migrate`
    (`MIGRATE_TIMEOUT`, por omissão 30 min), numa só transação.
  * **Contagem com teto:** acima de 10.000 erros, a página não diz o total exato.
  * **Pesquisa por texto** (`ILIKE`, sem índice) **é lenta** quando o texto é raro. Fica limitada pelo prazo do
    *bulkhead*: falha ao fim de 10 s, sem afetar mais nada. **Gatilho (E12):** se a pesquisa for usada a sério,
    um índice `pg_trgm` ou uma janela temporal por omissão.
  * **Fora deste ADR:** `telemetry_receipts` (40 GB em 30 dias) nunca é limpa (ADR-0020: os recibos sobrevivem
    aos dados para que um reenvio tardio não crie um duplicado). **Gatilho (E11):** quando o seu tamanho passar o
    das tabelas de dados, limitar os recibos à idade máxima de um registo no *buffer* do remote.

## Verificação
* **SC4:** a mesma medição (`loadtest/correr.sh <iter> dashboard-30d`), sobre o mesmo volume de dados. Passa se o
  p95 de **cada** uma das 7 consultas for < 1 s nas duas fases e se a ingestão cumprir SC1 (p95 < 300 ms, nenhum
  lote perdido). A fase com retenção decide a Parte 2 pelo critério acima.
* As mesmas consultas, isoladas, com `EXPLAIN (ANALYZE, BUFFERS)`.
* **Testes de integração:** os contadores coincidem com `COUNT(*)` depois de inserir, deduplicar, atualizar e
  apagar erros; os nomes de aplicação são os distintos; a contagem pára no teto; a retenção limpa as horas
  expiradas; a migração preenche os contadores.
* **Testes unitários:** o *bulkhead* limita os pedidos em curso, responde 503 sem vaga e aplica o prazo; a
  configuração fora dos limites é recusada; a página mostra "10000+" acima do teto.

**Resultado (21/11):** SC4 cumpre-se (`docs/metrics/iter-6/sc4-depois/`), sobre um histórico gerado de novo com o
mesmo volume (89,3 M estatísticas, 238,8 M erros, 143 GB).

| Medida | Primeira versão, com ret. | Com esta decisão, sem ret. | Com esta decisão, com ret. | Alvo |
|---|---|---|---|---|
| p95 da consulta mais lenta do *dashboard* | 73,6 s | **287 ms** (métricas de 1 mês) | **103 ms** (resumo) | < 1 s |
| p95 da ingestão (agente) | 2.182 ms | **7,4 ms** | **4,9 ms** | < 300 ms |
| Pedidos rejeitados por sobrecarga | 59 % | 0 | 0 | — |
| Registos confirmados em 10 min | 10.489 | 73.229 | 73.226 | todos (≈ 73.000) |
| Esperas por uma ligação do *pool* | 9.874 | 0 | 0 | — |
| Retenção: duração média / p95 | 7,4 s / 27 s | — | **0,33 s / 0,48 s** | — |
| Registos expirados por hora | −722 mil | +437 mil | −734 mil | ≤ 0 |
| Lotes perdidos / duplicados | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |

Consultas isoladas (`iter-6/sc4-depois/explain-consultas.sql`): 19 ms, 0,6 ms, 2 ms, 265 ms e 121 ms (as duas
últimas a frio). A ingestão sobre 30 dias de dados fica ao nível da medição com a base vazia (SC1).

**Parte 2, decidida pelo critério fixado acima: não se particiona.** Nenhuma das três condições se verifica:
* o p95 da ingestão não sobe (7,4 → 4,9 ms, ruído de *cache*);
* a execução mais longa da retenção fica em 0,48 s, contra um limite de 15 s;
* os expirados descem 734 mil por hora.

A retenção por `DELETE` em lotes fica, **ativa por omissão**: estatísticas e logs 30 dias, incidentes
resolvidos 180, emails enviados 30, auditoria 365; a cada **1 min**, até **10.000** linhas por categoria. Com
1.000 *hosts* isto remove 2,6 vezes o que entra.

**Gatilho para particionar (E10)**, com as métricas do ADR-0004:
* `monitor_job_duration_seconds{job="retention"}` com p95 acima de 15 s;
* ou o p95 da ingestão a subir mais de 20 % nos minutos em que a retenção corre;
* ou os registos com mais de 30 dias a crescer de um dia para o outro.

## Histórico
* 2026-11-21: secção Resultado e decisão da Parte 2 (não particionar; retenção ativa por omissão), depois da
  medição `iter-6/sc4-depois`. Corrigida a alternativa do `statement_timeout`: o central já tinha um global de
  30 s, e o que se rejeita é baixá-lo.
