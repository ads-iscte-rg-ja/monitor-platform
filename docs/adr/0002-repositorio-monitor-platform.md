# ADR-0002: Repositório `monitor-platform` para CI partilhado e artefactos transversais

* **Estado:** Aceite
* **Data:** 2026-11-18
* **Autores:** João Afonso, Rodrigo Gorjão
* **QA principal:** Modifiability (da infraestrutura de qualidade)
* **Cenários relacionados:** TE1, MO2

## Contexto
O sistema está dividido em repositórios Go (`monitor-central`, `monitor-remote`, `monitor-go-sdk`,
`monitor-hello-world` e, mais tarde, `monitor-api` e `monitor-demo`) que precisam das **mesmas** verificações de qualidade: formatação, lint com os
mesmos limites, testes com `-race`, vulnerabilidades e SonarQube Cloud. Há também artefactos que não
pertencem a nenhum repositório, porque dizem respeito ao **sistema inteiro**: testes E2E, testes de carga,
regras de dependência entre camadas, ADRs e o relatório de ADS.

Sem um CI comum, cada repositório acabaria com verificações e limites diferentes, e uma regressão (por
exemplo, testes de integração partidos) podia passar despercebida. Os artefactos transversais não têm um
repositório natural: a pasta de trabalho onde os repositórios estão clonados lado a lado não é um repositório
git, por isso perder-se-iam.

## Decisão
Criar o repositório `monitor-platform` com:
* `.github/workflows/go-ci.yml`: **workflow reutilizável** (`workflow_call`) com todo o pipeline. Cada repo
  tem só um `ci.yml` de ~20 linhas que o chama com `@v1`;
* `lint/.golangci.yml`: configuração **única** de lint, incluindo as regras `depguard` das camadas de todos os repos;
* `scripts/ci-local.sh`: as mesmas verificações, para correr localmente;
* `templates/`: o que o GitHub obriga a ter em cada repo (`ci.yml`, `dependabot.yml`, `sonar-project.properties`);
* `e2e/`, `loadtest/`, `tools/`: testes e ferramentas do sistema inteiro;
* `docs/`: ADRs, medições e avaliação de segurança; `report/`: relatório de ADS em LaTeX.

Os repositórios consomem uma **versão** do pipeline (tag `v1`, movida deliberadamente) e não o `main`.

## Fundamentação teórica
* **Abstract Common Services** (modifiability): o que é comum aos repositórios fica num só sítio.
* **Increase Cohesion**: CI, testes de sistema e documentação de arquitetura mudam pelas mesmas razões.
* **Restrict Dependencies** + versionamento: os repos dependem de uma interface versionada (`@v1`), por isso
  uma alteração no CI não parte todos os pipelines ao mesmo tempo.
* **Implementation structure** (allocation view, slide 02): mapeamento explícito dos elementos para repositórios.
* As regras `depguard` tornam a tática **Restrict Dependencies** executável. É uma verificação automática
  de que *"an implementation conforms to the specified architecture"* (slide 02).

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Copiar o pipeline para cada repositório | As cópias divergem; cada mudança tem de ser feita N vezes (o mesmo problema que o ADR-0015 resolve no código) |
| Workflow reutilizável dentro do `monitor-central` | O CI e os testes de sistema não pertencem ao central; acoplaria a infraestrutura de todos a um componente |
| **Monorepo** com todos os componentes | Elimina a duplicação de raiz e permite mudanças atómicas ao contrato, mas perde a separação deliberada de módulos (`GOWORK=off` no central, ciclo de vida e versões próprios do SDK e do contrato, que outras equipas consomem). Fica como evolução possível |
| Composite action para o setup do Go | Os passos de setup são 2 linhas; a action acrescentava mais uma referência versionada a manter (YAGNI) |

## Consequências
* **Positivas:** uma alteração ao CI faz-se 1 vez; os limites de qualidade são iguais em todo o lado; a
  arquitetura de módulos fica escrita como regras verificáveis; o professor tem um repositório com a arquitetura,
  as decisões, a infraestrutura de qualidade e o relatório.
* **Negativas / trade-offs:**
  * testar uma alteração ao CI exige um PR aqui e mover a tag;
  * o `monitor-platform` conhece os caminhos internos dos outros repos (regras `depguard`), por isso mover um
    pacote exige também um PR aqui. Aceite: essas mudanças são **arquiteturais** e devem ser revistas como tal;
  * o pipeline faz *checkout* de outros repositórios (a configuração de lint do `monitor-platform` e, no SDK
    e no hello-world, o esquema do `monitor-remote`). O `GITHUB_TOKEN` de cada job só dá acesso ao próprio
    repositório, mesmo dentro da organização, por isso estes repositórios têm de ser **públicos** (ou seria
    preciso uma GitHub App). Isto é coerente com a decisão de tornar todos os repos públicos.

## Verificação
* Os repositórios de código correm o pipeline através de `go-ci.yml@v1` (TE1).
* `golangci-lint config verify` e `actionlint` passam no CI do próprio `monitor-platform` (`self-check.yml`).
* Validação a 2026-11-18: a configuração deteta uma violação real `handlers → database`
  (`monitor-central/internal/handlers/health.go`, entretanto corrigida) e não dá falsos positivos entre repos.

## Histórico
* **2026-11-19, correção:** a consequência sobre repositórios públicos foi reescrita. Dizia que o *workflow*
  reutilizável só podia ser chamado de repositórios de outro dono se o `monitor-platform` fosse público; a
  experiência mostrou que, mesmo dentro da organização, o *checkout* da configuração de lint e dos repositórios
  irmãos com o `GITHUB_TOKEN` exige repositórios públicos. A decisão não muda. Também se corrigiu o tamanho do
  `ci.yml` de cada repositório (~10 para ~20 linhas).
