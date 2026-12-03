# Conformidade dos SDKs

Decisão: [ADR-0026](../docs/adr/0026-grpc-local-entre-sdk-e-remote.md) (cenário IO2 do plano).

Um SDK do Monitor, em qualquer linguagem, fala com o `monitor-remote` do seu host pelo contrato
[`monitor.agent.v1`](https://github.com/ads-iscte-rg-ja/monitor-api/blob/main/proto/monitor/agent/v1/agent.proto)
(gRPC sobre um socket Unix). O `.proto` diz **o que** se envia. Esta bateria prova o **comportamento** que o
contrato exige e que os tipos não mostram: a ordem, a entrega exatamente uma vez, a fila durante uma falha do
remote, o lease e o crash output.

```
conformar.py ──JSON, uma linha por comando──▶ driver (o SDK em teste) ──gRPC, socket Unix──▶ monitor-remote real
     └──────────────────────────── lê o buffer SQLite do remote e verifica ─────────────────────────┘
```

A bateria compila e arranca um `monitor-remote` real, com um buffer novo para cada regra. O remote não fala com
nenhum central (o endereço aponta para uma porta fechada), por isso os registos ficam no buffer, onde se
verificam. A bateria só lê o buffer: os SDKs nunca o veem.

## Correr

Precisa de Go e Python 3 (só biblioteca padrão), com os repositórios lado a lado e o `go.work` de
`scripts/go-work.sh`, para o remote ver o `monitor-api` local.

```sh
go build -o /tmp/driver-go ./monitor-go-sdk/conformance/driver
monitor-platform/conformance/conformar.py --driver /tmp/driver-go             # todas as regras (~1 min)
monitor-platform/conformance/conformar.py --driver /tmp/driver-go --regra C6  # só uma
```

O resultado fica em `resultados/<sdk>-<versão>-<data>.json`, com o fim do log do remote de cada regra que
falhe. Código de saída: 0 se todas passam, 1 se alguma falha, 2 se o remote não compila.

## Regras

Cada regra corre num remote novo. Lease de 2 s (exceto C9); o remote verifica as instâncias a cada 1 s.

| Regra | O que se verifica no buffer do remote |
|---|---|
| **C1** | `open` regista uma instância `running` com o PID do processo do driver, o nome e a versão do SDK que o driver declara em `hello`, o lease pedido e a aplicação e o ambiente sem espaços à volta |
| **C2** | `log` grava o nível (sem distinguir maiúsculas), a mensagem, o stack trace, os metadados e o momento enviados; sem detalhes, stack trace nulo, metadados `{}`; a aplicação e o ambiente vêm do `open` |
| **C3** | 30 registos seguidos chegam todos, uma vez, pela ordem |
| **C4** | o que o remote recusa (nível desconhecido, mensagem vazia ou acima de 16 KiB, stack trace acima de 64 KiB, metadados que não são JSON, momento no futuro, registo acima de 256 KiB, que o gRPC não leva) chega à aplicação como `invalid_record` e não entra no buffer; um registo exatamente nos limites entra |
| **C5** | `close` deixa a instância `stopped`; um `log` depois dele é `closed`; uma saída limpa não gera eventos |
| **C6** | com o remote a reiniciar, 5 registos feitos com ele parado ficam em espera (`stats`) e são entregues quando volta: uma vez, pela ordem, com o momento original |
| **C7** | `open` não falha com o remote em baixo; o SDK regista-se e entrega o que guardou quando ele arranca |
| **C8** | com uma fila de 2 e o remote parado, um PANIC descarta o INFO mais antigo; um INFO quando só há registos mais graves é `queue_full`; `stats` conta 2 descartados; entregam-se ERROR e PANIC |
| **C9** | com lease de 1 s, a instância continua `running` ao fim de mais de 3 leases e a última renovação tem menos de 2,5 s |
| **C10** | um erro que a linguagem não trata (`crash`) é reportado pelo remote como PANIC `app_crash`, com o crash output, e a instância fica `crashed` |
| **C11** | uma saída sem `close` (`exit`) é reportada como CRITICAL `app_lost` e a instância fica `lost` |
| **C12** | `close` logo a seguir ao remote voltar entrega a fila antes de terminar a instância |
| **C13** | com o remote parado mais de 3 leases, nenhuma aplicação viva é reportada como perdida quando ele volta |

## Protocolo do driver

O driver é um programa que usa o SDK e lê comandos JSON no `stdin`, um por linha, respondendo a cada um com uma
linha JSON no `stdout`. Tem de ser **o próprio processo do SDK** (não um `go run` nem um script que lança
outro processo), porque a C1 compara o PID e a C10/C11 matam-no.

| Comando | Campos | O driver |
|---|---|---|
| `hello` | | responde `{"ok":true,"sdk":"<nome>","version":"<versão>"}`, os valores que o SDK envia no `Register` |
| `open` | `socket`, `app`, `environment`, `lease_seconds`, `queue_limit` (0 = omissão) | abre o cliente |
| `log` | `level`, `message`, `stack_trace`, `metadata` (texto JSON), `created_at` (RFC 3339), os três últimos opcionais | regista um erro |
| `stats` | | responde `{"ok":true,"queued":n,"dropped":n}` |
| `close` | `timeout_ms` | fecha o cliente, com esse prazo |
| `crash` | | morre com um erro que a linguagem não trata (em Go, um *panic* numa *goroutine*) |
| `exit` | | termina com código 0 sem fechar o cliente |

Resposta: `{"ok":true}` ou `{"ok":false,"kind":"<tipo>","error":"<texto>"}`, com `kind` um de `invalid_record`,
`invalid_config`, `queue_full`, `closed`, `other`, ou `protocol` (o driver não percebeu o comando). O driver Go
está em `monitor-go-sdk/conformance/driver`.

## Acrescentar um SDK noutra linguagem

1. Gerar o cliente a partir do `agent.proto` com o `protoc`/`buf` da linguagem.
2. Implementar a mesma API (`Open`, `Log`, `Close`, `Stats`, os cinco níveis, os mesmos tipos de erro) e as
   regras do início do `agent.proto`: registo e nova tentativa em segundo plano, lease, sequências, fila
   limitada que descarta primeiro o menos grave, reenvio pela ordem, crash output no ficheiro que o
   `Register` indica, criado com permissões 0640. O SDK Go é a implementação de referência.
3. Escrever o driver e correr esta bateria até as 13 regras passarem.
4. Acrescentar o SDK ao workflow `conformance.yml`, para a bateria correr a cada alteração do contrato ou do
   remote.
