# Imagem do monitor-hello-world (aplicação com o SDK) para os testes ponta a ponta
# (ADR-0012). Contexto: o repositório monitor-hello-world; o SDK é a versão publicada
# que o go.mod fixa, como numa aplicação real. Desde o ADR-0026 o SDK fala com o remote
# por gRPC e já não usa SQLite: compila sem CGO.
ARG GO_IMAGE=golang:1.27.4-alpine
FROM ${GO_IMAGE} AS build
ENV CGO_ENABLED=0 GOWORK=off
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN go build -trimpath -o /out/hello-world .

FROM alpine:3.23
COPY --from=build /out/hello-world /app/hello-world
# O volume partilhado herda o dono desta pasta se for montado aqui primeiro.
RUN mkdir /data && chown 65532:65532 /data
# Mesmo utilizador que o remote: o socket da API do agente (0660) e a pasta do crash output
# são do remote.
USER 65532:65532
# O socket da API do agente fica no volume partilhado com o remote (AGENT_SOCKET).
ENTRYPOINT ["/app/hello-world", "-socket", "/data/agent.sock"]
