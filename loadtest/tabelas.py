#!/usr/bin/env python3
"""Gera as tabelas LaTeX dos testes de carga do relatório a partir de docs/metrics/<iteração>/carga/*.json.

Uso:  loadtest/tabelas.py <iteração> [--repeticoes <iteração>,...]

Escreve em docs/metrics/<iteração>/ as tabelas do capítulo de avaliação: aval-sc1.tex (regime normal e
sensibilidade ao perfil de logs), aval-sc2.tex, aval-sc3.tex e aval-sc4.tex. O relatório inclui-as com
\\gerado, depois de "make dados ITER=<iteração>" em report/.
Com --repeticoes, cada valor passa a ser o mínimo--máximo da iteração e das repetições (cada repetição é uma
pasta com carga/*.json, das mesmas medições); os que não variam ficam como estão.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

METRICAS = Path(__file__).resolve().parent.parent / "docs" / "metrics"


def carregar(iteracao: str, medicao: str) -> dict | None:
    caminho = METRICAS / iteracao / "carga" / f"{medicao}.json"
    return json.loads(caminho.read_text()) if caminho.exists() else None


def valor(m: dict | None, *chaves):
    for chave in chaves:
        if m is None:
            return None
        m = m.get(chave) if isinstance(m, dict) else None
    return m


def num(x, casas: int = 0, unidade: str = "") -> str:
    if x is None:
        return "---"
    texto = f"{x:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", "\\,")
    return f"{texto}{unidade}"


def p95_servidor(m: dict | None) -> str:
    v = valor(m, "servidor", "ingestao_p95_ms")
    # 10 s é o último limite do histograma (ADR-0004): acima disso só se sabe que é "pelo menos".
    return "$\\ge$ 10~s" if v is not None and v >= 10000 else num(v, 0, "~ms")


def duracao(ms_valor) -> str:
    """Em milissegundos abaixo de 1 s, em segundos acima: 6 ms em vez de "0,01 s"."""
    if ms_valor is None:
        return "---"
    return num(ms_valor, 0, "~ms") if ms_valor < 1000 else num(ms_valor / 1000, 2, "~s")


def cumpre(ok) -> str:
    return "---" if ok is None else ("\\Sim" if ok else "\\Nao")


def nao_ok_pct(m: dict | None) -> float | None:
    codigos = valor(m, "servidor", "pedidos_por_codigo")
    if not codigos:
        return None
    total = sum(codigos.values())
    return 100 * sum(v for c, v in codigos.items() if c != "OK") / total if total else None


def pct_codigo(m: dict | None, codigo: int) -> float | None:
    """Percentagem de tentativas de envio que receberam o código gRPC indicado (contagem do k6)."""
    total = valor(m, "agente", "grpc_req_duration{ingestao:sim}", "count")
    if not total:
        return None
    return 100 * (valor(m, "agente", f"respostas_nao_ok{{codigo:{codigo}}}", "count") or 0) / total


def pct_outros(m: dict | None) -> float | None:
    """Percentagem de tentativas com erro que não seja rejeição por sobrecarga (código 8)."""
    total = valor(m, "agente", "grpc_req_duration{ingestao:sim}", "count")
    if not total:
        return None
    nao_ok = valor(m, "agente", "respostas_nao_ok", "count") or 0
    rejeicoes = valor(m, "agente", "respostas_nao_ok{codigo:8}", "count") or 0
    return 100 * (nao_ok - rejeicoes) / total


def integridade(m: dict | None) -> tuple[float | None, float | None, float | None]:
    confirmados = valor(m, "agente", "registos_confirmados", "count")
    bd = valor(m, "base_de_dados")
    gravados = None if bd is None else bd["stats"] + bd["erros"]
    return confirmados, gravados, None if bd is None else bd["duplicados"]


# Um número de uma célula: "1\\,000", "0,7", "$-$733\\,603".
NUMERO = re.compile(r"(?:\$-\$)?\d+(?:\\,\d{3})*(?:,\d+)?")


def _valor_numero(texto: str) -> float:
    negativo = texto.startswith("$-$")
    v = float(texto.removeprefix("$-$").replace("\\,", "").replace(",", "."))
    return -v if negativo else v


def intervalo(celulas: list[str]) -> str:
    """A mesma célula de várias execuções: cada número que varia passa a mínimo--máximo."""
    if len(set(celulas)) == 1:
        return celulas[0]
    moldes = {NUMERO.sub("#", c) for c in celulas}
    if len(moldes) > 1:
        raise SystemExit(f"células sem a mesma forma nas repetições: {celulas}")
    numeros = list(zip(*(NUMERO.findall(c) for c in celulas)))
    partes = []
    for tokens in numeros:
        menor, maior = min(tokens, key=_valor_numero), max(tokens, key=_valor_numero)
        if menor == maior:
            partes.append(menor)
        elif _valor_numero(maior) < 0:  # "$-$732\\,410--734\\,166": o sinal uma vez, por valor absoluto
            partes.append(f"{maior}--{menor.removeprefix('$-$')}")
        else:
            partes.append(f"{menor}--{maior}")
    pedacos = NUMERO.split(celulas[0])
    return "".join(p + (partes[i] if i < len(partes) else "") for i, p in enumerate(pedacos))


def juntar(execucoes: list[list]) -> list[list[str]]:
    """As mesmas linhas de várias execuções, juntas célula a célula."""
    return [[intervalo(list(cs)) for cs in zip(*linhas)] for linhas in zip(*execucoes)]


def tabela(rotulo: str, legenda: str, colunas: str, cabecalho: list[str], linhas: list[list[str]],
           nota: str = "", larga: bool = False) -> str:
    corpo = "\n".join("    " + " & ".join(l) + " \\\\" for l in linhas)
    nota_tex = f"\n  \\par\\smallskip\\footnotesize {nota}" if nota else ""
    ambiente = ("tabularx}{\\linewidth}" if larga else "tabular}") + "{" + colunas + "}"
    fim = "tabularx" if larga else "tabular"
    return f"""\\begin{{table}}[htbp]
  \\centering\\small
  \\caption{{{legenda}}}
  \\label{{{rotulo}}}
  \\begin{{{ambiente}
    \\toprule
    {" & ".join(cabecalho)} \\\\
    \\midrule
{corpo}
    \\bottomrule
  \\end{{{fim}}}{nota_tex}
\\end{{table}}
"""


def coluna(medidas: list[dict], f) -> str:
    """Uma célula a partir de várias execuções da mesma medição: mínimo--máximo do que varia."""
    return intervalo([f(m) for m in medidas])


def sc1(normal: list[dict], x2: list[dict] | None, x5: list[dict] | None, nota_rep: str) -> str:
    """SC1 em regime normal e a sensibilidade ao perfil de logs (×2, ×5), lado a lado."""
    colunas = [normal, x2, x5]

    def linha(nome: str, alvo: str, f, so_normal: bool = False) -> list[str]:
        return [nome, alvo] + [coluna(c, f) if c and (i == 0 or not so_normal) else "---"
                               for i, c in enumerate(colunas)]

    def por_segundo(m):
        c, s = valor(m, "agente", "registos_confirmados", "count"), valor(m, "agente", "duracao_s")
        return num(None if not c or not s else c / s, 0)

    linhas = [
        linha("p95 da ingestão (agente)", "$<$ 300~ms",
              lambda m: num(valor(m, "agente", "grpc_req_duration{ingestao:sim}", "p(95)"), 0, "~ms")),
        linha("CPU do central, média", "$<$ 70\\,\\%", lambda m: num(valor(m, "servidor", "cpu_media_pct"), 0, "\\,\\%")),
        linha("Atraso p95 (exceto rajada)", "$<$ 5~s",
              lambda m: duracao(valor(m, "agente", "atraso_central{vizinho:sim}", "p(95)"))),
        linha("Pedidos não OK", "0\\,\\%", lambda m: num(nao_ok_pct(m), 2, "\\,\\%")),
        linha("Registos confirmados por segundo", "---", por_segundo, so_normal=True),
        linha("Duplicados na base de dados", "0", lambda m: num(valor(m, "base_de_dados", "duplicados"))),
    ]
    return tabela("tab:aval-sc1", "\\cen{SC1}: 1\\,000 \\emph{hosts} em regime normal, e com 2 e 5 vezes mais logs",
                  "lrrrr", ["Medida", "Alvo", "Normal", "×2", "×5"], linhas,
                  nota_rep + "Atraso: do primeiro envio de um lote à confirmação, com as novas tentativas.")


def sc2(medidas: list[dict], nota_rep: str) -> str:
    def hosts(m):
        h, c = valor(m, "hosts"), valor(m, "agente", "tempo_recuperacao", "count")
        return "---" if h is None else f"{num(c or 0)} de {num(h)}"

    def backlog(m):
        e = valor(m, "agente", "backlog_total", "count")
        return "---" if e is None else f"{num(valor(m, 'agente', 'registos_confirmados', 'count'))} de {num(e)}"

    def absorvido(m):
        # Só há tempo de absorção se todos os hosts entregaram o backlog dentro do tempo máximo.
        if valor(m, "agente", "tempo_recuperacao", "count") != valor(m, "hosts"):
            return "não absorvido"
        t = valor(m, "agente", "tempo_recuperacao", "max")
        return num(t / 1000, 0, "~s") if t < 60000 else num(t / 60000, 1, "~min")

    def dashboard(m):
        # p95 do dashboard só na janela da recuperação (Prometheus), não diluído pelos minutos de calma.
        d = valor(m, "dashboard_p95_ms_durante_recuperacao")
        return "$\\ge$ 10~s" if d is not None and d >= 10000 else duracao(d)

    def integridade_txt(m):
        confirmados, gravados, _ = integridade(m)
        return "---" if gravados is None else f"{num(confirmados)} / {num(gravados)}"

    linhas = [
        ["\\emph{Hosts} que entregaram todo o \\emph{backlog}", "todos", coluna(medidas, hosts)],
        ["Registos do \\emph{backlog} entregues", "todos", coluna(medidas, backlog)],
        ["\\emph{Backlog} absorvido", "$\\le$ 15~min", coluna(medidas, absorvido)],
        ["p95 do \\emph{dashboard} durante a recuperação", "$<$ 1~s", coluna(medidas, dashboard)],
        ["Recusas por sobrecarga (repetidas pelo agente)", "---", coluna(medidas, lambda m: num(pct_codigo(m, 8), 1, "\\,\\%"))],
        ["\\emph{Timeouts} e outros erros", "---", coluna(medidas, lambda m: num(pct_outros(m), 1, "\\,\\%"))],
        ["Esperas por uma ligação à base de dados", "---",
         coluna(medidas, lambda m: num(valor(m, "servidor", "esperas_por_ligacao")))],
        ["Confirmados ao agente / gravados", "iguais", coluna(medidas, integridade_txt)],
        ["Duplicados na base de dados", "0", coluna(medidas, lambda m: num(valor(m, "base_de_dados", "duplicados")))],
    ]
    return tabela("tab:aval-sc2", "\\cen{SC2}: recuperação depois de 1~h com o central em baixo", "lrr",
                  ["Medida", "Alvo", "Medido"], linhas, nota_rep.strip())


def sc3(escala: list[tuple[int, list[dict]]], nota_rep: str) -> str:
    """SC3: a mesma carga de capacidade com 1, 2 e 3 instâncias atrás do nginx."""
    alvo = {2: "$\\ge$ 1,8×", 3: "$\\ge$ 2,5×"}
    base = dict(escala).get(1)

    def fator(n, i, m):
        if n == 1:
            return "1×"
        b = valor(base[i], "agente", "registos_confirmados", "count") if base else None
        c = valor(m, "agente", "registos_confirmados", "count")
        return "---" if not b or c is None else num(c / b, 2, "×")

    def jobs_ok(m):
        j = valor(m, "servidor", "jobs") or {}
        lideres, executores = j.get("lideres_max", {}), j.get("instancias_que_executaram", {})
        return cumpre(bool(lideres) and all(v == 1 for v in list(lideres.values()) + list(executores.values())))

    def col(f):
        return [coluna(ms, lambda m, n=n: f(n, m)) for n, ms in escala]

    debito = []
    for n, ms in escala:
        celula = intervalo([fator(n, i, m) for i, m in enumerate(ms)])
        debito.append(celula if n == 1 else f"{celula} ({alvo[n]})")
    linhas = [
        ["Débito face a 1 instância (alvo)"] + debito,
        ["Débito no minuto de pico (registos/s)"] + col(lambda n, m: num(valor(m, "servidor", "registos_por_s_max_1m"))),
        ["p95 da ingestão (servidor)"] + col(lambda n, m: p95_servidor(m)),
        ["Recusas por sobrecarga"] + col(lambda n, m: num(pct_codigo(m, 8), 1, "\\,\\%")),
        ["Ligações à base de dados em uso, máx. (soma)"] + col(
            lambda n, m: f"{num(valor(m, 'servidor', 'ligacoes_bd_max'))} de {num(valor(m, 'servidor', 'ligacoes_bd_limite'))}"),
        ["CPU de cada instância, média"] + col(
            lambda n, m: num((valor(m, "cpu_contentores", "central", "media_pct") or 0) / n, 0, "\\,\\%")),
        ["CPU do PostgreSQL, média / máx."] + col(
            lambda n, m: f"{num(valor(m, 'cpu_contentores', 'postgres', 'media_pct'))} / "
                         f"{num(valor(m, 'cpu_contentores', 'postgres', 'max_pct'), 0, chr(92) + ',' + chr(92) + '%')}"),
        ["p95 do \\emph{dashboard}"] + col(lambda n, m: duracao(valor(m, "servidor", "dashboard_p95_ms"))),
        ["Cada \\emph{job} numa só instância"] + col(lambda n, m: jobs_ok(m)),
        ["Duplicados na base de dados"] + col(lambda n, m: num(valor(m, "base_de_dados", "duplicados"))),
    ]
    nota = ("Carga: 1\\,000 \\emph{hosts} a enviar lotes de 100 erros sem pausa, através do nginx, durante 5~min. "
            "CPU em percentagem do limite de 2 vCPU de cada contentor. " + nota_rep)
    return tabela("tab:aval-sc3", "\\cen{SC3}: a mesma carga com 1, 2 e 3 instâncias do central",
                  ">{\\raggedright\\arraybackslash}X" + "r" * len(escala), ["Medida"] + [f"{n} inst." for n, _ in escala],
                  linhas, nota.strip(), larga=True)


# SC4: as consultas do dashboard do cenário dashboard-30d (k6/ingestao.js, CONSULTAS_30D).
CONSULTAS_SC4 = [("summary", "resumo (\\texttt{/summary})"), ("pagina_dashboard", "página do \\emph{dashboard}"),
                 ("metricas_24h", "métricas de 24~h"), ("metricas_1m", "métricas de 1 mês"),
                 ("erros", "erros (\\texttt{/errors})"), ("erros_host", "erros de um \\emph{host}"),
                 ("hosts", "\\emph{hosts} (\\texttt{/hosts})")]


def sc4(medidas: list[dict], execucoes: int) -> str:
    """SC4: 31 dias de histórico, as duas fases com a retenção ativa, todas as execuções numa coluna."""
    def retencao(m):
        r = valor(m, "servidor", "retencao") or {}
        if not r.get("execucoes"):
            return "---"
        return f"{num(r['duracao_media_s'], 1, '~s')} / {num(r.get('duracao_p95_s'), 1, '~s')}"

    expirados = [-(valor(m, "estado_bd", "removidos_por_hora") or 0) for m in medidas]
    mais, menos = max(expirados), min(expirados)

    def negativo(v):
        return num(v).replace("-", "$-$")

    linhas = [[f"p95: {rotulo}", "$<$ 1~s",
               coluna(medidas, lambda m, n=nome: duracao(valor(m, "agente", f"http_req_duration{{consulta:{n}}}", "p(95)")))]
              for nome, rotulo in CONSULTAS_SC4]
    linhas += [
        ["p95 da ingestão (agente)", "$<$ 300~ms",
         coluna(medidas, lambda m: duracao(valor(m, "agente", "grpc_req_duration{ingestao:sim}", "p(95)")))],
        ["Recusas por sobrecarga", "---", coluna(medidas, lambda m: num(pct_codigo(m, 8), 0, "\\,\\%"))],
        ["Retenção: duração média / p95", "---", coluna(medidas, retencao)],
        ["Expirados: variação por hora", "$\\le$ 0",
         negativo(mais) if mais == menos else f"{negativo(mais)} a {negativo(menos)}"],
        ["Lotes perdidos / duplicados", "0 / 0", coluna(
            medidas, lambda m: f"{num(valor(m, 'agente', 'lotes_perdidos', 'passes'))} / {num(valor(m, 'base_de_dados', 'duplicados'))}")],
    ]
    nota = "Duas fases de 10~min com a retenção ativa" + (f"; mínimo--máximo de {execucoes} execuções." if execucoes > 1 else ".")
    return tabela("tab:aval-sc4", "\\cen{SC4}: \\emph{dashboard}, ingestão e retenção com 30 dias de dados", "lrr",
                  ["Medida", "Alvo", "Medido"], linhas, nota)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iteracao")
    ap.add_argument("--repeticoes", type=lambda v: v.split(","), default=[])
    a = ap.parse_args()
    destino = METRICAS / a.iteracao
    execucoes = [a.iteracao] + a.repeticoes
    nota_rep = f"Mínimo--máximo de {len(execucoes)} execuções. " if a.repeticoes else ""

    def todas(medicao: str) -> list[dict] | None:
        """A medição em cada execução; None se faltar na iteração."""
        medidas = [carregar(it, medicao) for it in execucoes]
        if medidas[0] is None:
            return None
        if None in medidas:
            raise SystemExit(f"{medicao}: falta em {execucoes[medidas.index(None)]}")
        return medidas

    escritas = []
    if (normal := todas("nominal")) is not None:
        (destino / "aval-sc1.tex").write_text(sc1(normal, todas("nominal-x2"), todas("nominal-x5"), nota_rep))
        escritas.append("aval-sc1")
    if (rec := todas("recovery-storm")) is not None:
        (destino / "aval-sc2.tex").write_text(sc2(rec, nota_rep))
        escritas.append("aval-sc2")
    escala = [(n, m) for n in (1, 2, 3) if (m := todas(f"capacidade-{n}")) is not None]
    if escala:
        (destino / "aval-sc3.tex").write_text(sc3(escala, nota_rep))
        escritas.append("aval-sc3")
    fases = [m for f in ("dashboard-30d", "dashboard-30d-retencao") if (ms := todas(f)) for m in ms]
    if fases:
        (destino / "aval-sc4.tex").write_text(sc4(fases, len(execucoes)))
        escritas.append("aval-sc4")
    print(f"{', '.join(escritas) or 'nenhuma tabela'} escritas em {destino}")


if __name__ == "__main__":
    main()
