#!/usr/bin/env python3
"""Bateria de conformidade dos SDKs do Monitor (ADR-0026, cenário IO2).

Conduz um SDK, de qualquer linguagem, através do seu driver (um programa que fala o protocolo JSON
descrito no README) contra um monitor-remote real, e verifica no buffer do remote o que lá ficou.
Cada regra corre num remote novo, numa pasta temporária; o remote não fala com nenhum central (o
endereço aponta para uma porta fechada), por isso os registos ficam pendentes no buffer, onde se
verificam.

Uso (a partir de qualquer pasta, com Go e Python 3):
    go build -o /tmp/driver-go ./monitor-go-sdk/conformance/driver
    monitor-platform/conformance/conformar.py --driver /tmp/driver-go
    monitor-platform/conformance/conformar.py --driver /tmp/driver-go --regra C6   # só uma regra

Sai com 0 se todas as regras passam, 1 se alguma falha e 2 se o remote não compilou ou não arrancou.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import queue
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent
RESULTADOS = AQUI / "resultados"
RESPOSTA_S = 20.0  # prazo de uma resposta do driver (um Close com o agente em baixo pode demorar)
PRAZO_S = 15.0     # prazo para uma condição no buffer


class Falha(Exception):
    """A regra não se cumpriu."""


def esperar(condicao, descricao: str, prazo: float = PRAZO_S):
    """Espera que condicao() devolva um valor verdadeiro e devolve-o. Nunca dorme às cegas."""
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        valor = condicao()
        if valor:
            return valor
        time.sleep(0.1)
    raise Falha(f"{descricao}: não aconteceu em {prazo:.0f} s")


def exigir(condicao: bool, descricao: str) -> None:
    if not condicao:
        raise Falha(descricao)


# --------------------------------------------------------------------------- remote

class Remote:
    """Um monitor-remote real com um buffer novo; pode parar e voltar a arrancar com o mesmo buffer."""

    def __init__(self, binario: Path, pasta: Path):
        self.binario, self.pasta = binario, pasta
        self.buffer, self.socket = pasta / "buffer.db", pasta / "agent.sock"
        self.proc: subprocess.Popen | None = None
        self.log = open(pasta / "remote.log", "ab")

    def arrancar(self) -> "Remote":
        env = {
            "PATH": os.environ.get("PATH", ""),
            # Uma porta fechada no loopback: o remote nunca entrega, os registos ficam no buffer.
            "CENTRAL_GRPC_URL": "http://127.0.0.1:9",
            "HOST_API_KEY": "conformidade",
            "SQLITE_PATH": str(self.buffer),
            "AGENT_SOCKET": str(self.socket),
            "APP_WATCH_INTERVAL": "1s",
            "ERROR_POST_INTERVAL": "30s",
            "STATS_POST_INTERVAL": "1h",
            "COLLECTION_INTERVAL": "1h",
            "SENT_RETENTION_DAYS": "0",
        }
        # cwd na pasta temporária: o remote lê um .env da pasta onde arranca, e ali não há nenhum.
        self.proc = subprocess.Popen([str(self.binario)], cwd=self.pasta, env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT)
        esperar(lambda: self.socket.exists() or self.proc.poll() is not None, "o remote abre o socket")
        if self.proc.poll() is not None:
            raise RuntimeError(f"o remote terminou ao arrancar (ver {self.pasta / 'remote.log'})")
        return self

    def parar(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None

    def consultar(self, sql: str, *args) -> list[tuple]:
        if not self.buffer.exists():
            return []
        # Uma ligação normal, que só lê: em modo WAL, uma ligação mode=ro pode não ver o WAL e ler o
        # ficheiro sem os registos mais recentes.
        ligacao = sqlite3.connect(self.buffer, timeout=5)
        try:
            return ligacao.execute(sql, args).fetchall()
        finally:
            ligacao.close()

    def logs(self) -> list[tuple]:
        """(nível, mensagem, stack trace, metadados, created_at, app, ambiente), pela ordem de chegada."""
        return self.consultar("""SELECT level, message, stack_trace, metadata, created_at, app_name, environment
 FROM error_logs ORDER BY id""")

    def instancias(self) -> list[tuple]:
        return self.consultar("""SELECT id, state, pid, sdk_name, sdk_version, lease_seconds, app_name, environment,
 last_beat_at FROM app_instances ORDER BY id""")

    def fechar(self) -> None:
        self.parar()
        self.log.close()


# --------------------------------------------------------------------------- driver

class Driver:
    """O SDK em teste, conduzido pelo protocolo do README: um comando JSON por linha, uma resposta por linha."""

    def __init__(self, comando: list[str], pasta: Path):
        self.erros = open(pasta / "driver.log", "ab")
        self.proc = subprocess.Popen(comando, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.erros,
                                     text=True, bufsize=1)
        self.respostas: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._ler, daemon=True).start()

    def _ler(self) -> None:
        for linha in self.proc.stdout:
            self.respostas.put(linha)

    @property
    def pid(self) -> int:
        return self.proc.pid

    def pedir(self, op: str, **campos) -> dict:
        self.proc.stdin.write(json.dumps({"op": op, **campos}) + "\n")
        self.proc.stdin.flush()
        try:
            resposta = json.loads(self.respostas.get(timeout=RESPOSTA_S))
        except queue.Empty:
            raise Falha(f"o driver não respondeu a {op} em {RESPOSTA_S:.0f} s") from None
        if resposta.get("kind") == "protocol":
            raise Falha(f"o driver não percebeu {op}: {resposta.get('error')}")
        return resposta

    def morrer(self, op: str) -> int:
        """Pede ao SDK que morra sem Close; devolve o código de saída."""
        self.proc.stdin.write(json.dumps({"op": op}) + "\n")
        self.proc.stdin.flush()
        try:
            return self.proc.wait(timeout=RESPOSTA_S)
        except subprocess.TimeoutExpired:
            raise Falha(f"o processo não morreu com {op}") from None

    def terminar(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.erros.close()


def ok(resposta: dict, descricao: str) -> dict:
    exigir(resposta.get("ok") is True, f"{descricao}: {resposta}")
    return resposta


def recusa(resposta: dict, tipo: str, descricao: str) -> None:
    exigir(resposta.get("ok") is False and resposta.get("kind") == tipo, f"{descricao}: esperava {tipo}, veio {resposta}")


# --------------------------------------------------------------------------- regras

@dataclass
class Contexto:
    remote: Remote
    driver: Driver
    sdk: dict = field(default_factory=dict)

    def abrir(self, registado: bool = True, **campos) -> None:
        """Open; com o remote a correr, a instância tem de ficar registada logo."""
        pedido = {"socket": str(self.remote.socket), "app": "conformidade", "environment": "teste", "lease_seconds": 2}
        ok(self.driver.pedir("open", **(pedido | campos)), "Open")
        if registado:
            exigir(len(self.remote.instancias()) == 1, "com o remote a correr, o Open regista a instância antes de voltar")


def c1_registo(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir(app="  conformidade  ")
    linha = esperar(lambda: c.remote.instancias(), "a instância é registada")[0]
    _, estado, pid, sdk, versao, lease, app, ambiente, _ = linha
    exigir(estado == "running", f"estado {estado}")
    exigir(pid == c.driver.pid, f"PID {pid}, o processo do SDK é {c.driver.pid}")
    exigir((sdk, versao) == (c.sdk["sdk"], c.sdk["version"]), f"SDK {sdk} {versao}, o driver diz {c.sdk}")
    exigir((lease, app, ambiente) == (2, "conformidade", "teste"), f"lease/app/ambiente: {lease} {app} {ambiente}")
    return {"pid": pid, "sdk": f"{sdk} {versao}"}


def c2_log(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    momento = "2026-11-19T10:30:00.123Z"
    ok(c.driver.pedir("log", level="warn", message="disco quase cheio", stack_trace="main:12",
                      metadata='{"disco":"/"}', created_at=momento), "Log com detalhes")
    ok(c.driver.pedir("log", level="ERROR", message="só a mensagem"), "Log simples")
    logs = c.remote.logs()
    exigir(len(logs) == 2, f"{len(logs)} registos no buffer, esperava 2")
    nivel, mensagem, stack, metadados, criado, app, ambiente = logs[0]
    exigir((nivel, mensagem, stack, json.loads(metadados)) == ("WARN", "disco quase cheio", "main:12", {"disco": "/"}),
           f"registo diferente do enviado: {logs[0]}")
    exigir(dt.datetime.fromisoformat(criado) == dt.datetime.fromisoformat(momento), f"created_at {criado}, enviado {momento}")
    exigir((app, ambiente) == ("conformidade", "teste"), "a aplicação e o ambiente vêm do Open")
    exigir(logs[1][2] is None and json.loads(logs[1][3]) == {}, f"sem detalhes: stack nulo e metadados {{}}: {logs[1]}")
    return {"registos": 2}


def c3_ordem(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    niveis = ["INFO", "WARN", "ERROR", "CRITICAL", "PANIC"]
    for i in range(30):
        ok(c.driver.pedir("log", level=niveis[i % 5], message=f"r{i}"), f"Log {i}")
    mensagens = [linha[1] for linha in c.remote.logs()]
    exigir(mensagens == [f"r{i}" for i in range(30)], f"ordem ou contagem errada: {mensagens}")
    return {"registos": 30}


def c4_invalido(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    futuro = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    for descricao, campos in [
        ("nível desconhecido", {"level": "DEBUG", "message": "x"}),
        ("mensagem vazia", {"level": "ERROR", "message": "   "}),
        ("mensagem acima de 16 KiB", {"level": "ERROR", "message": "x" * 16385}),
        ("stack trace acima de 64 KiB", {"level": "ERROR", "message": "x", "stack_trace": "s" * 65537}),
        ("metadados que não são JSON", {"level": "ERROR", "message": "x", "metadata": "{"}),
        ("momento no futuro", {"level": "ERROR", "message": "x", "created_at": futuro}),
        # Acima de MaxMessageBytes o gRPC não o leva: guardado na fila, bloquearia todos os seguintes.
        ("registo acima de 256 KiB", {"level": "PANIC", "message": "x", "stack_trace": "s" * (256 * 1024)}),
    ]:
        recusa(c.driver.pedir("log", **campos), "invalid_record", descricao)
    ok(c.driver.pedir("log", level="ERROR", message="x" * 16384, stack_trace="s" * 65536), "um registo nos limites")
    exigir(len(c.remote.logs()) == 1, "só o registo válido entra no buffer")
    return {"recusados": 7}


def c5_close(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    ok(c.driver.pedir("log", level="ERROR", message="antes do close"), "Log")
    ok(c.driver.pedir("close", timeout_ms=5000), "Close")
    recusa(c.driver.pedir("log", level="ERROR", message="depois"), "closed", "Log depois do Close")
    exigir(c.remote.instancias()[0][1] == "stopped", "a instância fica stopped")
    time.sleep(4)  # o remote verifica a cada 1 s e o lease é de 2 s: uma saída limpa não gera eventos
    exigir(len(c.remote.logs()) == 1, f"uma saída limpa não é reportada: {c.remote.logs()}")
    return {"estado": "stopped"}


def c6_remote_reinicia(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    ok(c.driver.pedir("log", level="ERROR", message="r0"), "Log com o remote vivo")
    c.remote.parar()
    momento = "2026-11-19T10:30:00Z"
    for i in range(1, 6):
        campos = {"created_at": momento} if i == 1 else {}
        ok(c.driver.pedir("log", level="ERROR", message=f"r{i}", **campos), f"Log {i} com o remote parado")
    estado = ok(c.driver.pedir("stats"), "Stats")
    exigir(estado.get("queued") == 5, f"5 registos em espera: {estado}")
    inicio = time.monotonic()
    c.remote.arrancar()
    esperar(lambda: len(c.remote.logs()) >= 6, "o SDK entrega a fila quando o remote volta")
    entrega = time.monotonic() - inicio
    time.sleep(1)  # um reenvio a mais apareceria aqui
    mensagens = [linha[1] for linha in c.remote.logs()]
    exigir(mensagens == [f"r{i}" for i in range(6)], f"cada registo uma vez, pela ordem: {mensagens}")
    criado = c.remote.logs()[1][4]
    exigir(dt.datetime.fromisoformat(criado) == dt.datetime.fromisoformat(momento), "o registo em espera mantém o seu momento")
    exigir(len(c.remote.instancias()) == 1, "o remote reinicia sem perder a instância")
    return {"entrega_s": round(entrega, 1)}


def c7_remote_em_baixo_no_arranque(c: Contexto) -> dict:
    c.abrir(registado=False)  # o remote ainda não arrancou: o Open não falha
    ok(c.driver.pedir("log", level="CRITICAL", message="cedo"), "Log sem remote")
    c.remote.arrancar()
    esperar(lambda: len(c.remote.logs()) == 1, "o SDK regista-se e entrega quando o remote arranca")
    exigir(c.remote.instancias()[0][1] == "running", "a instância fica registada")
    return {"registos": 1}


def c8_fila_cheia(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir(queue_limit=2)
    c.remote.parar()
    for nivel in ("INFO", "ERROR", "PANIC"):
        ok(c.driver.pedir("log", level=nivel, message=nivel), f"Log {nivel} com a fila a encher")
    recusa(c.driver.pedir("log", level="INFO", message="INFO tardio"), "queue_full", "um registo menos grave do que a fila")
    estado = ok(c.driver.pedir("stats"), "Stats")
    exigir((estado.get("queued"), estado.get("dropped")) == (2, 2), f"2 em espera e 2 descartados: {estado}")
    c.remote.arrancar()
    esperar(lambda: len(c.remote.logs()) == 2, "a fila é entregue")
    exigir([linha[1] for linha in c.remote.logs()] == ["ERROR", "PANIC"], "descarta-se primeiro o menos grave")
    return {"descartados": 2}


def c9_lease(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir(lease_seconds=1)
    time.sleep(4.5)  # mais de 3 leases: sem renovação, o remote dava-a como perdida
    instancia = c.remote.instancias()[0]
    exigir(instancia[1] == "running", f"a instância com o lease renovado continua running: {instancia}")
    batimento = dt.datetime.fromisoformat(instancia[8])
    atraso = (dt.datetime.now(dt.timezone.utc) - batimento).total_seconds()
    exigir(atraso < 2.5, f"última renovação há {atraso:.1f} s")
    return {"ultima_renovacao_s": round(atraso, 1)}


def c10_crash(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    codigo = c.driver.morrer("crash")
    exigir(codigo != 0, "o processo morreu com um erro não tratado")
    inicio = time.monotonic()
    evento = esperar(lambda: c.remote.consultar("""SELECT level, message, stack_trace FROM error_logs
 WHERE json_extract(metadata,'$.kind')='app_crash'"""), "o remote reporta o crash")[0]
    exigir(evento[0] == "PANIC" and evento[2], f"PANIC com o crash output: {evento[:2]}")
    exigir(c.remote.instancias()[0][1] == "crashed", "a instância fica crashed")
    return {"detecao_s": round(time.monotonic() - inicio, 1), "mensagem": evento[1][:80]}


def c11_saida_sem_close(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    c.driver.morrer("exit")
    inicio = time.monotonic()
    evento = esperar(lambda: c.remote.consultar("""SELECT level, json_extract(metadata,'$.reason') FROM error_logs
 WHERE json_extract(metadata,'$.kind')='app_lost'"""), "o remote reporta a instância perdida")[0]
    exigir(evento[0] == "CRITICAL", f"CRITICAL app_lost: {evento}")
    exigir(c.remote.instancias()[0][1] == "lost", "a instância fica lost")
    return {"detecao_s": round(time.monotonic() - inicio, 1), "razao": evento[1]}


def c12_close_entrega_a_fila(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    c.remote.parar()
    for i in range(3):
        ok(c.driver.pedir("log", level="ERROR", message=f"r{i}"), f"Log {i} com o remote parado")
    c.remote.arrancar()
    ok(c.driver.pedir("close", timeout_ms=15000), "Close logo a seguir ao remote voltar")
    exigir([linha[1] for linha in c.remote.logs()] == ["r0", "r1", "r2"], "o Close entrega a fila")
    exigir(c.remote.instancias()[0][1] == "stopped", "e termina a instância")
    return {"registos": 3}


def c13_remote_parado_muito_tempo(c: Contexto) -> dict:
    c.remote.arrancar()
    c.abrir()
    c.remote.parar()
    time.sleep(8)  # mais de 3 leases (2 s) sem ninguém que pudesse renovar
    c.remote.arrancar()
    time.sleep(5)  # o remote verifica a cada 1 s; o SDK tem de renovar antes de 3 leases
    perdidos = c.remote.consultar("SELECT COUNT(*) FROM error_logs WHERE json_extract(metadata,'$.kind')='app_lost'")[0][0]
    exigir(perdidos == 0, f"o tempo em que o remote esteve parado não conta para o lease: {perdidos} app_lost")
    exigir(c.remote.instancias()[0][1] == "running", "a instância continua running")
    return {"app_lost": 0}


REGRAS = {
    "C1": ("Open regista o processo: PID, SDK e versão, lease", c1_registo),
    "C2": ("Log grava o registo como foi enviado", c2_log),
    "C3": ("Os registos chegam todos, pela ordem", c3_ordem),
    "C4": ("O que o remote recusa chega à aplicação como registo inválido", c4_invalido),
    "C5": ("Close termina a instância e não gera eventos", c5_close),
    "C6": ("Com o remote a reiniciar, a fila é entregue uma vez, pela ordem", c6_remote_reinicia),
    "C7": ("Open não falha com o remote em baixo; regista-se quando ele arranca", c7_remote_em_baixo_no_arranque),
    "C8": ("Com a fila cheia, descarta-se primeiro o menos grave", c8_fila_cheia),
    "C9": ("O lease é renovado", c9_lease),
    "C10": ("Um erro não tratado é reportado como app_crash", c10_crash),
    "C11": ("Uma saída sem Close é reportada como app_lost", c11_saida_sem_close),
    "C12": ("Close entrega a fila antes de terminar", c12_close_entrega_a_fila),
    "C13": ("Um remote parado mais de 3 leases não reporta aplicações vivas", c13_remote_parado_muito_tempo),
}


# --------------------------------------------------------------------------- principal

def compilar_remote(pasta: Path, destino: Path) -> Path:
    binario = destino / "monitor-remote"
    proc = subprocess.run(["go", "build", "-o", str(binario), "./cmd/agent"], cwd=pasta, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"go build do remote falhou:\n{proc.stderr[-3000:]}")
    return binario


def correr(args) -> int:
    with tempfile.TemporaryDirectory(prefix="conformidade-") as tmp:
        tmp = Path(tmp)
        try:
            binario = Path(args.remote_bin) if args.remote_bin else compilar_remote(Path(args.remote), tmp)
        except RuntimeError as erro:
            print(erro, file=sys.stderr)
            return 2
        comando = shlex.split(args.driver)
        regras = args.regra or list(REGRAS)
        resultado = {"data": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "driver": args.driver,
                     "regras": []}
        codigo = 0
        for rid in regras:
            descricao, executar = REGRAS[rid]
            pasta = tmp / rid
            pasta.mkdir()
            remote, driver = Remote(binario, pasta), Driver(comando, pasta)
            linha = {"id": rid, "descricao": descricao, "passa": False}
            try:
                sdk = ok(driver.pedir("hello"), "hello")
                resultado.setdefault("sdk", f"{sdk.get('sdk')} {sdk.get('version')}")
                linha["medido"] = executar(Contexto(remote, driver, sdk))
                linha["passa"] = True
            except (Falha, RuntimeError, OSError, json.JSONDecodeError) as erro:
                linha["erro"] = str(erro)
                linha["remote_log"] = (pasta / "remote.log").read_text(errors="replace")[-2000:]
                codigo = 1
            finally:
                driver.terminar()
                remote.fechar()
            resultado["regras"].append(linha)
            estado = "PASSA" if linha["passa"] else "FALHA"
            print(f"{estado:5}  {rid:4} {descricao}  {json.dumps(linha.get('medido', {}), ensure_ascii=False)}"
                  + (f"\n       erro: {linha['erro']}" if "erro" in linha else ""), flush=True)
        resultado["passa"] = codigo == 0
        RESULTADOS.mkdir(exist_ok=True)
        nome = f"{resultado.get('sdk', 'sdk').replace(' ', '-')}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        (RESULTADOS / nome).write_text(json.dumps(resultado, ensure_ascii=False, indent=2) + "\n")
        print(f"{'todas as regras passam' if codigo == 0 else 'há regras que falham'}; resultado: "
              f"{(RESULTADOS / nome).relative_to(RAIZ)}")
        return codigo


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--driver", required=True, help="comando que arranca o driver do SDK (o próprio processo do SDK)")
    ap.add_argument("--remote", default=str(RAIZ / "monitor-remote"), help="repositório do monitor-remote a compilar")
    ap.add_argument("--remote-bin", help="binário do monitor-remote já compilado (em vez de --remote)")
    ap.add_argument("--regra", action="append", choices=list(REGRAS), help="correr só esta regra (repetível)")
    sys.exit(correr(ap.parse_args()))


if __name__ == "__main__":
    main()
