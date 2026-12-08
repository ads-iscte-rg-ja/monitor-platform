# ADR-0003: Contrato de ingestão em gRPC, num repositório `monitor-api` versionado

* **Estado:** Aceite
* **Data:** 2026-11-19
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Modifiability (com Interoperability)
* **Cenários relacionados:** MO2, IO1; afeta SC1–SC3, SC5 (testes de carga) e AV1 (store-and-forward)

## Contexto
O remote envia a telemetria ao central em lotes, e a reação do remote a cada resposta é o que garante AV1: pôr um
registo em quarentena, dividir o lote, tentar mais tarde ou pausar. Se o contrato entre os dois for **implícito**
(estruturas JSON definidas à mão em cada repositório, pares código HTTP + texto de erro documentados só no
código), o acoplamento fica escondido:

* para distinguir "este registo é inválido" de "o lote está mal formado", o remote acabaria a comparar o
  **texto** da mensagem de erro do central; mudar uma frase no central mudaria o comportamento do remote sem que
  nada falhasse;
* as estruturas de cada lado divergiriam sem aviso;
* um agente noutra linguagem (IO1) teria de ler o código do central para saber o que cada resposta significa.

O desempenho **não** é argumento: a 1.000 hosts a ingestão são ~33 pedidos/s (relatório, estimativas), trivial
para qualquer protocolo.

## Decisão
1. **Contrato em Protocol Buffers**, serviço gRPC `monitor.ingest.v1.IngestService` com dois métodos
   unários, `IngestStats` e `IngestErrors`, com lotes de 1 a 100 registos.
2. **Repositório próprio `monitor-api`** (módulo Go `github.com/ads-iscte-rg-ja/monitor-api`), com o
   `.proto` e o código Go gerado, versionado por *tags* semânticas (`v1.x.y`). O central (servidor) e o
   remote (cliente) dependem dele pelo `go.mod`. A geração usa `buf`; o CI do repositório corre
   `buf lint`, `buf breaking` contra o `main` e verifica que o código gerado está atualizado.
3. **Erros com códigos estáveis**, nunca com texto:
   | Situação | Código gRPC | Detalhe | O remote… |
   |---|---|---|---|
   | Um registo inválido | `INVALID_ARGUMENT` | `RecordRejection{source_id, reason}` (`enum RejectionReason`) | põe esse registo em quarentena |
   | Lote inválido (vazio, >100, IDs repetidos) | `INVALID_ARGUMENT` | — | pausa (violação de contrato) |
   | Lote acima do tamanho máximo (1 MiB) | `RESOURCE_EXHAUSTED` | sem `RetryInfo` | divide o lote |
   | Sobrecarga (ADR-0006) | `RESOURCE_EXHAUSTED` | `google.rpc.RetryInfo` | tenta depois do atraso indicado |
   | Indisponível / falha interna | `UNAVAILABLE` / `INTERNAL` | `RetryInfo` opcional | tenta mais tarde |
   | Chave inválida | `UNAUTHENTICATED` | — | pausa até ser corrigida |
4. **Autenticação por *host***: a chave do host vai no metadado `x-api-key` e é validada por um
   *interceptor* antes de a mensagem ser processada; a identidade do host sai da chave, nunca da mensagem
   (ADR-0023).
5. **Só a ingestão é gRPC.** O dashboard e o resto da interface continuam em HTTP; não há endpoints HTTP de
   ingestão, para não duplicar autenticação, validação e admissão.
6. **Transporte**: o central serve gRPC numa porta própria (`GRPC_PORT`), em texto simples atrás do
   proxy TLS que também serve o HTTP; o remote exige TLS fora de *loopback* (`CENTRAL_GRPC_URL=https://…`).
7. A camada gRPC do central (`internal/grpcapi`) é uma camada de transporte, ao lado de `handlers`: usa
   `services`, nunca `repositories` nem `database` (regra `depguard`).

## Fundamentação teórica
* **Interoperability → Manage Interfaces / Orchestrate** (slide 03): o contrato é um artefacto próprio, com
  sintaxe **e semântica** (códigos de rejeição) explícitas; gerar clientes noutras linguagens a partir do
  `.proto` serve IO1.
* **Modifiability → Reduce Coupling / Encapsulate / Use an Intermediary**: não há acoplamento semântico pelo
  texto das mensagens; as duas implementações dependem de uma interface versionada e não uma da outra.
  `buf breaking` torna uma alteração incompatível um erro de CI, que é a medida de MO2.
* **Restrict Dependencies + versionamento** (como o `@v1` do ADR-0002): central e remote escolhem a versão
  do contrato que usam.
* Padrão **Client-Server**, com um conector RPC sobre HTTP/2.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| HTTP/JSON com um campo `code` estável, OpenAPI e *fixtures* testadas dos dois lados | Resolve o acoplamento pelo texto, mas a especificação fica **ao lado** do código: nada obriga as duas implementações a segui-la, só os testes de *fixtures*. Com protobuf o compilador obriga |
| `.proto` dentro do `monitor-central` | O remote passaria a depender do repositório e das versões do central; o contrato é do sistema, não de um componente |
| Cópia do `.proto` em cada repositório + teste de comparação | Duas cópias divergem; é o problema que se quer evitar |
| HTTP e gRPC ao mesmo tempo para a ingestão | Duplica autenticação, validação e o controlo de admissão (ADR-0006) sem nenhum cliente que o peça |
| gRPC com *streaming* para o *backlog* | Os lotes unários de 100 já cumprem SC2 nas estimativas; *streaming* complica o controlo de admissão e a deduplicação (YAGNI) |

## Consequências
* **Positivas:** contrato único e tipado; o remote decide pela razão, nunca pelo texto; alterações
  incompatíveis detetadas no CI; clientes noutras linguagens gerados a partir do `.proto` (IO1).
* **Negativas / trade-offs:**
  * mais um repositório e um passo de geração de código; mitigado por o código gerado ficar versionado no
    `monitor-api`, e os consumidores não precisarem do `buf`;
  * um balanceador entre remote e central tem de suportar HTTP/2 e distribuir pedidos, não ligações (ADR-0007);
  * a sobrecarga sinaliza-se com `RESOURCE_EXHAUSTED + RetryInfo` (ADR-0006);
  * os testes de carga usam o cliente gRPC do k6 (`k6/net/grpc`);
  * depurar à mão exige `grpcurl` em vez de `curl`.

## Verificação
* **MO2:** mudar o texto de uma mensagem de erro no central não altera o comportamento do remote (teste:
  o remote decide só pelo `RejectionReason`); uma alteração incompatível ao `.proto` faz falhar `buf breaking`.
* **AV1 / store-and-forward:** os testes do remote cobrem os quatro comportamentos (quarentena, dividir,
  tentar mais tarde, pausar) contra um servidor gRPC em memória (`bufconn`).
* **SE1:** chave inválida → `UNAUTHENTICATED` e nada persistido (teste no central).
* **IO1:** o gerador de carga k6 é um segundo cliente, em JavaScript, escrito só a partir do `.proto`.

**Resultado (relatório, capítulo 6):** IO1 cumprido. O cliente k6 confirmou os 441.000 registos de SC2 e os
73.229 de uma fase de SC4, todos gravados e sem duplicados.
