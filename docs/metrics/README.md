# Medições

Resultados de cada medição, uma pasta por iteração do processo (relatório, secção do processo). As medições
que o relatório usa estão em `iter-6/` (cenários pontuais e E2E), `iter-7/` (carga, com as repetições) e
`iter-8/` (métricas de código); as pastas anteriores são as medições dos ciclos que motivaram as decisões, citadas
nos ADR.

```sh
scripts/medir.py iter-8                  # métricas de código
scripts/medir.py iter-8 --so-tabelas     # só regenera aval-codigo.tex a partir do resumo.csv
cd report && make dados ITER=iter-8 && make
```

Requer `go`, `golangci-lint`, `govulncheck` (versões do CI) e `docker` (PostgreSQL temporário para os
testes de integração do central; `--sem-integracao` para saltar). Demora ~40 s.

| Ficheiro | Conteúdo |
|---|---|
| `<iter>/resumo.csv` | uma linha por (repositório, métrica): a fonte das tabelas |
| `<iter>/ambiente.txt` | commits medidos, versões das ferramentas, CPU |
| `<iter>/dados/*.csv` | dados brutos: issues do lint, métricas por função, acoplamento, cobertura por pacote, vulnerabilidades |
| `<iter>/<iter>-*.tex` | tabelas de detalhe (lint por linter, cobertura por pacote, complexidade, acoplamento) |
| `<iter>/aval-*.tex` | as tabelas do relatório, que o `make dados` copia para `report/gerado/` (`aval-codigo.tex` do `medir.py`; `aval-sc*.tex` do `loadtest/tabelas.py`) |

O govulncheck corre com a versão de Go do `go.mod`, a mesma que o CI instala (`GOTOOLCHAIN`).
