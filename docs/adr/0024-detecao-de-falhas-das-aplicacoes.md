# ADR-0024: Deteção de falhas das aplicações no remote: *crash output* do runtime e *lease* por instância

* **Estado:** Aceite
* **Data:** 2026-12-02
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Availability (com Monitorability)
* **Cenários relacionados:** AV5 (ver Verificação); AV1, AV2, AV4

## Contexto
**Sem esta decisão, uma aplicação só é vista a falhar se ela própria o disser.** O único caminho de um erro até ao central
é a aplicação chamar `LogError` (`monitor-go-sdk/monitor.go:89`), que escreve no *buffer* do remote (ADR-0021).
Para um *panic*, isso exige que a aplicação o apanhe com `recover()` e o registe, como faz o hello-world
(`monitor-hello-world/main.go:73`, `capturePanic`). O remote não sabe que aplicações existem nem se estão vivas:
só lê o que encontra no *buffer*.

Ficam invisíveis as mortes em que a aplicação não chega a chamar o SDK:

| Causa | `recover()` apanha? | O central sabe, sem esta decisão? |
|---|---|---|
| *panic* numa *goroutine* sem `recover` | não | não |
| `fatal error` do runtime (escrita concorrente num *map*, *stack overflow*, `all goroutines are asleep`) | não, por desenho do Go | não |
| `os.Exit`, `log.Fatal` | não | não |
| `SIGKILL`, OOM *killer*, *segfault* em código C (cgo) | não | não |

O `host_offline` (AV2) não cobre estes casos: deteta o silêncio do **remote**, não o de uma aplicação. Com o
remote vivo e a enviar estatísticas, uma aplicação morta passa despercebida. Os dados de erro do central ficam
incompletos sem ninguém saber, que é a falha que este sistema existe para evitar.

Forças em jogo:
* **quem decide se a aplicação morreu tem de estar no mesmo *host*.** Com *store-and-forward* (ADR-0020), o
  central não distingue uma aplicação morta de uma rede em baixo, porque nos dois casos não recebe nada;
* a aplicação **não pode ficar mais lenta nem passar a falhar** por causa do Monitor (ADR-0021);
* a deteção tem de funcionar **com o remote parado** (a morte é detetada quando ele volta) e **com o central em
  baixo** (o evento espera no *buffer*, AV1);
* o contrato só aceita mudanças aditivas (ADR-0003), e o central já sabe alertar sobre logs: um evento que chegue
  como log normal não obriga a mexer nele;
* o Go 1.23+ tem `runtime/debug.SetCrashOutput`, que manda o *output* de um crash fatal (*panic* não recuperado e
  `fatal error`) também para um ficheiro escolhido pelo processo. Os repositórios usam Go 1.25.

## Decisão
1. **O SDK regista a instância (`Open`/`Close`).** O `monitorsdk.Open`, a entrada do SDK (ADR-0025), regista
   a instância ao abrir o cliente, através da API do agente (`Register`, ADR-0026):
   * envia a aplicação, o ambiente, o PID, o *start time* do processo (lido de `/proc/self/stat` no Linux), o
     *namespace* de PIDs, o período do *lease*, o nome e a versão do SDK. O remote guarda a instância numa
     tabela nova, `app_instances`, com `state = 'running'`;
   * renova o *lease* (`Renew`) a cada **10 s** por omissão, em segundo plano. Falhar a renovação nunca faz a
     aplicação falhar: o erro vai para o `OnError`. Com o remote em baixo, o SDK tenta de novo com um intervalo
     que nunca passa de metade do *lease*, para renovar logo que ele volte;
   * escreve o *crash output* do runtime (`debug.SetCrashOutput`) no ficheiro que o `Register` devolve:
     `<caminho do buffer>.crash/<instance_id>.log`, escolhido pelo remote. O runtime só tem um *crash output* por
     processo, por isso só um `Client` de cada vez pode ser dono dele.

   `(*Client).Close(ctx)` para a renovação, termina a instância (`Close`: `state = 'stopped'`, saída limpa) e
   desliga o *crash output*. As opções (`LeasePeriod`, `DisableCrashOutput`, `OnError`) vão no `Config` do
   `Open`.
2. **O remote vigia as instâncias.** Uma tarefa nova, `appwatch`, faz parte do *pipeline* como produtora
   (ADR-0019) e corre a cada **5 s** e no arranque. Para cada instância `running`:
   1. **o ficheiro de crash tem conteúdo** → `state = 'crashed'`. Gera um log **PANIC** com o ficheiro como
      `stack_trace` (truncado aos 64 KiB da validação) e
      `metadata = {"kind":"app_crash","instance_id":…,"pid":…,"started_at":…,"last_beat_at":…}`. A mensagem é
      `application crashed: ` seguida da linha `panic: …`. Num `fatal error`, o runtime só escreve a linha
      `fatal error: …` no `stderr`, e o ficheiro fica apenas com o *stack trace*. Nesse caso, a mensagem diz que
      foi um erro fatal do runtime e remete para o *stack trace*;
   2. **o processo já não existe** (`kill(pid, 0)` devolve `ESRCH`, ou o *start time* em `/proc/<pid>/stat` não
      coincide, o que significa que o PID foi reutilizado) **ou o *lease* expirou**
      (`agora − max(last_beat_at, arranque do remote) > 3 × período`) → `state = 'lost'`. O arranque do remote
      conta porque, enquanto ele esteve parado, ninguém podia renovar: sem isto, um remote parado mais de
      3 *leases* reportaria como perdidas todas as aplicações vivas do *host* ao voltar. Gera um log **CRITICAL**,
      `metadata = {"kind":"app_lost","reason":"process_gone"|"lease_expired",…,"last_beat_at":…}`.

   A verificação do ficheiro vem primeiro: o runtime escreve o *crash output* antes de o processo terminar, por
   isso uma morte com causa conhecida nunca é reportada só como `app_lost`. Só se considera o ficheiro completo
   quando o processo já desapareceu, quando o *lease* expirou ou, se o PID não for visível, quando o ficheiro não
   muda há 1 s. A mudança de estado, o log e a sua
   entrada em `delivery_status` gravam-se **numa transação**, e o ficheiro de crash só é apagado depois do
   *commit*. Assim, uma queda do remote a meio não perde o evento nem o duplica. Onde o PID não é visível
   (contentores com outro *namespace* de PIDs, ou fora do Linux), vale apenas o *lease*. O SDK guarda o
   *namespace* de PIDs da aplicação (`/proc/self/ns/pid`), e o remote só verifica o PID se o *namespace* for
   igual ao seu. Sem isto, o PID de um contentor seria procurado nos processos de outro.

   A mudança de estado só se aplica se a instância ainda estiver `running` com o mesmo `last_beat_at` que foi
   lido. Assim, um `Close` ou uma renovação que aconteçam entre a leitura e a escrita prevalecem.

   Uma renovação (ou um registo) de uma instância já declarada `lost` volta a pô-la `running`: o processo esteve
   suspenso, não morreu. A tarefa corre a cada `APP_WATCH_INTERVAL` (5 s por omissão, entre 1 s e 1 min).
3. **Transporte sem mudar o contrato nem o central.** Os eventos são logs normais: seguem pelo `IngestErrors`
   (ADR-0003, ADR-0020) e as regras `error_level` existentes geram o alerta (≥ 4 para `app_lost`, 5 para
   `app_crash`). O `kind` em `metadata` permite filtrá-los no *dashboard*.
4. **Esquema.** A tabela `app_instances` entra no `schema.sql` do remote como `CREATE TABLE IF NOT EXISTS`. É
   aditiva: um *buffer* existente ganha-a no próximo arranque do remote, sem migração. Guarda também o nome e a
   versão do SDK de cada instância, para o operador saber que aplicações têm de atualizar. É interna ao remote:
   o SDK só conhece a API do agente (ADR-0026). A pasta do *crash output* é criada pelo remote com `setgid` e
   permissões 0770, e o SDK cria o seu ficheiro com 0640, para que uma aplicação no grupo do remote, mesmo com
   outro utilizador, deixe um ficheiro que o remote consegue ler e apagar. A limpeza do remote apaga as
   instâncias `stopped`, `crashed` e `lost` com a mesma retenção dos registos entregues.

## Fundamentação teórica
* **Availability → Detect Faults: *Heartbeat*** (a renovação do *lease* é o batimento, e a sua falta é a falha)
  e ***Monitor*** (o `appwatch` é um componente separado que vigia as aplicações, como o registo de
  *heartbeats* vigia os *jobs* no ADR-0010).
* ***Exception Detection***: o *crash output* do runtime transforma uma exceção que o programa não consegue
  tratar num registo com a causa e o *stack trace*.
* ***Timeout*** com margem (3 períodos): uma renovação atrasada por uma pausa do GC ou por um disco lento não é
  uma morte.
* **O estado fica persistido no remote:** a instância e o seu *lease* estão no *buffer*, por isso a deteção
  funciona mesmo que a aplicação morra com o remote parado. O remote vê o processo desaparecido, ou o *lease*
  expirado, quando volta.
* ***Lease***: a instância só é considerada viva enquanto renova. Ao contrário de um registo de "estou vivo"
  sem prazo, um *lease* expira sozinho quando quem o detém desaparece, sem precisar de cooperação.
* **Availability → *Transactions*:** o estado, o log e a entrada na fila mudam juntos.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Continuar só com `recover()` + `LogError` | Não cobre `fatal error`, `os.Exit`, `SIGKILL` nem OOM (tabela do Contexto): o central tem lacunas que ninguém vê |
| O remote como supervisor (lança a aplicação, lê o código de saída e o `stderr`) | Dava o código de saída e o `stderr` completo, mas o remote passava a substituir o systemd ou o Docker na gestão do processo. Uma falha do remote afetaria as aplicações |
| Ler os eventos do systemd/journald ou do Docker | Depende da plataforma (há uma integração por gestor de processos) e não funciona com aplicações lançadas à mão. Fica como evolução possível, sem substituir o *lease* |
| *Heartbeat* direto da aplicação para o central | Com a rede ou o central em baixo, o central marcaria como mortas aplicações vivas: não distingue morte de partição. O SDK passaria a precisar do endereço e da chave do central (rejeitado no ADR-0021) |
| Só verificar o PID, sem *lease* | Não funciona quando o remote não vê o PID (contentores). O *lease* funciona sempre, e o PID só acelera a deteção quando está visível |
| RPC nova e estado por aplicação no central (alerta `app_offline`) | Mudaria o contrato de ingestão e o central sem um cenário que o peça: os eventos chegam para os alertas. Gatilho: precisarmos de ver no *dashboard* o estado por aplicação (*online*/*stopped*/*lost*), e não só os eventos |

## Consequências
* **Positivas:**
  * Para as aplicações que usam o SDK, nenhuma morte fica invisível. Ou chega ao central um `app_crash` com
    a causa e o *stack trace*, ou chega um `app_lost` com a hora do último sinal de vida.
  * Funciona com o central em baixo (o evento espera no *buffer*, AV1) e com o remote parado (é detetado no
    arranque).
  * Sem alterações ao contrato nem ao central: os alertas existentes já reagem aos novos eventos.
* **Negativas / *trade-offs*:**
  * **A aplicação tem de chamar `Close` numa saída limpa**, incluindo ao receber `SIGTERM`. Mitigação: o
    `Open` regista sempre a instância (não há forma de o esquecer), e o README do SDK mostra o `Close` com o
    tratamento de `SIGTERM`.
  * **Uma saída sem `Close` conta como `app_lost`**, mesmo que tenha sido intencional (um `os.Exit(0)`). É
    intencional: o Monitor não consegue distinguir isso de uma morte, e um falso alarme vê-se melhor do que
    uma falha silenciosa.
  * **O *lease* deteta a morte do processo, não uma aplicação pendurada.** A *goroutine* do *lease* continua a
    renovar mesmo que a lógica principal esteja bloqueada. Gatilho para evoluir: uma aplicação pendurada em
    produção que o Monitor não viu. A resposta seria um modo manual (`Client.Beat()` chamado pelo ciclo
    principal da aplicação).
  * **O *crash output* é global ao processo.** Se a aplicação já usar `SetCrashOutput`, o `Open` sobrepõe-se.
    Mitigação: uma opção para não o ativar (fica só o *lease*).
  * **O contrato do agente cresce** (`Register`, `Renew`, `Close`, ADR-0026). Cada SDK noutra linguagem tem de
    implementar o *lease* e o *crash output*. Mitigação: as regras estão no `agent.proto`, e a bateria de
    conformidade prova-as contra um remote real.
  * **Mais escritas no SQLite:** uma renovação a cada 10 s por instância. É desprezável face às escritas de
    estatísticas e de logs, e é feita em modo WAL.
  * **Tempo de deteção:** com a configuração por omissão, um crash com PID visível chega ao central em ≤ 15 s
    (5 s de verificação + 10 s do `ERROR_POST_INTERVAL`). Uma instância sem PID visível chega em ≤ 45 s
    (30 s de *lease* + 5 s + 10 s).

## Verificação
**Cenário AV5 (H,M) da *utility tree* (relatório, capítulo 3):** uma aplicação morre sem reportar
(*panic* não recuperado, `fatal error` ou `SIGKILL`). Resultado esperado: chega ao central um evento `app_crash`
(com *stack trace*, quando houver) ou `app_lost` em **≤ 60 s**. Uma saída com `Close` não gera nenhum evento.

* **SDK:** um teste lança um subprocesso que chama `Open` e entra em *panic* sem `recover`. O ficheiro de crash
  tem de ficar com o *stack trace*, e a instância com `state = 'running'` e o *lease* renovado. Outro teste
  verifica que `Close` marca `stopped`.
* **Remote (relógio injetado, sem `sleep`):**
  * ficheiro de crash com conteúdo → exatamente 1 log PANIC `app_crash` e o ficheiro apagado;
  * PID morto sem ficheiro → 1 CRITICAL `app_lost`/`process_gone`;
  * PID reutilizado (*start time* diferente) → `app_lost`;
  * *lease* expirado → `app_lost`/`lease_expired`, e com o *lease* a 2,9 períodos ainda nada;
  * instância `stopped` → nada;
  * duas passagens seguidas → um único evento;
  * falha a meio da transação → nem estado novo nem log.
* **E2E (ADR-0012):** o hello-world ganha os cenários `crash` (*panic* numa *goroutine*) e `kill` (`SIGKILL` a
  si próprio). O central tem de receber um PANIC `app_crash` e um CRITICAL `app_lost` dentro do limite de AV5, e
  nenhum evento para o cenário `logs`, que termina com `Close`. O serviço do hello-world corre com `init: true`
  porque, como PID 1 do contentor, o kernel ignoraria o `SIGKILL` que envia a si próprio.

* **Conformidade (ADR-0026):** as regras C9 (*lease*), C10 (crash), C11 (saída sem `Close`) e C13 (remote
  parado mais de 3 *leases* sem falsos `app_lost`) provam o mesmo contra um remote real, para qualquer SDK. A
  C13 falhava antes da correção do arranque do remote (1 `app_lost` de uma aplicação viva).

**Resultado (02/12, antes da tag `v0.3.0`, com o SDK local):** todos os cenários do E2E passam. No AV5, o
`crash` chegou ao central em 3,5 s e o `kill` em 36,1 s, ambos dentro dos 60 s. Houve exatamente um evento por
morte e nenhum das três execuções que terminaram com `Close`. Com o hello-world noutro contentor, o PID não é
visível, por isso o `kill` mede o caminho do *lease* (3 × 10 s + verificação + envio).

## Histórico
* **2026-12-02 — o SDK passa a usar a API do agente (ADR-0026).** O registo, a renovação e o fim da instância
  deixam de ser escritas do SDK no *buffer* e passam a ser chamadas gRPC ao remote; o caminho do ficheiro de
  crash passa a vir do `Register`. A decisão (as duas camadas, os estados, os eventos) não muda. A bateria de
  conformidade encontrou dois defeitos, corrigidos: o *lease* contava o tempo em que o remote esteve parado
  (falsos `app_lost` depois de um reinício) e, no SDK, cada `Log` durante uma falha aumentava o intervalo entre
  tentativas, que podia passar de 3 *leases*.
