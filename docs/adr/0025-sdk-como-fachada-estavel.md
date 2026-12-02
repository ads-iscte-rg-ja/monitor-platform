# ADR-0025: O SDK como fachada estável: uma API sem transporte e a mesma validação do remote

* **Estado:** Proposto
* **Data:** 2026-12-02
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Modifiability (com Availability)
* **Cenários relacionados:** MO2, AV1, AV5
* **Decisão do plano:** nenhuma (revisão do SDK durante o ADR-0024)

## Contexto
O SDK é a única forma suportada de uma aplicação falar com o Monitor. Com aplicações feitas por outras equipas
e, no futuro, SDKs noutras linguagens, a sua API passa a ser um contrato com quem não controlamos: mudá-la
obriga todas essas aplicações a mudar.

**A API expunha o transporte.** O `ConnectDB` devolvia o `*sql.DB` do *buffer* SQLite, e a aplicação passava-o
ao `LogError` (`monitor-go-sdk/monitor.go`, v0.2.0). O SQLite fazia, por isso, parte da API pública. Mudar a
forma como o SDK chega ao remote (por exemplo, para um gRPC local) partiria todas as aplicações. Além disso,
`app` e `environment` repetiam-se em cada chamada, sem nada que garantisse que eram os mesmos.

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

Forças em jogo: estamos na v0.x, por isso a API ainda pode mudar sem quebrar a promessa do semver; o SDK v0.2.0
já está publicado e é usado pelo hello-world; o transporte por SQLite continua a ser a melhor opção hoje
(ADR-0021), e o que se quer é poder mudá-lo mais tarde, não mudá-lo já.

## Decisão
1. **A API do SDK passa a ser um cliente que não expõe o transporte:**
   * `Open(ctx, Config) (*Client, error)`. O `Config` tem `BufferPath`, `App` e `Environment` (obrigatórios) e
     as opções de deteção de falhas (`LeasePeriod`, `DisableCrashOutput`, `OnError`, ADR-0024). O `Open`
     regista também a instância, por isso não há forma de usar o SDK sem a deteção de falhas;
   * `(*Client).Log(ctx, level, message, details...) error`. A aplicação e o ambiente vêm do cliente. Devolve
     só um erro: o ID na origem é um detalhe do transporte;
   * `(*Client).Close(ctx) error`, a saída limpa. Depois dela, `Log` devolve `ErrClosed`;
   * o `Client` é seguro para uso concorrente.

   Os detalhes de implementação deixam de ser públicos: o caminho do ficheiro de crash e o registo da
   instância passam a ser internos. As funções da v0.2.0 (`ConnectDB`, `LogError`) ficam marcadas como
   `Deprecated` na v0.3.0, aplicam a nova validação e são removidas na v0.4.0.
2. **O SDK recusa o que o remote poria em quarentena.** O SDK aplica os mesmos limites de tamanho, as mesmas
   datas e a mesma regra de UTF-8 do remote. Um erro causado pelo próprio registo envolve `ErrInvalidRecord`,
   para a aplicação o distinguir de uma falha do *buffer*.
3. **Os limites têm uma fonte única no remote** (ADR-0015): `internal/validation/limits.go`, com constantes com
   nome. O teste `TestLimitsMatchTheRemote` do SDK lê esse ficheiro do repositório irmão, como o
   `TestLevelsMatchTheBufferSchema` já lê o `schema.sql`, e falha se os dois divergirem.
4. **O remote passa a pôr em quarentena um registo com texto que não é UTF-8**, em vez de bloquear o lote. O
   *crash output* do ADR-0024 é convertido para UTF-8 antes de ser gravado, porque um *panic* pode conter
   quaisquer bytes.

## Fundamentação teórica
* **Modifiability → *Encapsulate* e *Use an Intermediary*:** o `Client` é uma fachada (padrão *Facade*) entre
  as aplicações e o transporte. O transporte pode mudar atrás dela sem que nenhuma aplicação mude.
* ***Information hiding*** (Parnas): esconde-se a decisão com mais probabilidade de mudar, que é o transporte.
* **Conascência** (slide 08): as aplicações tinham **conascência de tipo** com o SQLite (o `*sql.DB`) e repetiam
  **conascência de valor** em cada chamada (`app` e `environment`). Ambas desaparecem da API pública e ficam
  dentro do SDK, onde só nós as mantemos.
* ***Restrict Dependencies*** e fonte única (ADR-0015): os limites existem num só sítio, e um teste de contrato
  deteta a divergência (MO2).
* **Availability → *Prevent Faults*:** a validação à entrada impede que um registo envenenado chegue ao
  *buffer*. No remote, a quarentena (ADR-0020) tira de serviço o registo que falha, em vez de o repetir.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Manter `ConnectDB` + `LogError` | O transporte continuaria na API: qualquer mudança futura partiria todas as aplicações |
| Remover já as funções da v0.2.0 | A v0.x permite-o, mas o hello-world e qualquer aplicação existente partiriam sem aviso. Uma versão de transição custa pouco |
| `Log` devolver o ID na origem | É um detalhe do SQLite, que deixaria de fazer sentido com outro transporte |
| O SDK importar os limites do módulo do remote | O SDK passaria a depender do agente, e os pacotes `internal` não podem ser importados. O teste que lê o ficheiro dá a mesma garantia sem essa dependência |
| Não validar no SDK e deixar tudo para o remote | O erro só se veria na quarentena, longe da aplicação, que nunca saberia que o registo não chegou |
| Mudar já para gRPC entre o SDK e o remote | Com o remote em baixo, os logs perdiam-se, ou cada SDK precisaria de um *buffer* próprio (ADR-0021). A fachada é o que torna essa mudança possível mais tarde. Gatilho: SDKs em várias linguagens, ou esquemas que não consigam evoluir de forma aditiva |

## Consequências
* **Positivas:**
  * O transporte deixa de estar no contrato com as aplicações e pode mudar numa versão do SDK.
  * Um registo que o SDK aceita é sempre entregável. O que não é recebe um erro imediato, na aplicação.
  * O defeito do UTF-8 fica corrigido nos dois lados, por isso um registo com texto inválido já não bloqueia a
    entrega dos outros.
  * A API é mais pequena e igual para qualquer linguagem: `Open`, `Log`, `Close`.
* **Negativas / *trade-offs*:**
  * Quem usa a v0.2.0 tem de migrar até à v0.4.0. São três linhas, mostradas no README do SDK.
  * Os limites são um contrato entre repositórios. Uma mudança no remote obriga a libertar o SDK, mas o teste
    deteta-o no CI do SDK.
  * O teste de limites lê código Go do remote com uma expressão regular. Se o ficheiro mudar de forma, o teste
    falha, o que é desejável, mas tem de ser corrigido à mão.

## Verificação
* **MO2:** `TestLimitsMatchTheRemote` e `TestLevelsMatchTheBufferSchema` (SDK) falham se o remote mudar um
  limite ou um nível sem o SDK.
* **SDK:** `TestLogRefusesWhatRemoteWouldQuarantine` recusa cada registo que o remote poria em quarentena,
  sempre com `ErrInvalidRecord`, e aceita um registo exatamente nos limites. `TestLogAndCloseAreSafeTogether`
  corre com `-race`.
* **AV1:** `TestInvalidUTF8IsQuarantinedInsteadOfBlockingDelivery` (remote) põe em quarentena o registo
  inválido e envia o válido no mesmo ciclo. Antes da correção: 0 enviados.
* **E2E (ADR-0012):** o hello-world usa só a API nova e todos os cenários continuam a passar.

## Histórico
