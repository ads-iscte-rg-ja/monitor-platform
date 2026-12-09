# ADR-0026: Os SDKs falam com o remote por uma API gRPC local; o *buffer* SQLite é interno ao remote

* **Estado:** Aceite
* **Data:** 2026-12-02
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Interoperability, Modifiability (com Availability)
* **Cenários relacionados:** IO2, MO2, AV1, AV5
* **Substitui:** ADR-0021

## Contexto
Desde o ADR-0021, o SDK escrevia diretamente no *buffer* SQLite do remote. O contrato entre os dois era o
`schema.sql`: tabelas, colunas, tipos, `CHECK`s e, desde o ADR-0024, o caminho do ficheiro de crash. Com um só
SDK, em Go, isto funcionava e tinha uma vantagem forte: um registo sobrevivia ao remote parado, porque a
aplicação escrevia no ficheiro na mesma.

O objetivo passou a ser **ter SDKs noutras linguagens, para aplicações feitas por outras equipas**. Com o
esquema como contrato, isso tem custos que crescem com cada linguagem:
* **Cada SDK reimplementa o esquema e as regras.** Duas inserções numa transação, a validação (o ADR-0025 teve
  de alinhar os limites do SDK Go com os do remote por um teste que lê o código do remote), o *lease* e o
  caminho do crash. É conascência de nome, de tipo e de algoritmo replicada por N linguagens.
* **O esquema deixa de poder evoluir.** Um SDK antigo escreve diretamente nas tabelas: qualquer mudança que não
  seja aditiva parte as aplicações que não atualizaram, e não se pode obrigar 30 equipas a atualizar em
  conjunto.
* **O remote não vê o que entra.** A validação só acontecia à saída, para o central. Um registo inválido era
  aceite pelo SDK e só ia para quarentena mais tarde, longe da aplicação. O defeito do UTF-8 do ADR-0025, que
  bloqueou a entrega, entrou precisamente por aqui.
* **Cada SDK precisa de um *driver* SQLite**, com CGO em Go. Isso complica a compilação cruzada e as imagens.

Forças em jogo: a disponibilidade do ADR-0021 (uma aplicação não falha nem perde registos por o remote estar a
reiniciar); o contrato só aceita mudanças aditivas (ADR-0003); o acesso tem de continuar a ser só local; e o
desempenho de registar um erro tem de continuar desprezável para a aplicação.

## Decisão
1. **Um contrato novo no `monitor-api`, `monitor.agent.v1.AgentService` (v1.2.0, aditivo):** `Register`,
   `Renew`, `Log` e `Close`. O `.proto` é a especificação completa. Os tipos estão nas mensagens; as regras de
   comportamento (registo, *lease*, sequências, fila, crash output, limites e códigos de erro) estão no
   comentário inicial. Limites que o código Go usa (`MaxMessageBytes`, limites do *lease*) ficam em
   `limits.go`, escritos à mão, como no contrato de ingestão.
2. **O remote serve-o por um socket Unix** (`AGENT_SOCKET`, permissões 0660), sem TLS nem chave: o acesso é dado
   pelo sistema de ficheiros, como era com o ficheiro SQLite. O servidor (`internal/agentapi`) **valida cada
   registo com as regras do próprio remote** (`validation.ErrorContent`, as mesmas que o *sender* aplica antes do
   central) e responde `INVALID_ARGUMENT` com a razão. Grava-o no *buffer* com a sua entrada na fila, de uma vez.
   O *buffer* e o seu esquema passam a ser **internos ao remote**.
3. **Entrega exatamente uma vez, por sequência.** Cada instância numera os seus registos (1, 2, 3…) e envia-os
   um de cada vez, por ordem. O remote guarda a última sequência aceite de cada instância
   (`app_instances.last_sequence`, na mesma transação do registo) e confirma como duplicado um reenvio. Um
   registo cuja resposta se perdeu pode ser reenviado sem risco.
4. **Indisponibilidade do remote: fila em memória, limitada, no SDK.** Com o remote em baixo, o `Log` guarda o
   registo numa fila (10.000 por omissão) e devolve `nil`. Em segundo plano, o SDK tenta de novo (de 0,5 s até
   metade do *lease*), regista-se se for preciso e entrega a fila pela ordem. Com a fila cheia, descarta primeiro
   o registo menos grave e, entre esses, o mais antigo (a mesma política do ADR-0009). O `Open` nunca falha por o
   remote estar em baixo. O `Close` tenta entregar a fila dentro do prazo e diz quantos registos perdeu.
5. **SDK Go v0.3.0 sobre o contrato.** Sem SQLite e sem CGO. A API (`Open`, `Log`, `Close`, `Stats`, ADR-0025)
   não muda. O `ConnectDB` e o `LogError`, que expunham o *buffer*, saem já nesta versão, porque mantê-los
   obrigava o SDK a manter o SQLite. O SDK só verifica o que o transporte exige (nível conhecido e texto em
   UTF-8); todas as outras regras são do remote. O nome e a versão do SDK seguem no `Register` e ficam em
   `app_instances`.
6. **Uma bateria de conformidade independente da linguagem** (`monitor-platform/conformance`). Conduz cada SDK
   por um *driver* (um programa que fala JSON por linhas) contra um remote real, e verifica o *buffer*. São 13
   regras: registo, gravação fiel, ordem, recusa do que é inválido, `Close`, remote a reiniciar, remote em baixo
   no arranque, fila cheia, *lease*, crash, saída sem `Close`, `Close` que entrega a fila, e remote parado mais
   de 3 *leases*. Um SDK novo é conforme quando as 13 passam. Corre todas as noites
   (`.github/workflows/conformance.yml`), numa matriz por SDK.

## Fundamentação teórica
* **Interoperability → *Orchestrate* e *Tailor Interface*:** um contrato com uma especificação formal
  (`.proto`), de que se gera o cliente em qualquer linguagem, em vez de um esquema SQL que cada linguagem tem de
  interpretar.
* **Modifiability → *Encapsulate* e *Use an Intermediary*:** o *buffer* fica escondido atrás da API do agente,
  e o esquema volta a poder mudar dentro do remote. Juntamente com a fachada do ADR-0025, as aplicações não veem
  nem o transporte nem o armazenamento.
* **Conascência** (slide 08): a conascência de nome, de tipo e de algoritmo com o esquema (forte e espalhada por
  N SDKs) passa a ser conascência de nome e de tipo com um contrato versionado (`buf breaking`, ADR-0003), mais
  fraca e verificada por máquina. As regras de comportamento que o tipo não mostra são verificadas pela bateria
  de conformidade.
* **Fonte única das regras** (ADR-0015): a validação existe num só sítio, o remote, e aplica-se à entrada e à
  saída.
* **Availability:** *Retry* com *backoff* limitado, *Prevent Faults* (validação à entrada) e
  *Removal from Service* (a fila descarta primeiro o que importa menos). A entrega exatamente uma vez é o
  padrão *Idempotent Receiver*, com a sequência como chave.
* **Padrão *Client-Server* local** em vez de *Shared-Data*: o remote passa a ser o dono único do armazenamento.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Manter o SQLite partilhado (ADR-0021), com uma especificação do esquema e testes de conformidade | Torna o esquema público e congela-o: nenhuma mudança não aditiva, e as regras e o *lease* reimplementados em cada linguagem. Resolve a documentação, não o acoplamento |
| Híbrido: gRPC com recurso ao SQLite quando o remote está em baixo | Recupera a durabilidade com o remote parado, mas o SDK continuava a escrever no esquema: o acoplamento que esta decisão quer remover. Gatilho para reavaliar: perdas reais de registos por reinícios longos do remote |
| Fila em disco no SDK (um ficheiro por aplicação) | Durável, mas cada SDK teria o seu formato de ficheiro, a sua limpeza e os seus erros de disco; e o remote já é o ponto durável do *host*. A fila em memória cobre o caso normal (um reinício de segundos), e as perdas são contadas e reportadas |
| HTTP/JSON em vez de gRPC | Sem especificação formal nem geração de código; o projeto já usa gRPC e `buf` para a ingestão (ADR-0003) |
| TCP no *loopback* em vez de socket Unix | Precisaria de autenticação (qualquer processo do *host* poderia registar), e as permissões de um socket dão-na de graça |
| Validar também no SDK (limites copiados) | Seria a conascência que se quer remover. O remote responde na hora com a razão, por isso a aplicação sabe logo |

## Consequências
* **Positivas:**
  * Um SDK noutra linguagem precisa só do `agent.proto`, do mesmo `Open`/`Log`/`Close` e de passar a bateria de
    conformidade. Não precisa de SQLite nem de conhecer nenhuma tabela.
  * O esquema do *buffer* volta a ser um detalhe do remote, e pode mudar sem coordenar SDKs.
  * A validação existe num só sítio e acontece à entrada, com uma resposta imediata para a aplicação.
  * O SDK Go deixa de precisar de CGO, e as aplicações compilam de forma estática.
  * Cada instância fica identificada com o SDK e a versão que usa.
* **Negativas / *trade-offs*:**
  * **Durabilidade com o remote em baixo.** Antes, um registo feito com o remote parado ficava no disco. Agora
    fica na memória da aplicação: se ela morrer antes de o remote voltar, perde-se. Mitigação: o remote é um
    agente local que reinicia em segundos; a fila é entregue em ~0,6 s depois de ele voltar (C6); os descartes
    com a fila cheia são contados (`Stats`, `OnError`), e o `Close` diz quantos registos ficaram por entregar. O
    que estava na fila de uma aplicação que morre não é reportado. Gatilho para reavaliar: ver alternativa
    "híbrido".
  * **Um processo a mais no caminho.** Registar um erro passa a ser uma chamada local (socket Unix e um
    `fsync`), em vez de uma escrita direta. Na prática, o custo é o mesmo `fsync` de antes; a chamada local
    acrescenta décimas de milissegundo.
  * **O remote é agora um servidor.** Mitigação: só socket Unix, permissões 0660, mensagens limitadas a
    256 KiB, falhas internas devolvidas como `UNAVAILABLE` sem detalhes (que ficam no log do agente), e a regra
    depguard `remote-agentapi` impede a API de falar com o central.
  * **Contentores:** a aplicação monta a pasta do socket, e a do *crash output* no mesmo caminho, como antes
    montava o ficheiro SQLite.
  * **Um contrato a mais para versionar.** Segue as regras do ADR-0003 (`buf breaking`, só alterações
    aditivas na v1).

## Verificação
* **IO2 (conformidade):** `conformar.py` com o *driver* Go, 13 de 13 regras, 3 execuções seguidas sem falhas.
  A bateria encontrou dois defeitos antes de passar, ambos corrigidos e cobertos por teste: o remote contava o
  tempo em que esteve parado contra o *lease* (C6/C13: um `app_lost` falso de uma aplicação viva), e o SDK
  aumentava o intervalo entre tentativas a cada `Log` durante uma falha (renovação 9,7 s depois de o remote
  voltar, com um *lease* de 2 s; `TestRetriesNeverWaitMoreThanHalfALease`).
* **Remote:** testes do `agentapi` com o repositório real e um socket real: registo, validação (os mesmos
  casos que a quarentena), sequências e duplicados, ciclo de vida da instância, falhas do *buffer* como
  `UNAVAILABLE` sem detalhes, socket antigo substituído e ficheiro que não é socket recusado.
* **SDK:** testes contra um agente falso que segue o contrato e pode ser parado e arrancado: ordem, reenvio
  depois de uma resposta perdida, instância esquecida, fila cheia, *lease*, `Close`, concorrência (`-race`) e
  crash num subprocesso.
* **E2E (ADR-0012):** o hello-world fala com o remote pelo socket no volume partilhado; os cenários feliz, AV1,
  MN1, AV5 e SE1 continuam a passar (02/12, com o contrato e o SDK locais: AV1 sem perdas nem duplicados, AV5
  com o crash em 4,7 s e o *kill* em 33,9 s). O MN1 passou a gerar os logs com o central em baixo, em vez de com
  o remote parado: os logs entram agora pelo remote.
* **Contrato:** `buf lint` e `buf breaking` contra o `main` sem erros.

## Histórico
* **2026-12-03 — correção: um registo que o gRPC não leva já não fica na fila (SDK v0.3.2).** Um registo acima de
  `MaxMessageBytes` (256 KiB codificado) não passa no transporte: o gRPC recusa-o com `RESOURCE_EXHAUSTED`, que o
  contrato classificava como transitório. O SDK guardava-o e repetia-o para sempre, e a fila é entregue por
  ordem: ficavam bloqueados todos os registos seguintes, PANIC incluídos, até a aplicação terminar. O ponto 5
  passa a ser: o SDK verifica o nível, o UTF-8 e o tamanho do pedido codificado, porque são as três coisas que o
  transporte exige; as outras regras continuam a ser só do remote. Um registo nos limites do remote ocupa cerca
  de 112 KiB, pelo que só um registo inválido chega aos 256 KiB. O contrato (`agent.proto`, sem mudança de
  tipos) passou a dizer que `RESOURCE_EXHAUSTED` é um registo inválido, a não repetir; o SDK trata-o como
  `INVALID_ARGUMENT`. Verificação: `TestLogRefusesARecordTheTransportCannotCarry` e
  `TestNewPendingRefusesWhatGRPCCannotCarry` (o maior registo aceite continua a caber com a instância e a
  sequência nos valores máximos); a regra C4 da bateria recusa agora 7 registos, entre eles um de 256 KiB. Na
  mesma data, as regras de texto que o PostgreSQL do central exige passaram a ser verificadas na API do agente
  (ver ADR-0025, Histórico).
