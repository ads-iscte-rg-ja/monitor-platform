# ADR-0019: Estilo arquitetural: agentes *store-and-forward* e um central monolítico em camadas, replicado sobre uma base de dados partilhada

* **Estado:** Aceite
* **Data:** 2026-11-21
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** todos (é a decisão de que os outros ADR partem)
* **Cenários relacionados:** SC1–SC5, AV1, MO1–MO3, IO1

## Contexto
Os outros ADR tratam um atributo de cada vez. Este diz **que estilo** o sistema segue e **porquê**, a primeira
decisão que o slide 08 pede: *"monolith vs distributed, where should data live, synchronous vs asynchronous
communication"*. Regista-o com os critérios de decisão do slide 08 e junta numa vista única duas grelhas do mesmo
slide que orientam o desenho: as falácias da computação distribuída e a conascência.

Os critérios de decisão do slide 08, aplicados ao Monitor:

| Critério | No Monitor |
|---|---|
| Domínio | Telemetria com picos imprevisíveis (logs), recolhida em muitos *hosts*; um *dashboard* de leitura e alertas por email |
| Características arquiteturais | Escalabilidade (1.000 *hosts*), disponibilidade (não perder nada com o central em baixo), manutenção (relatório, capítulo 3) |
| Arquitetura de dados | O registo e o recibo de deduplicação na mesma transação ACID (ADR-0018, 0020) |
| Fatores organizacionais | Prazo de entrega fixo; sem serviços geridos; operação simples (Docker Compose) |
| Processo e operação | *Deploy* em Docker Compose; sem orquestrador; CI partilhado (ADR-0002) |
| Isomorfismo domínio/arquitetura | Os *hosts* estão distribuídos por natureza; o processamento central não |

## Decisão
**O sistema é distribuído com duas unidades de *deployment*** (slide 08), e cada uma segue o estilo que lhe
serve:

1. **O agente** (`monitor-remote`, um por *host*) é um ***pipeline*** com um *pipe* persistente: a recolha, a
   API local dos SDKs (ADR-0026) e a vigilância das aplicações (ADR-0024) produzem registos, o *buffer* SQLite
   guarda-os, os *workers* de envio consomem-nos (ADR-0020). Cada *filter* faz uma coisa e não conhece os
   outros (as regras do `depguard` impedem `requests` e `repository` de se usarem um ao outro).
2. **O central** (`monitor-central`) é um **monólito em camadas** (*handlers* → *services* → *repositories*), com
   **partição técnica** e as regras de camadas verificadas pelo `depguard`. Os ***jobs* de fundo** (disponibilidade
   dos *hosts*, alertas de disponibilidade e de métricas, envio de emails, resumo diário, retenção) correm **no
   mesmo processo**.
3. **O central replica-se horizontalmente sobre uma base de dados partilhada:** N instâncias sem estado atrás
   do nginx, cada *job* numa só instância por eleição de líder (ADR-0007). O `APP_ROLE` (`all`, `web`,
   `worker`) permite separar as instâncias que servem pedidos das que correm *jobs*, sem mudar o código.
4. **Dentro do central, os alertas são um microkernel:** um núcleo genérico (o avaliador) e as métricas como
   *plug-ins*, obtidos pelo nome a partir de um **registo**, com ligação em tempo de compilação (ADR-0008). É
   o exemplo do *plug-in registry* do slide 08. O microkernel é o único estilo que pode ter partição técnica e
   por domínio ao mesmo tempo, e é isso que torna uma métrica nova uma alteração num só módulo (MO1).
5. **Comunicação:** **síncrona por pedido** entre agente e central (gRPC, ADR-0003), mas **assíncrona do ponto
   de vista da aplicação**, que só fala com o agente do seu *host* e nunca espera pela rede. Não há *broker* (E1).
6. **Interface feita no servidor:** *templates* Go (MVC no servidor), um pouco de JavaScript sem *build* (o
   *dashboard* atualiza-se a cada 15 s e pára quando o separador está escondido) e Tailwind servido localmente
   (ADR-0016). A apresentação vive em `frontend/` e nos *handlers*, nunca nos serviços nem nos repositórios
   (`depguard`), que é o que MO3 mede.
7. **Go** em todos os componentes: um binário estático por componente, concorrência nativa para os *workers* e
   as *probes*, e uma só cadeia de ferramentas para o CI e a análise estática (ADR-0002).

### As oito falácias da computação distribuída (slide 08)
Cada fronteira de rede do sistema assume estas falácias como falsas, e cada uma tem uma resposta medida ou
uma decisão registada:

| Falácia | Resposta no Monitor | ADR |
|---|---|---|
| 1. A rede é fiável | *Store-and-forward*, *retry* com *backoff* e *jitter*, recibos idempotentes; AV1: 0 perdas em 1 h | 0020, 0011 |
| 2. A latência é zero | Lotes de até 100 registos; a aplicação só espera por uma chamada local, nunca pela rede | 0005, 0026 |
| 3. A largura de banda é infinita | Lote ≤ 1 MiB; Protocol Buffers; amostragem na origem como evolução (E8) | 0003 |
| 4. A rede é segura | Chave por *host* (HMAC), TLS no *ingress*, guarda SSRF nas *probes* | 0023, 0016 |
| 5. A topologia não muda | Instâncias sem estado atrás do nginx; liderança por *job*; endereço do central validado | 0007, 0015 |
| 6. Há um só administrador | O estado do *buffer* de cada *host* chega ao central (o operador do central vê o que se passa num *host* que não administra); `/health/ready` | 0010 |
| 7. O custo de transporte é zero | Uma ligação gRPC persistente por agente (sem um *handshake* TLS por pedido); lotes em vez de um pedido por registo; Protocol Buffers em vez de JSON. **Não foi medido:** é um argumento, não uma medição | 0003, 0005 |
| 8. A rede é homogénea | Contratos `.proto` independentes da linguagem, para agentes (IO1) e SDKs (IO2) | 0003, 0026 |

Os outros desafios que o slide 08 aponta aos sistemas distribuídos:
* **Transações distribuídas: evitadas.** Remote e central têm cada um a sua transação local, e a idempotência
  do recibo fecha a lacuna entre elas (ADR-0020). O email segue o mesmo princípio com a *outbox* (ADR-0022).
  Não há 2PC nem *saga*.
* **Manutenção e versionamento de contratos:** os `.proto` vivem num repositório próprio, com *tags* semânticas
  e `buf breaking` no CI (ADR-0003, 0026); o SDK tem versões semânticas.
* **Logs distribuídos:** são estruturados e com `request_id` no central (ADR-0004), mas **não há correlação entre
  um pedido do remote e o seu tratamento no central**. É uma lacuna assumida, com o gatilho E6
  (OpenTelemetry).

### Conascência (slide 08)
A conascência mede o acoplamento pelo que tem de mudar em conjunto. As decisões de manutenção trocam formas
fortes e implícitas por formas mais fracas e verificáveis:

| Onde | Forma evitada (forte, implícita) | Forma usada (fraca, verificada) | ADR |
|---|---|---|---|
| Remote → central: porque é que um registo foi recusado | **de significado** (frases fixas nas mensagens de erro) | **de nome e de tipo** (um `enum` `RejectionReason` no `.proto`, verificado pelo compilador e pelo `buf`) | 0003 |
| Níveis de log | **de valores** (a mesma lista repetida em cada camada) | uma fonte única por repositório e testes de consistência com as cópias inevitáveis | 0015 |
| Uma métrica de alerta nova | **de algoritmo e de valores**, espalhada pelo serviço, pelo repositório e pelo formulário | concentrada num *plug-in*, com o nome como única ligação ao núcleo | 0008 |
| SDK e agente | **de nome, de tipo e de algoritmo** (cada SDK a escrever no esquema do *buffer* e a repetir as suas regras) | **de nome e de tipo** num contrato versionado (`agent.proto`); o comportamento, pela bateria de conformidade | 0026 |
| Deduplicação | **de identidade** (`host_id` + `source_id`, partilhados por remote e central) | igual: é a essência do recibo, e está no contrato | 0020 |
| Liderança dos *jobs*; `RetryInfo` | **dinâmica**, de execução e de tempo | encapsulada (eleição por *advisory lock*; o remote espera o maior entre o seu *backoff* e o pedido do central) | 0007, 0006 |

### Variabilidade (slide 07)
O Monitor não é uma linha de produtos. Usa, ainda assim, quatro dos mecanismos de variação do slide 07:
* um ***extension point***: o registo das métricas de alerta (ADR-0008);
* **parâmetros e configurador:** toda a configuração por ambiente, validada no arranque, incluindo o papel da
  instância (`APP_ROLE`);
* **substituição de componentes:** o relógio, o fuso horário e o `Dialer` das *probes* são injetados (ADR-0014,
  0016);
* um ***core asset* reutilizável:** o SDK, usado por qualquer aplicação Go (o hello-world é a primeira).

## Fundamentação teórica
* **Estilos e critérios de decisão** (slide 08): monólito em camadas, *pipeline*, microkernel; monólito vs
  distribuído, onde vivem os dados, comunicação síncrona ou assíncrona.
* **Falácias da computação distribuída e desafios dos sistemas distribuídos** (slide 08).
* **Conascência estática e dinâmica** (slide 08): *"reducing connascence will reduce the cost of change"*.
* **Variabilidade** (slide 07).
* **Padrões Layered, Client-Server, Shared-Data e MVC** (slide 04), e as táticas de cada ADR.
* **Arquitetura e implementação** (slide 07): as camadas estão no código (regras do `depguard`, comentários de
  pacote), o que é *conformance by analysis*.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| **Microserviços** (ingestão, alertas, *dashboard*, notificações, cada um com a sua base de dados) | O registo, o recibo e a avaliação de alertas partilham uma transação; o slide 08 diz que *"transaction boundaries are an indicator of service granularity"*, e separá-los exigiria uma *saga*. *"MS couldn't exist without DevOps"*: operar N serviços é um custo que nenhum cenário pede. Cada fronteira de rede nova traz as 8 falácias. Os limites a 1.000 *hosts* resolvem-se com táticas locais (ADR-0005, 0006, 0013, 0017), e o plano de evolução para lá disso (E1–E13) cresce por gatilhos sem passar por microserviços |
| ***Service-based*** já (`ingest`, `web` e `worker` em *deploys* separados, a mesma base de dados) | É o passo seguinte, e o `APP_ROLE` prepara-o. Fica como **E3**, com o gatilho "ingestão e *dashboard* a competir pelo CPU", que as medições não mostram (CPU do central ≤ 16 % em SC4) |
| ***Event-driven* com *broker*** (Kafka, NATS) entre a API e a base de dados | O *store-and-forward* com recibos já dá *at-least-once* sem duplicados; na topologia *broker*, o tratamento de erros é difícil e não há recuperação da transação (slide 08). Fica como **E1**, com gatilho |
| **SOA orquestrada** | O slide 08 apresenta-a como o exemplo dos limites da partição técnica levada ao extremo |
| ***Space-based*** (dados em memória replicados) | Pensado para elasticidade com picos de utilizadores; aqui o estado tem de ser durável e transacional |
| ***Jobs* num processo separado** desde o início | Mais uma unidade de *deployment* sem um ASR que a pague; o `APP_ROLE=worker` dá essa separação quando for preciso |
| **SPA** (React, Vue) no lugar dos *templates* | Um passo de *build* e uma API JSON completa a manter, para páginas que são sobretudo leitura. MO3 cumpre-se com os *templates* |
| Outra linguagem (Java, Python, Node) | Go dá binários estáticos sem *runtime* no *host* monitorizado e concorrência barata para os *workers*. Os contratos `.proto` permitem agentes e SDKs noutras linguagens (IO1, IO2) |

## Consequências
* **Positivas:**
  * Uma só base de dados e transações locais: as garantias de integridade não dependem de coordenação.
  * A partição técnica do central é simples e conhecida. As regras de camadas são verificadas em cada PR, e o
    microkernel dos alertas dá partição por domínio onde ela mais importa (MO1).
  * Os caminhos de evolução estão identificados, com gatilhos (E1, E3, E9), sem reescrita.
* **Negativas / *trade-offs*:**
  * A **partição técnica** espalha cada funcionalidade pelas três camadas. Para os alertas, o microkernel
    resolve-o (MO1); para o resto, é o custo aceite do estilo em camadas (slide 08: *"maintainability,
    testability, deployability adversely affected when apps grow"*).
  * A base de dados partilhada é o estrangulamento das escritas e um ponto único de falha (ADR-0018, SC3).

## Verificação
* As regras de camadas (`depguard`) passam em cada PR: é a conformidade do estilo, verificada por análise.
* O que a análise estática não vê, porque é estrutura de execução, verifica-se em execução: cada *job* numa só
  instância (SC3), o caminho SDK → central sem perdas (AV1, E2E), o comportamento que o contrato do agente exige
  de um SDK (IO2, bateria de conformidade).
* **MO3** (uma alteração de apresentação não toca em `services` nem `repositories`) e **IO1** (um agente feito
  só a partir do `.proto`) são as medidas diretas de dois pontos deste ADR; os resultados estão no relatório
  (capítulo 6).
