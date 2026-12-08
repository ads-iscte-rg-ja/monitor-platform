# ADR-0001: Registar as decisões arquiteturais em ADRs no monitor-platform

* **Estado:** Aceite
* **Data:** 2026-11-18
* **QA principal:** Modifiability (manutenção do conhecimento arquitetural)
* **Cenários relacionados:** — (transversal)

## Contexto
O Monitor é um sistema distribuído, com vários repositórios e duas pessoas a trabalhar nele. As decisões que mais
pesam (onde ficam os dados, como se entrega sem perder nem duplicar, como se autentica um *host*, que estilo tem
cada componente) não se leem no código: o código mostra o *quê*, não o *porquê* nem as alternativas que ficaram de
fora. Os slides de ADS lembram que *"every software system has a software architecture (not necessarily known to
anyone)"* e que, sem documentação, é *"impossible to evaluate the architecture"*. O projeto é avaliado pela
fundamentação das decisões, e o sistema continua a evoluir depois da entrega.

## Decisão
* Cada decisão arquitetural fica num ficheiro `docs/adr/NNNN-titulo.md`, com o modelo `0000-modelo.md`: contexto
  e evidência, decisão, fundamentação teórica, alternativas, consequências, verificação e histórico.
* Registam-se também as **decisões fundadoras** do sistema (base de dados, *store-and-forward*, estilo,
  *outbox*, chaves dos *hosts*: ADR-0018 a ADR-0023), de que as restantes dependem, para que nenhuma decisão
  estrutural fique só no código.
* A **decisão** de um ADR aceite não se altera. Uma decisão que muda dá origem a um ADR novo que **substitui** o
  anterior, e o estado do antigo é atualizado. Assim fica o histórico do raciocínio, incluindo as decisões revistas
  (como recomendam a AWS Prescriptive Guidance e o Azure Well-Architected Framework).
* São permitidas **correções** que não mudam a decisão: esclarecer o texto, corrigir um facto ou atualizar uma
  consequência que a experiência confirmou. Cada correção fica registada na secção **Histórico** do próprio ADR,
  com a data, o que mudou e porquê. Na dúvida sobre se é correção ou mudança de decisão, é mudança: ADR novo.
* O ADR faz parte do mesmo PR que o código da decisão.
* O anexo B do relatório lista os ADR em vigor; o relatório refere-os pelo número.

## Fundamentação teórica
* *Write for the reader* e documentar o que é ensinado a quem chega, o que tem risco e o que muda com frequência (slide 06).
* *"The architecture should be visible & self-evident … make decisions obvious, well communicated & defended"* (slide 06).
* Documentar só o que dá retorno (slide 02): um ADR curto por decisão em vez de documentação exaustiva.

## Alternativas consideradas
| Alternativa | Porque foi rejeitada |
|---|---|
| Documento único de arquitetura | Mistura decisões com tempos diferentes; perde o histórico de decisões revistas |
| Documentação UML completa | Custo alto, pouco retorno (YAGNI, slide 06) |
| Decisões só no relatório LaTeX | O relatório é uma entrega; os ADRs continuam a ser usados depois dela |

## Consequências
* **Positivas:** o raciocínio fica rastreável; o relatório liga cada mecanismo a um ADR em vez de repetir o
  raciocínio; as decisões revistas (ex.: o SDK a escrever no *buffer*, ADR-0021, substituído pela API local,
  ADR-0026) mostram a adaptação aos requisitos.
* **Negativas:** disciplina extra em cada PR. Mitigação: modelo curto e revisão cruzada sempre que possível.

## Verificação
Cada mecanismo da tabela de rastreio do relatório (capítulo 4) aponta para um ADR aceite, e cada ADR tem uma
secção de verificação com o cenário, o teste ou a medição que o prova.

## Histórico
* **2026-11-19, correção:** a regra de imutabilidade passou a distinguir correções (permitidas e registadas nesta
  secção) de mudanças de decisão (ADR novo). Motivo: o ADR-0002 tinha sido esclarecido depois de aceite sem que a
  regra o previsse; a prática da indústria faz esta distinção.
* **2026-11-19, correção:** a revisão cruzada passou de "obrigatória" a "sempre que possível". Com uma equipa de
  duas pessoas, uma revisão obrigatória bloquearia o trabalho sempre que uma delas não estivesse disponível; a
  proteção do `main` exige CI verde mas 0 aprovações. A decisão deste ADR não muda.
* **2026-11-22, correção:** as figuras do relatório usam UML (implantação, classes, sequência, atividade) e o
  processo de desenvolvimento BPMN, as notações habituais pedidas no enunciado. A alternativa rejeitada continua a
  sê-lo: não se mantém um modelo UML completo do código, só os diagramas das vistas. A decisão não muda.
