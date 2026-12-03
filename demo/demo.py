#!/usr/bin/env python3
"""Demo ao vivo do Monitor: o sistema inteiro a correr e os cenários de qualidade provados à frente de quem vê.

Reutiliza o sistema do E2E (e2e/compose.yaml: PostgreSQL, central, nginx com TLS, remote, hello-world com o SDK)
e as suas funções, com o dashboard publicado em http://localhost:8080 (demo/compose.demo.yaml). O guião do
apresentador está em demo/GUIAO.md.

Uso (Docker com Compose, openssl, Go e Python 3; os repositórios lado a lado):
    monitor-platform/demo/demo.py preparar      # ANTES da aula (~5 min a primeira vez): constrói e arranca tudo
    monitor-platform/demo/demo.py               # a demo, ato a ato (Enter avança; Ctrl+C sai)
    monitor-platform/demo/demo.py ato 4         # só um ato
    monitor-platform/demo/demo.py estado        # o painel, a qualquer momento
    monitor-platform/demo/demo.py desligar      # apaga contentores e volumes
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import subprocess
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent / "e2e"))
import correr as e2e  # noqa: E402  (o condutor do E2E: Compose, PostgreSQL, SQLite, esperas com prazo)

e2e.COMPOSE = ["docker", "compose", "-p", "monitor-demo", "-f", str(e2e.AQUI / "compose.yaml"),
               "-f", str(AQUI / "compose.demo.yaml")]
SESSAO = e2e.ESTADO / "demo.json"  # chaves e hosts da demo, para os comandos seguintes usarem os mesmos
DRIVER = e2e.ESTADO / "driver-go"
DASHBOARD = "http://localhost:8080"
ADMIN = ("admin@e2e.local", "monitor-demo-2026")
# O Compose interpola as chaves mesmo para apagar: valores provisórios antes de haver uma sessão.
CHAVES_VAZIAS = e2e.Chaves(*["provisoria"] * 6)

# --------------------------------------------------------------------------- apresentação no terminal

B, D, VERDE, AMARELO, AZUL, VERM, FIM = "\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[36m", "\033[31m", "\033[0m"


def titulo(n: int, texto: str, minutos: str, ligacao: str) -> None:
    print(f"\n{B}{AZUL}{'═' * 100}\n  ATO {n} · {texto}   {D}({minutos}){FIM}\n  {D}{ligacao}{FIM}\n"
          f"{B}{AZUL}{'═' * 100}{FIM}")


def diz(texto: str) -> None:
    """O que se está a fazer, numa frase que se pode ler em voz alta."""
    print(f"{AMARELO}▸ {texto}{FIM}")


def mostra(comando: str) -> None:
    print(f"{D}$ {comando}{FIM}")


def ok(texto: str) -> None:
    print(f"{VERDE}✔ {texto}{FIM}")


def pausa(interativo: bool, texto: str = "Enter para continuar") -> None:
    if interativo:
        input(f"{D}[{texto}]{FIM}")


# --------------------------------------------------------------------------- estado dos dois lados

def carregar() -> dict[str, int]:
    if not SESSAO.exists():
        sys.exit("A demo ainda não foi preparada: corra primeiro  demo/demo.py preparar")
    dados = json.loads(SESSAO.read_text())
    e2e.CHAVES = e2e.Chaves(**dados["chaves"])
    return dados["hosts"]


def contagens(host: int) -> dict:
    b = e2e.buffer("remote")
    inst = dict(e2e.sqlite("remote", "SELECT state, COUNT(*) FROM app_instances GROUP BY state"))
    linha = e2e.psql(f"""SELECT
 (SELECT COUNT(*) FROM error_logs WHERE host_id={host}),
 (SELECT COUNT(*) FROM machine_stats WHERE host_id={host}),
 (SELECT COALESCE(MAX(quarantined),0) FROM host_buffer_status WHERE host_id={host}),
 (SELECT COUNT(*) FROM error_logs WHERE host_id={host} AND metadata->>'kind'='app_crash'),
 (SELECT COUNT(*) FROM error_logs WHERE host_id={host} AND metadata->>'kind'='app_lost'),
 (SELECT COUNT(*) FROM alert_events WHERE host_id={host})""")[0]
    c = dict(zip(["logs", "estatisticas", "quarentena", "app_crash", "app_lost", "incidentes"], map(int, linha)))
    return {"buffer": b, "instancias": {k: int(v) for k, v in inst.items()}, "central": c}


def painel(host: int, titulo_: str = "Estado") -> dict:
    try:
        e = contagens(host)
    except RuntimeError as erro:
        print(f"{VERM}painel indisponível: {str(erro).splitlines()[0]}{FIM}")
        return {}
    b, c, i = e["buffer"], e["central"], e["instancias"]
    print(f"{B}┌─ {titulo_} {'─' * (94 - len(titulo_))}{FIM}")
    print(f"{B}│{FIM} {B}HOST{FIM} (buffer SQLite do remote)   logs: {b['logs']:>5}   pendentes: {AMARELO}{b['logs_pendentes']:>4}{FIM}"
          f"   entregues: {VERDE}{b['logs_enviados']:>5}{FIM}   quarentena: {b['quarentena']}"
          f"   instâncias: {', '.join(f'{k} {v}' for k, v in sorted(i.items())) or '—'}")
    print(f"{B}│{FIM} {B}CENTRAL{FIM} (PostgreSQL)              logs: {c['logs']:>5}   estatísticas: {c['estatisticas']:>4}"
          f"   quarentena vista: {c['quarentena']}   app_crash: {c['app_crash']}   app_lost: {c['app_lost']}"
          f"   incidentes: {c['incidentes']}")
    print(f"{B}└{'─' * 97}{FIM}")
    return e


def integridade(host: int) -> dict[str, int]:
    """O que o remote marcou como entregue tem de estar no central uma só vez, e nada a mais (AV1)."""
    entregues = {int(r[0]) for r in e2e.sqlite("remote", "SELECT record_id FROM delivery_status "
                                                          "WHERE record_type='error_log' AND sent_at IS NOT NULL")}
    no_buffer = {int(r[0]) for r in e2e.sqlite("remote", "SELECT id FROM error_logs")}
    no_central = [int(r[0]) for r in e2e.psql(f"SELECT source_id FROM error_logs WHERE host_id={host}")]
    return {"entregues": len(entregues), "no_central": len(no_central),
            "perdidos": len(entregues - set(no_central)), "duplicados": len(no_central) - len(set(no_central)),
            "sem_origem": len(set(no_central) - no_buffer)}


# --------------------------------------------------------------------------- preparação (antes da aula)

def preparar() -> None:
    print(f"{B}A preparar a demo: certificados, imagens, sistema, hosts, regra de alerta e driver do SDK.{FIM}")
    e2e.CHAVES = CHAVES_VAZIAS
    e2e.compose("--profile", "aplicacao", "--profile", "se1", "down", "-v", "--remove-orphans", verificar=False)
    chaves = e2e.preparar()
    env = e2e.ESTADO / "central.env"
    env.write_text("\n".join(f"ADMIN_PASSWORD={ADMIN[1]}" if l.startswith("ADMIN_PASSWORD=") else l
                             for l in env.read_text().splitlines()) + "\n")
    e2e.CHAVES = chaves
    mostra("docker compose build && up (PostgreSQL, migrações, central, nginx, remote)")
    hosts = e2e.arrancar()
    # O administrador do dashboard (o E2E não precisa dele): o mesmo comando seed que a instalação usa.
    mostra("docker compose run backend /app/bin/seed")
    e2e.compose("run", "--rm", "--no-deps", "backend", "/app/bin/seed")
    e2e.psql(f"UPDATE hosts SET name='host-demo', hostname='host-demo.local' WHERE id={hosts['principal']}")
    e2e.psql(f"UPDATE hosts SET name='host-revogado', hostname='host-revogado.local' WHERE id={hosts['revogado']}")
    # Uma regra de utilizador: qualquer CRITICAL ou PANIC deste host abre um incidente (métrica error_level, D13).
    e2e.psql(f"""INSERT INTO alerts(name, host_id, metric, condition, threshold, severity)
 VALUES('Erro crítico ou pior', {hosts['principal']}, 'error_level', 'gt', 4, 'critical')""")
    SESSAO.write_text(json.dumps({"chaves": dataclasses.asdict(chaves), "hosts": hosts}))
    mostra("go build monitor-go-sdk/conformance/driver")
    subprocess.run(["go", "build", "-o", str(DRIVER), "./conformance/driver"], cwd=e2e.RAIZ / "monitor-go-sdk",
                   check=True)
    e2e.esperar(lambda: e2e.central(hosts["principal"])["estatisticas"] >= 1, 90, "a primeira estatística chega")
    ok(f"pronto. Dashboard: {DASHBOARD}  (entrar com {ADMIN[0]} / {ADMIN[1]})")
    painel(hosts["principal"])


# --------------------------------------------------------------------------- os atos

def ato1(hosts: dict[str, int], interativo: bool) -> None:
    titulo(1, "O sistema a correr", "1 min", "Arquitetura final (D20, ADR-0019): agente store-and-forward + central em camadas")
    diz("Seis contentores: PostgreSQL, central, nginx com TLS na ingestão gRPC, o agente do host e a aplicação.")
    mostra("docker compose ps")
    print(e2e.compose("ps", "--format", "table {{.Service}}\t{{.Status}}"))
    diz(f"O dashboard está em {DASHBOARD}. Mostrar a página Hosts: o host-demo está online e a enviar estatísticas.")
    painel(hosts["principal"])
    pausa(interativo)


def ato2(hosts: dict[str, int], interativo: bool) -> None:
    titulo(2, "Uma aplicação regista erros", "1,5 min",
           "SDK v0.3.2 → API local do agente (gRPC, socket Unix, ADR-0026) → buffer → central (gRPC/TLS, ADR-0003)")
    host = hosts["principal"]
    antes = e2e.central(host)["logs"]
    diz("O hello-world usa o SDK: Open, 5 cópias de cada nível (INFO … PANIC) e Close. Não sabe nada do central.")
    mostra("docker compose run hello-world -scenario logs -count 5")
    inicio = time.monotonic()
    e2e.gerar_logs("hello-world", 25)
    e2e.esperar(lambda: e2e.central(host)["logs"] - antes >= 25, 60, "os 25 logs chegam ao central")
    ok(f"25 logs no central {time.monotonic() - inicio:.1f} s depois (o agente envia a cada 2 s na demo, 10 s por omissão)")
    painel(host, "Depois do caminho feliz")
    diz(f"Mostrar {DASHBOARD}/errors (filtrar por hello-world) e /alerts: o PANIC simulado abriu o incidente "
        "da regra 'Erro crítico ou pior' (avaliada a cada 15 s).")
    pausa(interativo)


def ato3(hosts: dict[str, int], interativo: bool) -> None:
    titulo(3, "AV1 · o central morre e nada se perde", "3 min",
           "Store-and-forward (ADR-0020), recibos de deduplicação, retry com backoff; cenário AV1 (H,H)")
    host = hosts["principal"]
    diz("Mato o central sem aviso (SIGKILL). O balanceador fica de pé: o agente recebe UNAVAILABLE.")
    mostra("docker compose kill backend")
    e2e.compose("kill", "backend")
    diz("A aplicação continua a registar: 50 logs com o central morto.")
    mostra("docker compose run hello-world -count 10")
    e2e.gerar_logs("hello-world", 50)
    painel(host, "Com o central em baixo: os logs esperam no buffer do host")
    mostra("docker compose logs remote | tail")
    for linha in e2e.compose("logs", "--no-color", "--tail", "4", "remote").splitlines():
        print(f"{D}  {linha[:150]}{FIM}")
    pausa(interativo, "Enter para voltar a arrancar o central")
    mostra("docker compose up -d backend")
    e2e.compose("up", "-d", "--wait", "--no-recreate", "backend")
    inicio = time.monotonic()
    e2e.esperar(lambda: e2e.buffer("remote")["logs_pendentes"] == 0, 300, "o remote entrega o que acumulou")
    ok(f"buffer vazio {time.monotonic() - inicio:.1f} s depois do regresso (o backoff do agente decide quando tenta)")
    r = integridade(host)
    painel(host, "Depois do regresso")
    print(f"{B}  Integridade, registo a registo:{FIM} entregues pelo agente {r['entregues']}, no central {r['no_central']}, "
          f"{VERDE if r['perdidos'] == 0 else VERM}perdidos {r['perdidos']}{FIM}, "
          f"{VERDE if r['duplicados'] == 0 else VERM}duplicados {r['duplicados']}{FIM}, "
          f"sem origem no buffer {r['sem_origem']}")
    diz("No relatório o mesmo teste corre com 1 h de falha, no GitHub: 0 perdidos, 0 duplicados (Tabela AV1).")
    pausa(interativo)


def ato4(hosts: dict[str, int], interativo: bool) -> None:
    titulo(4, "AV5 · uma aplicação morre sem o dizer", "3 min",
           "ADR-0024: crash output do runtime + lease por instância; o agente decide, no próprio host")
    host = hosts["principal"]
    antes = e2e.eventos_de_morte(host)
    diz("1) Um panic numa goroutine, que ninguém recupera: o processo morre sem chamar o SDK.")
    mostra("docker compose run hello-world -scenario crash")
    inicio = time.monotonic()
    e2e.compose("run", "--rm", "--no-deps", "hello-world", "-scenario", "crash", verificar=False)
    e2e.esperar(lambda: len(e2e.eventos_de_morte(host)["app_crash"]) > len(antes["app_crash"]), 90, "app_crash")
    ok(f"PANIC app_crash no central em {time.monotonic() - inicio:.1f} s (limite de AV5: 60 s)")
    mensagem, pilha = e2e.psql(f"""SELECT message, substr(stack_trace, 1, 240) FROM error_logs WHERE host_id={host}
 AND metadata->>'kind'='app_crash' ORDER BY id DESC LIMIT 1""")[0]
    print(f"  {B}mensagem:{FIM} {mensagem}\n  {B}stack trace:{FIM} {D}{pilha.replace(chr(10), ' ⏎ ')[:220]}…{FIM}")
    pausa(interativo, "Enter para o SIGKILL")
    diz("2) Um SIGKILL: não há crash output. O agente não vê o PID (outro contentor), só o lease: 3 × 10 s sem renovar.")
    mostra("docker compose run hello-world -scenario kill")
    inicio = time.monotonic()
    e2e.compose("run", "--rm", "--no-deps", "hello-world", "-scenario", "kill", verificar=False)
    diz("Enquanto esperamos (~35 s): com o PID visível, no mesmo host, deteta-se em ~1 s (bateria de conformidade, C11).")
    e2e.esperar(lambda: len(e2e.eventos_de_morte(host)["app_lost"]) > len(antes["app_lost"]), 120, "app_lost")
    ok(f"CRITICAL app_lost no central em {time.monotonic() - inicio:.1f} s")
    painel(host, "Depois das duas mortes")
    diz("As execuções que terminaram com Close (atos 2 e 3) não geraram eventos: 'stopped' no buffer.")
    pausa(interativo)


def ato5(hosts: dict[str, int], interativo: bool) -> None:
    titulo(5, "SE1 · uma chave revogada não entra", "1,5 min",
           "Chave de 256 bits por host, guardada como digest HMAC (ADR-0023); pausa e probe (D16, ADR-0011)")
    chave = e2e.CHAVES.revogada
    diz("Um segundo agente arranca com a chave antiga de um host cuja chave foi regenerada.")
    e2e.compose("--profile", "se1", "rm", "-sf", "remote-intruso", chave_intruso=chave)
    subprocess.run(["docker", "volume", "rm", "-f", "monitor-demo_buffer-intruso"], capture_output=True)
    mostra("docker compose up -d remote-intruso   (com a chave revogada)")
    e2e.compose("--profile", "se1", "up", "-d", "remote-intruso", chave_intruso=chave)
    e2e.esperar(lambda: e2e.buffer("remote-intruso") is not None, 60, "o remote-intruso inicializa o buffer")
    e2e.gerar_logs("hello-world-intruso", 10)
    mensagem = "delivery paused: central returned Unauthenticated"
    t = e2e.esperar(lambda: mensagem in e2e.compose("logs", "--no-color", "remote-intruso", chave_intruso=chave), 60,
                    "a pausa por UNAUTHENTICATED", intervalo=0.5)
    ok(f"o agente pausou em {t:.1f} s: «{mensagem}»")
    outros = e2e.psql(f"SELECT COUNT(*) FROM error_logs WHERE host_id<>{hosts['principal']}")[0][0]
    b = e2e.buffer("remote-intruso")
    print(f"  linhas no central de outros hosts: {VERDE}{outros}{FIM}; no buffer do intruso: {b['logs']} logs, "
          f"{b['logs_pendentes']} pendentes, 0 em quarentena (esperam por uma chave corrigida e um SIGHUP)")
    e2e.compose("stop", "remote-intruso", chave_intruso=chave)
    pausa(interativo)


def ato6(hosts: dict[str, int], interativo: bool) -> None:
    titulo(6, "MN1 · uma perda deixa de ser silenciosa (opcional)", "1,5 min",
           "Quarentena (Ignore Faulty Behavior) reportada ao central com as estatísticas (D17, ADR-0010)")
    host = hosts["principal"]
    diz("Com o central em baixo, a aplicação regista 5 logs; corrompo um no buffer (metadados que já não são JSON).")
    e2e.compose("kill", "backend")
    e2e.gerar_logs("hello-world", 5)
    e2e.compose("stop", "remote")
    mostra("sqlite3 buffer.db \"UPDATE error_logs SET metadata='not JSON' WHERE id=(SELECT MAX(id) …)\"")
    e2e.sqlite("remote", "UPDATE error_logs SET metadata='not JSON' WHERE id=(SELECT MAX(id) FROM error_logs)",
               a_correr=False)
    e2e.compose("up", "-d", "--wait", "--no-recreate", "backend")
    e2e.compose("up", "-d", "remote")
    antes = e2e.central(host)["quarentena"]
    t = e2e.esperar(lambda: e2e.central(host)["quarentena"] > antes, 90, "o central vê a quarentena")
    ok(f"o central viu o registo em quarentena {t:.1f} s depois (≤ 1 ciclo de estatísticas); os outros 4 chegaram")
    painel(host, "Depois da quarentena")
    diz("Uma regra buffer_quarantined > 0 alertaria: foi a métrica nova de MO1, feita em 3 ficheiros Go.")
    pausa(interativo)


def ato7(hosts: dict[str, int], interativo: bool) -> None:
    titulo(7, "IO2 · um SDK noutra linguagem prova-se contra o agente real", "1 min",
           "Contrato monitor.agent.v1 + bateria de conformidade independente da linguagem (13 regras, ADR-0026)")
    diz("A bateria conduz o SDK por um driver JSON contra um remote real, novo em cada regra. Corro duas:")
    diz("C6 (o remote reinicia: a fila é entregue uma vez, pela ordem) e C10 (um panic é reportado como app_crash).")
    comando = [str(e2e.RAIZ / "monitor-platform/conformance/conformar.py"), "--driver", str(DRIVER),
               "--regra", "C6", "--regra", "C10"]
    mostra("conformance/conformar.py --driver driver-go --regra C6 --regra C10")
    subprocess.run(comando, check=False)
    diz("As 13 regras correm todas as noites no GitHub, numa matriz com uma linha por SDK.")
    pausa(interativo, "Enter para terminar")


ATOS = [ato1, ato2, ato3, ato4, ato5, ato6, ato7]


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)  # a saída dos subprocessos aparece pela ordem certa
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("comando", nargs="?", default="demo", choices=["demo", "preparar", "ato", "estado", "desligar"])
    ap.add_argument("numero", nargs="?", type=int, help="o ato, com o comando ato (1 a 7)")
    ap.add_argument("--sem-pausas", action="store_true", help="não esperar pelo Enter (ensaio)")
    ap.add_argument("--sem-opcional", action="store_true", help="saltar o ato 6 (caminho curto)")
    args = ap.parse_args()
    try:
        if args.comando == "preparar":
            preparar()
            return
        if args.comando == "desligar":
            e2e.CHAVES = CHAVES_VAZIAS
            e2e.compose("--profile", "aplicacao", "--profile", "se1", "down", "-v", "--remove-orphans", verificar=False)
            SESSAO.unlink(missing_ok=True)
            ok("contentores e volumes da demo apagados")
            return
        hosts = carregar()
        if args.comando == "estado":
            painel(hosts["principal"])
        elif args.comando == "ato":
            if not args.numero or not 1 <= args.numero <= len(ATOS):
                ap.error("indique o ato: 1 a 7")
            ATOS[args.numero - 1](hosts, not args.sem_pausas)
        else:
            for n, ato in enumerate(ATOS, 1):
                if n == 6 and args.sem_opcional:
                    continue
                ato(hosts, not args.sem_pausas)
            ok("fim da demo")
    except e2e.Falha as erro:
        sys.exit(f"{VERM}✘ {erro}{FIM}  (ver: docker compose -p monitor-demo logs)")
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
