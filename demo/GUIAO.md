# Guião da demo ao vivo (10–15 min)

A demo prova à frente do professor os cenários de qualidade que o relatório mede, com o sistema real a correr:
o mesmo Compose do E2E (ADR-0012), com o *dashboard* em <http://localhost:8080>. O script `demo/demo.py` conduz
cada ato, mostra os comandos que corre e um painel com o estado **dos dois lados** (o *buffer* SQLite do host e o
PostgreSQL do central). Os números que ele imprime são medidos naquele momento.

**A mensagem a passar:** cada decisão foi tomada para um cenário de qualidade com uma medida, e cada medida
verifica-se, ao vivo ou nos dados do repositório. O que se vê na demo é a prova; os números de escala estão no
relatório.

---

## Antes da aula (T−30 min)

1. Docker a correr; os repositórios lado a lado (`monitor-ws/`), na `main`, com `git pull` feito.
2. Preparar (5 min a primeira vez, por causa das imagens; ~1 min depois):
   ```sh
   monitor-platform/demo/demo.py preparar
   ```
   Arranca PostgreSQL, central, nginx com TLS e o agente; cria o administrador, os hosts `host-demo` e
   `host-revogado`, uma regra de alerta (`error_level ≥ CRITICAL` no `host-demo`) e compila o *driver* do SDK.
   Termina com `✔ pronto` e um painel com 1 estatística no central.
3. No browser, já com sessão iniciada (**admin@e2e.local / monitor-demo-2026**), quatro separadores:
   `/hosts`, `/errors`, `/alerts` e `/` (*dashboard*). O `host-demo` deve estar *online*.
4. Dois terminais lado a lado: um para `demo/demo.py`, outro livre (para `demo/demo.py estado` ou
   `docker compose -p monitor-demo logs -f remote`). Letra grande (≥ 16 pt).
5. O PDF do relatório aberto em: Tabela de resumo dos cenários (cap. 7), Figura 2 (arquitetura final) e
   tabelas de carga SC2 e SC3.
6. Plano B: `demo/ensaio-referencia.txt` tem a saída completa de um ensaio. Se o Docker falhar, mostra-se esse
   ficheiro e as tabelas do relatório.

Durante a demo **não há rede para fora**: tudo corre na máquina (o TLS usa uma CA gerada na preparação).

---

## Plano (≈ 13 min; caminho curto de 10 min: saltar o ato 6)

| Tempo | Ato | O que se prova | Cenário / decisão |
|---|---|---|---|
| 0:00 | 1. O sistema a correr | a arquitetura final, em execução | D20, ADR-0019 |
| 1:00 | 2. Uma aplicação regista erros | o caminho de um registo, do SDK ao central | ADR-0026, ADR-0003, D13 |
| 2:30 | 3. O central morre e nada se perde | 0 perdidos, 0 duplicados, contados registo a registo | **AV1** (H,H), ADR-0020 |
| 5:30 | 4. Uma aplicação morre sem o dizer | *panic* e `SIGKILL` reportados pelo agente | **AV5**, ADR-0024 |
| 8:30 | 5. Uma chave revogada não entra | pausa por `UNAUTHENTICATED`, 0 linhas no central | **SE1** (H,H), ADR-0023 |
| 10:00 | 6. *(opcional)* Uma perda deixa de ser silenciosa | quarentena visível no central | **MN1**, D17 |
| 11:30 | 7. Um SDK noutra linguagem | conformidade contra o agente real | **IO2**, ADR-0026 |
| 12:30 | Fecho: os números de escala | SC1–SC5 no relatório | D5, D6, D8, D9 |

```sh
monitor-platform/demo/demo.py                  # tudo, com Enter entre passos
monitor-platform/demo/demo.py --sem-opcional   # caminho curto (sem o ato 6)
monitor-platform/demo/demo.py ato 4            # repetir ou saltar para um ato
```

---

## Ato 1 · O sistema a correr (1 min)

**Mostra:** a lista dos contentores no terminal; no browser, `/hosts` com o `host-demo` *online*.

**Diz:**
- "O Monitor tem duas unidades de *deployment*: em cada host, um agente *store-and-forward*; no servidor, um
  central monolítico em camadas, que pode ter várias instâncias atrás de um nginx." (Figura 2 do relatório)
- "As aplicações só falam com o agente do seu host. O agente guarda tudo num *buffer* local e entrega ao central
  por gRPC com TLS. O central grava no PostgreSQL."
- "O painel no fundo do terminal mostra os dois lados: o que está no *buffer* do host e o que chegou ao central."

## Ato 2 · Uma aplicação regista erros (1,5 min)

**O script:** corre o hello-world, que abre o SDK, regista 5 cópias de cada nível (INFO a PANIC) e fecha.
Espera que os 25 cheguem ao central (≈ 1–2 s).

**Mostra:** o painel (25 logs dos dois lados, 0 pendentes); no browser, `/errors` (filtrar por `hello-world`) e
`/alerts`: o PANIC simulado abriu um incidente da regra "Erro crítico ou pior".

**Diz:**
- "O SDK fala com o agente por uma API gRPC local, num *socket* Unix. Não conhece o central, não tem chaves e não
  vê o SQLite: é uma fachada, e o contrato está no `monitor-api` (ADR-0025, ADR-0026)."
- "Cada registo leva um número de sequência: um reenvio depois de um *timeout* é reconhecido e não fica duplicado."
- "O alerta é uma métrica `error_level`, uma das estratégias do D13: acrescentar uma métrica nova toca um ficheiro."

## Ato 3 · AV1: o central morre e nada se perde (3 min)

**O script:** `docker compose kill backend` (sem paragem graciosa); 50 logs com o central morto; mostra o painel
(pendentes a crescer) e as últimas linhas do agente (*Unavailable*). **Pausa**: Enter volta a arrancar o central.
Espera que o *buffer* esvazie e compara os dois lados **registo a registo**.

**Mostra:** o painel antes e depois; a linha de integridade: `perdidos 0`, `duplicados 0`, `sem origem no buffer 0`.

**Diz (durante a pausa):**
- "O agente guarda no SQLite do host e tenta de novo com *backoff* exponencial e *jitter*; respeita o atraso que o
  central lhe pedir."
- "Não há duplicados por construção: o central grava cada registo na mesma transação que um recibo (host, tipo,
  identificador de origem). É entrega *at-least-once* com deduplicação (ADR-0020)."
- "Este é o cenário AV1 (H,H). No relatório corre com **1 hora** de falha, no GitHub: 1 000 logs e 637
  estatísticas, 0 perdidos e 0 duplicados."

**Se demorar a entregar:** é o *backoff* do agente (até 5 min numa falha longa). Na demo a falha é curta; se
passar de 30 s, seguir para o ato seguinte e voltar a `demo.py estado` no fim.

## Ato 4 · AV5: uma aplicação morre sem o dizer (3 min)

**O script:** (1) o hello-world entra em *panic* numa *goroutine* que ninguém recupera; espera o evento
`app_crash` e mostra a mensagem e o início do *stack trace*. **Pausa.** (2) o hello-world faz `SIGKILL` a si
próprio; espera o evento `app_lost` (≈ 35 s).

**Mostra:** os tempos (crash ≈ 4–5 s; kill ≈ 34–36 s, limite 60 s); o painel com `crashed 1, lost 1, stopped N`;
em `/errors`, o PANIC "application crashed: panic: …" com o *stack trace*.

**Diz:**
- "Antes, uma aplicação só era vista a falhar se ela própria o dissesse. Um `fatal error` do *runtime*, um
  `os.Exit` ou o OOM *killer* ficavam invisíveis."
- "Duas camadas, decididas no agente, porque o central não distingue uma aplicação morta de uma rede em baixo:
  o *crash output* do *runtime* do Go vai para um ficheiro que o agente lê; e um *lease* renovado a cada 10 s."
- (enquanto espera pelo kill) "O hello-world está noutro contentor: o agente não vê o PID, só o *lease*, por isso
  são 3 × 10 s. No mesmo host, vê o processo desaparecer e deteta-o em cerca de 1 s."
- "As saídas limpas, com `Close`, não geram nada: são as instâncias `stopped`."

## Ato 5 · SE1: uma chave revogada não entra (1,5 min)

**O script:** arranca um segundo agente com a chave antiga de um host cuja chave foi regenerada; a aplicação
regista 10 logs; espera a pausa por `UNAUTHENTICATED`.

**Mostra:** a pausa em ≈ 0,7 s; `0` linhas no central de outros hosts; no *buffer* do intruso, 10 logs pendentes.

**Diz:**
- "Cada host tem uma chave aleatória de 256 bits; o central só guarda um *digest* HMAC, por isso uma fuga da base
  de dados não dá chaves utilizáveis (ADR-0023)."
- "O agente pausa em vez de insistir, e não deita fora nada: quando a chave for corrigida, um `SIGHUP` relê-a e a
  entrega retoma sem reiniciar (AV3, ADR-0011)."

## Ato 6 · MN1: uma perda deixa de ser silenciosa (opcional, 1,5 min)

**O script:** com o central em baixo, 5 logs; corrompe um no *buffer*; volta a arrancar tudo; espera que o central
veja a quarentena.

**Diz:** "Um registo que nunca vai chegar já não desaparece em silêncio: o agente reporta a quarentena com as
estatísticas, e uma regra `buffer_quarantined` pode alertar. Essa métrica foi a prova do MO1: três ficheiros Go."

## Ato 7 · IO2: um SDK noutra linguagem (1 min)

**O script:** corre duas regras da bateria de conformidade contra um agente real (cada regra arranca o seu):
C6 (o agente reinicia; a fila é entregue uma vez, pela ordem, em ≈ 0,6 s) e C10 (*panic* → `app_crash`).

**Diz:** "Uma equipa que escreva um SDK em Python ou Java só precisa do `agent.proto`, da mesma API e de passar as
13 regras. A bateria encontrou dois defeitos antes de passar; corre todas as noites."

## Fecho (1 min): o que a demo não mostra e o relatório mede

Abrir a tabela de resumo dos cenários (cap. 7) e citar:
- **SC2**: depois de 1 h em baixo, 1 000 hosts reenviam 441 000 registos: absorvidos em **42–44 s**, *dashboard*
  abaixo de **170 ms** (antes ≥ 10 s), sem perdas nem duplicados. Escritas em lote (D5) e controlo de admissão (D6).
- **SC4**: 30 dias de dados: *dashboard* de **74 s** para **< 0,7 s** sem particionar; o problema eram as consultas,
  não o volume (D9).
- **SC3**: cumpre-se em parte, e dizemo-lo: 3 instâncias não aumentam o débito (1,04×), porque o limite é a escrita
  no PostgreSQL. Uma instância já aguenta ~**180×** o regime normal (E9 com gatilho).
- **Código**: vulnerabilidades alcançáveis 91 → 0, lint 100 → 71, cobertura do central 40 → 68 %.
- **No fim: 26 ADR, 23 cenários, 22 cumprem-se.**

---

## Perguntas prováveis

| Pergunta | Resposta curta | Onde |
|---|---|---|
| Porque não microserviços? | Registo, recibo e alertas partilham uma transação; duas pessoas não operam N serviços; cada fronteira traz as oito falácias. O passo seguinte é *service-based* (E3), com gatilho. | cap. 6 (D20), ADR-0019 |
| Porque gRPC e não REST? | Não foi desempenho (33 pedidos/s). Foi o MO2: um contrato que o compilador obriga, com códigos de erro estáveis em vez de comparar texto em inglês, e `buf breaking` no CI. | D11, ADR-0003 |
| O SC3 falhou. Porquê? | O limite é o caminho de escrita do PostgreSQL (WAL), medido: CPU do central ≤ 11 %, latência proporcional à concorrência (lei de Little). Não escalámos a BD porque nenhum cenário o pede: uma instância chega a ~22 000 registos/s. | cap. 7 (SC3), E9 |
| Como garantem que não há duplicados? | Agente → central: recibo na mesma transação que o registo. SDK → agente: número de sequência por instância. O E2E compara os dois lados registo a registo. | ADR-0020, ADR-0026 |
| E se o agente estiver em baixo? | O SDK guarda os registos numa fila em memória e reenvia pela ordem. É o *trade-off* aceite: se a aplicação morrer antes de o agente voltar, perdem-se, e são contados. O gatilho para ter fila em disco está escrito. | ADR-0026, cap. 9 |
| Porque mudaram o ADR-0021? | O objetivo passou a incluir SDKs noutras linguagens; com o SQLite como contrato, cada SDK repetia o esquema e as regras, e o esquema ficava congelado. Uma decisão que muda dá um ADR novo (ADR-0001). | ADR-0026 |
| Porque SQLite no agente? | Local, transacional, sem servidor: guarda tudo com o central em baixo. Tem limite de tamanho com descarte por severidade (D19, AV4). | ADR-0020, D19 |
| O PostgreSQL é um ponto único de falha. | Sim, assumido (ADR-0018). A alta disponibilidade da BD é a evolução E4, com o gatilho de um requisito de RTO. | ADR-0018, cap. 8 |
| Como chegam aos 10 000 hosts? | Pelos gatilhos medidos, não por antecipação: primeiro o armazenamento (TimescaleDB, partições, recibos com horizonte), depois separar ingestão e *dashboard*. | cap. 8 |
| Os 1 000 hosts são reais? | Simulados com k6, com as regras do agente e o mesmo contrato; numa só máquina, com limites de CPU. Está nas ameaças à validade; comparam-se iterações medidas da mesma forma. | cap. 7, cap. 9 |
| As métricas de código provam manutenção? | São *proxies*; por isso medimos a manutenção diretamente: MO1 (uma métrica nova), MO2 (divergências provocadas), MO3 (experiência controlada) e *mutation testing* (87,9 %). | cap. 5, cap. 7 |
| Como testam lógica que depende do tempo? | Relógio injetado no central, no remote e no SDK; 0 `time.Sleep` nos testes. | D14, TE3 |
| Uma aplicação pendurada é detetada? | Não, e está escrito: a renovação do *lease* corre noutra *goroutine*. O gatilho é um caso real. | ADR-0024 |
| E a segurança do *socket* local? | Permissões 0660 (utilizador ou grupo do agente), mensagens ≤ 256 KiB, e o agente valida tudo à entrada. Fora do host não há acesso. | ADR-0026 |
| Como sabem que o SDK cumpre o contrato? | Bateria de conformidade, independente da linguagem, contra um agente real: 13 regras, todas as noites. | IO2 |
| Que processo seguiram? | Scrum adaptado a duas pessoas: uma iteração ADD por decisão, *definition of done* com ADR antes do código e medição, GitHub Projects, CI como porta do `main`. | cap. 6 (Processo) |
| Usaram assistentes de IA? | Sim, como ferramenta de programação, e está declarado no MO1. As decisões, os critérios e as medições estão nos ADR e nos dados, e são reproduzíveis. | cap. 7 (MO1) |
| Como se reproduz tudo? | Anexo A: `scripts/medir.py`, `loadtest/correr.sh`, `e2e/correr.py`, `conformance/conformar.py`; os resultados estão em `docs/metrics/`. | anexo A |

---

## Depois da aula

```sh
monitor-platform/demo/demo.py desligar
```
