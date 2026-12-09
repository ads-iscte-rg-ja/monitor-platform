# monitor-platform

Infraestrutura de qualidade e artefactos **transversais** do sistema Monitor: o CI partilhado pelos
repositórios Go, os testes de sistema, as decisões arquiteturais e o relatório de Arquitetura e
Desenho de Software (ADS). A razão de existir deste repositório está no
[ADR-0002](docs/adr/0002-repositorio-monitor-platform.md).

| Repositório | Papel |
|---|---|
| `monitor-central` | Servidor central: ingestão, dashboard, alertas, PostgreSQL |
| `monitor-remote` | Agente em cada host: recolha e entrega com buffer SQLite, API local para os SDKs |
| `monitor-api` | Contratos gRPC: ingestão (remote → central) e API do agente (SDK → remote) |
| `monitor-go-sdk` | Biblioteca para as aplicações Go reportarem erros e mortes ao agente do host |
| `monitor-hello-world` | Aplicação de exemplo que usa o SDK |
| `monitor-demo` | Demo ao vivo: aplicação web monitorizada pelo SDK, com o remote e o central em Docker |
| **`monitor-platform`** | **Este repositório** |

## Arrancar o sistema completo

O caminho mais curto corre tudo em Docker, numa só máquina:

- o servidor central: PostgreSQL, backend e nginx;
- um *host* monitorizado, com o agente (`monitor-remote`) e uma aplicação web que usa o SDK
  (`monitor-demo`);
- o [Mailpit](https://mailpit.axllent.org/), que recebe os emails dos alertas. Não é preciso
  nenhum servidor de email nem conta externa.

Requisitos: **Docker com Compose**, **Make** e **Go 1.26+**. O Go só é preciso para gerar o segredo
das chaves dos *hosts*.

```sh
mkdir monitor && cd monitor
for r in monitor-central monitor-remote monitor-demo; do
  git clone https://github.com/ads-iscte-rg-ja/$r
done
```

### 1. Central

```sh
cd monitor-central
cp .env.example .env && chmod 600 .env
```

No `.env`, definir:

| Variável | Valor |
|---|---|
| `POSTGRES_PASSWORD` | uma palavra-passe qualquer |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | a conta de administrador; a palavra-passe tem de 12 a 72 *bytes* |
| `SMTP_HOST`, `SMTP_PORT` | `mailpit` e `1025` |
| `SMTP_USER`, `SMTP_PASS` | vazios |

O resto pode ficar como está. Depois:

```sh
make key-secret                                                      # preenche HOST_API_KEY_SECRET
docker compose --env-file .env -f deployments/compose.yaml up --build -d
make docker/seed-admin                                               # cria o administrador
```

Este `docker compose` arranca também o nginx, que publica o dashboard (porta 3333) e a ingestão
gRPC (porta 3334). Por isso, aqui não se usa `make docker/up/build`, que arranca só o backend.

### 2. Mailpit e ligação do agente ao central

```sh
cd ../monitor-demo
docker compose up -d --build mailpit central-link
```

### 3. Registar o *host* no central

Abrir <http://localhost:3333> e entrar com o administrador.

1. **Hosts → Register host**: *Name* e *Hostname or IP* à escolha (por exemplo, `demo` nos dois) e
   *Health endpoint* `http://demo:8090/health`. Copiar a chave que o central mostra: só aparece
   uma vez.
2. Criar `monitor-demo/.env` com a linha `HOST_API_KEY=<chave>`.
3. **Account**: em *Email for alert notifications*, indicar o email que recebe os alertas.
   Qualquer endereço serve, porque o Mailpit apanha-os todos.
4. **Alerts**:
   - **New rule** para o *host*: *Metric* `error_level`, *Greater than*, *Threshold* `3`, com
     *Email notification*. Dispara com um registo ERROR ou mais grave (a escala é 1 INFO, 2 WARN,
     3 ERROR, 4 CRITICAL, 5 PANIC);
   - o central já criou a regra `host_offline` deste *host* (mais de 5 minutos offline, só no
     dashboard). Em **Edit**, mudar o *Threshold* para `0.1` (o mínimo aceite é 0,01) e ligar
     *Email notification*, para a ver disparar em segundos.

Como a aplicação ainda não arrancou, a *probe* falha e o central marca o *host* offline e manda o
primeiro alerta `host_offline`. É o esperado: o incidente resolve-se sozinho quando a aplicação
arrancar.

### 4. Agente e aplicação

Cada um no seu terminal, a partir de `monitor-demo`:

```sh
docker compose up --build --no-deps remote     # terminal A: o agente
docker compose up --build --no-deps demo       # terminal B: a aplicação
```

Um Ctrl-C num terminal para esse processo, como se fosse uma falha. Para o voltar a arrancar,
repete-se o comando.

| Endereço | O quê |
|---|---|
| <http://localhost:3333> | dashboard do central |
| <http://localhost:8090> | a aplicação: escolhe quantos registos por minuto envia de cada nível |
| <http://localhost:8025> | Mailpit: os emails dos alertas |

## Testar manualmente

Com o dashboard e a aplicação abertos lado a lado:

| Fazer | Esperado | Decisão |
|---|---|---|
| Na aplicação, pôr ERROR e CRITICAL a 6 por minuto e carregar em **Apply rates** | as linhas ficam verdes; os erros aparecem em **Error logs** no central; em menos de 30 s há um incidente em **Alerts** e um email no Mailpit | [ADR-0008](docs/adr/0008-metricas-de-alerta-como-strategy.md) |
| Ctrl-C no terminal do agente | as linhas novas ficam vermelhas: os registos esperam na memória da aplicação, que continua a funcionar | [ADR-0026](docs/adr/0026-grpc-local-entre-sdk-e-remote.md) |
| Voltar a arrancar o agente | em cerca de 5 s, as linhas vermelhas passam a verdes, pela ordem; os erros chegam ao central sem duplicados | [ADR-0020](docs/adr/0020-store-and-forward-em-sqlite-no-remote.md) |
| Com o agente parado, pôr INFO a 600 por minuto | em cerca de 20 s a fila da aplicação enche (200 registos); a partir daí descartam-se os INFO e os ERROR e CRITICAL ficam todos | [ADR-0026](docs/adr/0026-grpc-local-entre-sdk-e-remote.md) |
| Ctrl-C no terminal da aplicação | a *probe* do central falha; em 15 a 45 s o *host* fica offline, dispara a regra `host_offline` e chega um email | [ADR-0013](docs/adr/0013-probes-de-saude-escalaveis.md) |
| Arrancar a aplicação e carregar em **Crash the app** | a aplicação morre sem avisar; em cerca de 10 a 20 s o agente deteta-o e chega a **Error logs** um PANIC "application crashed", com o *stack trace* | [ADR-0024](docs/adr/0024-detecao-de-falhas-das-aplicacoes.md) |

As mensagens que a aplicação gera (por exemplo, "GET /orders answered in 120 ms") são simuladas:
imitam os registos de uma loja. O que cada estado da aplicação significa está no
[README do monitor-demo](https://github.com/ads-iscte-rg-ja/monitor-demo#the-page).

Também se pode:

- **Ver as métricas do central** (Prometheus em <http://localhost:9090>, Grafana em
  <http://localhost:3000>), a partir de `monitor-central`:
  `docker compose --env-file .env -f deployments/compose.yaml --profile observability up -d`.
- **Correr sem Docker** o agente e a aplicação, ou a aplicação de exemplo `monitor-hello-world`,
  com outros cenários de falha: ver o
  [README do monitor-demo](https://github.com/ads-iscte-rg-ja/monitor-demo#running-the-demo-without-docker)
  e o do [monitor-hello-world](https://github.com/ads-iscte-rg-ja/monitor-hello-world).

Para limpar, em `monitor-demo` correr `docker compose down -v`. Em `monitor-central` correr
`docker compose --env-file .env -f deployments/compose.yaml down`; com `-v`, apaga também a base de
dados.

## Estrutura

```
.github/workflows/
  go-ci.yml          workflow reutilizável: higiene, lint, testes, integração, govulncheck, SonarQube Cloud
  self-check.yml     CI deste repositório: actionlint, validação do lint, compilação do relatório
  e2e.yml            testes ponta a ponta, todas as noites
  conformance.yml    bateria de conformidade de cada SDK, todas as noites
lint/.golangci.yml   configuração única do golangci-lint (inclui as regras de camadas de todo o sistema)
scripts/ci-local.sh  as mesmas verificações do CI, para correr localmente
scripts/medir.py     mede os 4 repositórios e gera as tabelas do relatório (docs/metrics/)
templates/           ficheiros a copiar para cada repositório (ci.yml, dependabot.yml, sonar-project.properties)
e2e/                 testes ponta a ponta com os 4 componentes (Docker Compose)
conformance/         bateria de conformidade dos SDKs contra um remote real (ADR-0026)
loadtest/            testes de carga k6 e geração das tabelas do relatório
tools/codemetrics/   acoplamento entre pacotes (Martin) e complexidade por função
docs/
  adr/               registo de decisões arquiteturais
  metrics/           resultados das medições por iteração
report/              relatório de ADS em LaTeX
```

## Usar o CI num repositório

1. Copiar `templates/ci.yml` para `.github/workflows/ci.yml` (no `monitor-central`, manter `integration-packages`; nos outros, apagar).
2. Copiar `templates/dependabot.yml` para `.github/dependabot.yml`.
3. Copiar `templates/sonar-project.properties` para a raiz e preencher a organização e a chave do projeto.
4. Adicionar o secret `SONAR_TOKEN` ao repositório.

O workflow é chamado com `@v1`. Para publicar uma alteração ao pipeline, faz-se merge aqui e move-se a tag:
`git tag -f v1 && git push -f origin v1`.

> Os repositórios de outro dono só podem chamar o workflow reutilizável se este repositório for **público**.

## Verificações do CI no computador

Com os repositórios lado a lado (como em `monitor-ws/`), na raiz de qualquer repositório Go:

```sh
../monitor-platform/scripts/ci-local.sh
# testes de integração do central:
MONITOR_TEST_DSN='postgres://…' ../monitor-platform/scripts/ci-local.sh
```

Ferramentas, com as mesmas versões do CI:

```sh
go install github.com/golangci/golangci-lint/v2/cmd/golangci-lint@v2.15.0
go install golang.org/x/vuln/cmd/govulncheck@v1.10.0
```

## Medir

```sh
scripts/medir.py iter-N       # detalhes em docs/metrics/README.md
```

## Relatório

```sh
cd report && make            # main.pdf
make dados ITER=iter-7       # copia as tabelas de carga geradas (aval-sc*.tex)
make dados ITER=iter-8       # e a de métricas de código (aval-codigo.tex)
```
