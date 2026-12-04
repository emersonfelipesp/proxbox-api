# Solucao de problemas

## Falta endpoint NetBox

Sintoma:

- Rotas que precisam de sessao NetBox falham com mensagem indicando que nao existe endpoint configurado.

Resolucao:

1. Crie o endpoint com `POST /netbox/endpoint`.
2. Valide com `GET /netbox/endpoint`.
3. Se o bootstrap foi pulado de forma intencional, confirme que `PROXBOX_SKIP_NETBOX_BOOTSTRAP` nao esta definido.

## Erros de autenticacao Proxmox

Sintoma:

- `400` com `Provide password or both token_name/token_value`.
- `400` com `token_name and token_value must be provided together`.

Resolucao:

- Forneca `password` ou o par completo `token_name` + `token_value`.
- Para o endpoint NetBox, lembre que token v1 usa apenas `token`, enquanto token v2 exige `token_key` e `token`.

## Falha no mount de rotas Proxmox geradas

Sintoma:

- Os logs de startup informam que as rotas Proxmox geradas nao puderam ser montadas.

Resolucao:

- Confirme que o snapshot gerado existe em `proxbox_api/generated/proxmox/latest/openapi.json`.
- Recrie o contrato Proxmox em tempo de execucao com `POST /proxmox/viewer/generate` se o snapshot estiver ausente.
- Se a aplicacao precisar falhar fechada, habilite `PROXBOX_STRICT_STARTUP`.

## Problemas de CORS

Sintoma:

- O browser bloqueia requests por politica de CORS.

Resolucao:

- Verifique o dominio do endpoint NetBox.
- Confirme que a origem do frontend esta na allowlist de CORS.
- Confirme que os requests usam o host e a porta esperados.

## Erros de certificado self-signed do NetBox

Sintoma:

- Os logs mostram `certificate verify failed` ao buscar `ProxboxPluginSettings` ou outros dados da API NetBox.

Resolucao:

- Em producao, instale um certificado confiavel para o runtime do proxbox-api.
- Em labs ou ambientes privados, defina `verify_ssl` como `false` no endpoint NetBox armazenado. Isso desabilita a verificacao de certificado para chamadas normais ao NetBox e tambem para buscas de plugin settings/runtime settings.

## Falhas de conexao com Proxmox

Sintoma:

- Excecoes de conexao durante a criacao da sessao.

Resolucao:

- Valide host, porta e credenciais do Proxmox.
- Confira o comportamento de `verify_ssl` e certificados.
- Confirme as permissoes do usuario ou token no Proxmox.
- Em deploys com multiplos endpoints, confirme os valores de target e `source` passados na requisicao.

## Etapa de sync falha com `Cannot resolve one exact NetBox ProxmoxEndpoint`

O backend nao conseguiu associar a sessao Proxmox a exatamente um
`ProxmoxEndpoint` do NetBox por host e porta. A etapa retorna HTTP 503 e nao
grava nada.

- **Endpoint com dominio e sem endereco IP, proxbox-api 0.0.29 ate
  0.0.33.post3:** essas versoes tratam o marcador `127.0.0.1`, que o plugin
  envia para um endereco IP vazio, como um host alternativo configurado, e
  recusam o endpoint. Atualize o proxbox-api. Nenhuma alteracao no endpoint e
  necessaria.
- **Endpoint com dominio e sem endereco IP, versoes posteriores:** o endpoint e
  resolvido somente quando a sessao autenticou pelo dominio. Se o dominio nao
  for alcancavel a partir do host do proxbox-api, a sessao alcanca `127.0.0.1`
  e e recusada. Corrija DNS, roteamento ou TLS do dominio. A linha de log
  `Proxmox connection using domain failed` do proxbox-api confirma esse caso.
- **Dominio e endereco IP definidos:** o endereco IP armazenado no proxbox-api
  deve ser igual ao endereco IP do endpoint do NetBox. Salve o endpoint do
  NetBox novamente, ou execute um sync, para enviar o endereco atual.
- **Endpoints duplicados:** dois endpoints ativos do NetBox com o mesmo host e a
  mesma porta sao ambiguos. Remova ou altere um deles.

## Endpoints de sync retornam dados parciais

Sintoma:

- Alguns objetos sincronizam enquanto outros falham.

Resolucao:

- Inspecione os logs da API com `GET /admin/logs`.
- Valide se os objetos obrigatorios do NetBox e os modelos do plugin existem.
- Refaca o sync usando o modo WebSocket para visibilidade ao vivo.

## Estado do banco

Sintomas:

- O processo termina antes de `/health` ficar disponivel.
- Os logs informam destino relativo/conflitante, delimitador de query na URL,
  conflito com auth legado, falha no lock ou na verificacao de WAL/escrita.

Resolucao:

- Inspecione o ambiente da unit/container e resolva o destino absoluto exato; o
  servico nunca usa um banco no diretorio corrente como fallback.
- Corrija ownership, permissao de busca, espaco livre, suporte WAL ou modo do
  mount para o destino e sidecars `-wal`, `-shm` e `.startup.lock`. Nunca remova
  um lock usado por workers ativos.
- Preserve o banco junto com arquivos `-wal` e `-shm` ativos em um backup com o
  servico parado.
- Siga [Operacoes do banco de dados](../operations/database.md) antes de mover o
  arquivo ou alterar qualquer variavel de banco. O override isolado e auditado
  desse guia e a unica forma suportada de iniciar um control plane novo enquanto
  outro banco legado permanece.

## Problemas com SSE

### Stream vazio ou travado

Sintoma:

- O endpoint SSE `/stream` conecta, mas nenhum evento chega.

Resolucao:

- Verifique se os endpoints NetBox e Proxmox estao configurados (`GET /netbox/endpoint`, `GET /proxmox/endpoints`).
- Confira os logs da API para excecoes durante o sync.
- Confirme que o cliente HTTP nao esta fazendo buffering (use o header `Accept: text/event-stream`).
- Garanta que `Cache-Control: no-cache` seja respeitado por proxies intermediarios.

### Timeout do stream

Sintoma:

- O stream SSE cai antes do sync terminar.

Resolucao:

- Aumente o timeout do cliente ou use um cliente ciente de streaming.
- Para inventarios grandes, considere reduzir `PROXBOX_VM_SYNC_MAX_CONCURRENCY` e `PROXBOX_NETBOX_WRITE_CONCURRENCY` para diminuir a pressao sobre o NetBox.
- Confira se `PROXBOX_NETBOX_TIMEOUT` e suficiente para a latencia do seu servidor NetBox.

### Resposta SSE com erro de hop-by-hop header

Sintoma:

- HTTP 500 com `AssertionError: Hop-by-hop header not allowed` em ambientes com proxy Django.

Resolucao:

- As respostas SSE nao devem incluir `Connection: keep-alive` quando servidas por middleware WSGI.
- Use apenas `Cache-Control: no-cache` e `X-Accel-Buffering: no` nos stream responses.

### Stream retorna event error em vez de complete

Sintoma:

- O sync termina com `event: error` seguido de `event: complete` com `ok: false`.

Resolucao:

- Verifique os campos `error` e `detail` no payload do evento de erro.
- Causas comuns: NetBox indisponivel, falha de autenticacao no Proxmox, modelos obrigatorios do plugin NetBox ausentes.
- Refaca com o modo WebSocket (`/ws`) para logging mais verboso, se necessario.

## Estagio de sync falha com `Error ensuring Proxbox tag`

Sintoma:

- Um job de sync do plugin NetBox falha no estagio `devices`, cerca de um timeout do NetBox
  (120 s por padrao) apos o inicio, com `Error ensuring Proxbox tag`.

Causa:

- Garantir a tag `Proxbox` e a primeira chamada REST ao NetBox do estagio. Quando o NetBox
  nao e alcancavel a partir do processo do proxbox-api, a requisicao expira ou e recusada
  antes de existir qualquer resposta. Versoes antigas reportavam isso como HTTP 400 generico
  com `detail` vazio, porque toda classe de timeout do asyncio/aiohttp vira string vazia.

Resolucao:

- Versoes atuais respondem com a causa real de transporte: timeout vira HTTP 504
  (`NetBox <operation> timed out`, com a operacao, a classe da excecao, o
  `PROXBOX_NETBOX_TIMEOUT` configurado e uma dica de conectividade); conexao recusada ou
  falha vira HTTP 502 (`NetBox <operation> failed: NetBox is unreachable`). Ambos sao
  tratados como transitorios e repetidos com backoff antes de falhar.
- Verifique se a URL do NetBox armazenada no endpoint NetBox do proxbox-api e alcancavel
  **a partir do host ou container do proxbox-api** (rede Docker, DNS, firewall, TLS).
- Se o NetBox e alcancavel mas lento, aumente `PROXBOX_NETBOX_TIMEOUT` (`netbox_timeout`).
