# ADR-0025: O SDK como fachada estável: uma API sem transporte, e o remote como único juiz de um registo

* **Estado:** Aceite
* **Data:** 2026-12-02
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Modifiability (com Availability)
* **Cenários relacionados:** MO2, AV1, AV5, IO2
* **Decisão do plano:** nenhuma (revisão do SDK durante o ADR-0024)

## Contexto
O SDK é a única forma suportada de uma aplicação falar com o Monitor. Com aplicações feitas por outras equipas
e SDKs noutras linguagens, a sua API passa a ser um contrato com quem não controlamos: mudá-la obriga todas
essas aplicações a mudar.

**A API expunha o transporte.** O `ConnectDB` devolvia o `*sql.DB` do *buffer* SQLite, e a aplicação passava-o
ao `LogError` (`monitor-go-sdk/monitor.go`, v0.2.0). O SQLite fazia, por isso, parte da API pública: mudar a
forma como o SDK chega ao remote partiria todas as aplicações. Além disso, `app` e `environment` repetiam-se em
cada chamada, sem nada que garantisse que eram os mesmos.

**A validação do SDK e a do remote divergiam.** O SDK verificava os campos obrigatórios, o nível e o JSON, mas
não os limites de tamanho (`monitor-remote/internal/validation/records.go`: 200 B para a aplicação, 100 B para
o ambiente, 16 KiB para a mensagem, 64 KiB para o *stack trace*, 32 KiB para os metadados), nem as datas no
futuro. Um registo fora destes limites era aceite pelo SDK, sem erro, e mais tarde ia para quarentena no
remote. A aplicação nunca sabia que o erro não chegou.

**Nenhum dos dois lados verificava UTF-8, e isso bloqueava a entrega toda.** Os campos `string` do protobuf
têm de ser UTF-8 válido. Um log com bytes inválidos (por exemplo, a mensagem de um *panic* com dados binários)
não pode ser serializado: o gRPC-go devolve `Internal`, que o remote trata como uma falha transitória
(`requests/failures.go`). O mesmo lote era repetido em todos os ciclos, sem fim. Medido com um teste no
`sender`: 1 log inválido e 1 válido, 3 ciclos, **0 enviados e 0 em quarentena**. O log válido nunca saía.
Viola AV1, porque nenhum log posterior chegaria ao central.

Forças em jogo: estamos na v0.x, por isso a API ainda pode mudar sem quebrar a promessa do semver; copiar as
regras do remote para cada SDK, em cada linguagem, é a conascência que se quer evitar; e a aplicação deve saber
logo, e não mais tarde, que um registo nunca vai chegar.

## Decisão
1. **A API do SDK passa a ser um cliente que não expõe o transporte:**
   * `Open(ctx, Config) (*Client, error)`. O `Config` tem `AgentSocket`, `App` e `Environment` (obrigatórios) e
     as opções (`LeasePeriod`, `QueueLimit`, `DisableCrashOutput`, `OnError`). O `Open` regista também a
     instância (ADR-0024), por isso não há forma de usar o SDK sem a deteção de falhas;
   * `(*Client).Log(ctx, level, message, details...) error`. A aplicação e o ambiente vêm do cliente. Devolve
     só um erro: o ID na origem é um detalhe do remote;
   * `(*Client).Close(ctx) error`, a saída limpa, e `(*Client).Stats()`, os registos em espera e descartados;
   * erros com nome, para a aplicação decidir o que fazer: `ErrInvalidRecord` (nunca repetir),
     `ErrInvalidConfig`, `ErrQueueFull` e `ErrClosed`;
   * o `Client` é seguro para uso concorrente, e os registos chegam pela ordem das chamadas.

   É a API que cada SDK, em qualquer linguagem, oferece (ADR-0026). O transporte e o armazenamento ficam atrás
   dela. As funções da v0.2.0 (`ConnectDB`, `LogError`) saem na v0.3.0, quando o SDK deixa de usar o SQLite
   (ADR-0026).
2. **O remote é o único juiz de um registo.** As regras (tamanhos, JSON, datas, UTF-8) existem num só sítio,
   o pacote `validation` do remote, com os limites em constantes com nome (`limits.go`). A API do agente
   aplica-as à entrada (`validation.ErrorContent`) e o *sender* à saída, e o contrato do agente (`agent.proto`)
   documenta-as. O SDK não as copia: o remote responde na hora com `INVALID_ARGUMENT` e a razão, que o SDK
   devolve envolvida em `ErrInvalidRecord`. O SDK só recusa sozinho o que o transporte não consegue levar: um
   nível desconhecido e texto que não é UTF-8.
3. **O remote passa a pôr em quarentena um registo com texto que não é UTF-8**, em vez de bloquear o lote. O
   *crash output* do ADR-0024 é convertido para UTF-8 antes de ser gravado, porque um *panic* pode conter
   quaisquer bytes.

## Fundamentação teórica
* **Modifiability → *Encapsulate* e *Use an Intermediary*:** o `Client` é uma fachada (padrão *Facade*) entre
  as aplicações e o transporte. O transporte pode mudar atrás dela sem que nenhuma aplicação mude, como o
  ADR-0026 mostrou logo a seguir.
* ***Information hiding*** (Parnas): esconde-se a decisão com mais probabilidade de mudar, que é o transporte.
* **Conascência** (slide 08): as aplicações tinham **conascência de tipo** com o SQLite (o `*sql.DB`) e repetiam
  **conascência de valor** em cada chamada (`app` e `environment`). Ambas desaparecem da API pública. A
  **conascência de algoritmo** que seria copiar a validação para cada SDK também não chega a existir: as regras
  ficam no remote.
* **Fonte única** (ADR-0015) e ***Restrict Dependencies***: uma regra muda num só sítio (MO2).
* **Availability → *Prevent Faults*:** a validação à entrada impede que um registo envenenado chegue ao
  *buffer*. No remote, a quarentena (ADR-0020) tira de serviço o registo que falha, em vez de o repetir.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Manter `ConnectDB` + `LogError` | O transporte continuaria na API: qualquer mudança futura partiria todas as aplicações |
| `Log` devolver o ID na origem | É um detalhe do armazenamento, que não faz sentido com outro transporte |
| Copiar os limites para o SDK, com um teste que os compara com os do remote | Foi a primeira versão desta decisão, enquanto o SDK escrevia no SQLite: era preciso validar antes de escrever. Com a API do agente (ADR-0026), o remote responde na hora, e a cópia seria repetida em cada linguagem |
| Não validar no SDK nem à entrada do remote, só à saída | O erro só se veria na quarentena, longe da aplicação, que nunca saberia que o registo não chegou |

## Consequências
* **Positivas:**
  * O transporte e o armazenamento deixam de estar no contrato com as aplicações.
  * Um registo que o remote aceita é sempre entregável; o que não é dá um erro imediato na aplicação, com a
    razão.
  * As regras de um registo existem num só sítio, para todas as linguagens.
  * O defeito do UTF-8 fica corrigido nos dois lados.
  * A API é pequena e igual para qualquer linguagem: `Open`, `Log`, `Close`, `Stats`.
* **Negativas / *trade-offs*:**
  * Quem usa a v0.2.0 tem de migrar. São três linhas, mostradas no README do SDK.
  * Com o remote em baixo, um registo inválido é aceite na fila e só é recusado quando o remote volta. A
    aplicação sabe-o pelo `OnError`, não pelo valor devolvido.

## Verificação
* **MO2:** os limites e as regras existem só em `monitor-remote/internal/validation`. O teste dos níveis do SDK
  compara-os com o `enum` do contrato (`TestLevelsMatchTheContract`).
* **Remote:** `TestLogRefusesWhatCouldNeverBeDelivered` (API do agente) recusa com `INVALID_ARGUMENT` cada
  registo que a quarentena apanharia, e um registo recusado não consome a sua sequência.
* **SDK:** `TestLogRefusesRecordsThatCanNeverBeDelivered` mostra que a razão do remote chega à aplicação como
  `ErrInvalidRecord`; a regra C4 da bateria de conformidade (ADR-0026) prova-o contra um remote real, com um
  registo exatamente nos limites aceite.
* **AV1:** `TestInvalidUTF8IsQuarantinedInsteadOfBlockingDelivery` (remote) põe em quarentena o registo
  inválido e envia o válido no mesmo ciclo. Antes da correção: 0 enviados.

## Histórico
* **2026-12-03 — correção: o mesmo defeito, com texto que o PostgreSQL não guarda.** A consequência "um
  registo que o remote aceita é sempre entregável" não se cumpria por inteiro. O remote aceitava texto em UTF-8
  que o PostgreSQL do central recusa: o carácter NUL (em `text`) e, nos metadados (`jsonb`), o escape
  `\u0000`, *surrogates* UTF-16 soltos e números fora do `numeric` (mais de 131.072 algarismos antes da vírgula
  ou 16.383 depois); e o central aceitava datas antes do ano 1, que o `timestamptz` recusa. O INSERT falhava e o
  central respondia `INTERNAL` ao lote inteiro, que o remote repete para sempre: um registo destes bloqueava
  todos os erros do *host*, como o UTF-8. Os limites foram confirmados num PostgreSQL 16 (valores no limite
  aceites, um acima recusado). Correção nos dois lados, com as mesmas regras: o remote recusa-os na API do
  agente (`INVALID_ARGUMENT`) e o *sender* põe em quarentena os que já estão no *buffer*
  (`TestUnstorableTextIsQuarantinedInsteadOfBlockingDelivery`); o central rejeita-os como erro de registo, que o
  remote põe em quarentena (`TestErrorsPostgreSQLCannotStoreAreRecordErrors`). O *crash output* do ADR-0024
  troca cada NUL por `?`. As regras estão no `storable.go`, igual no remote e no central exceto na linha do
  `package`; o job `regras-texto` do workflow de conformidade compara-os, para que os dois
  lados não possam divergir. O contrato (`agent.proto`) passou a enumerá-las.
