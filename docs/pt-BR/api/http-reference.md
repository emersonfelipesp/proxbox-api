# Referencia HTTP da API


A política padrão recusa `POST /ssh/sessions` e
`POST /proxmox/console/sessions` com HTTP 403 fixo antes da autenticação, do
corpo e de dependências com efeitos. Os contratos interativos de sucesso
exigem `PROXBOX_EXECUTION_MODE=legacy` explícito e a autenticação existente.
`GET /execution-policy` exige autenticação local, informa apenas a prontidão
do limite deste componente e mantém `aggregate_ready=false`. Consulte o
[contrato de política interativa](../operations/interactive-rpc-boundary.md).

Esta pagina resume os endpoints HTTP expostos por `proxbox-api`.

Para schemas completos de request e response, use o OpenAPI em tempo de execucao em `/docs`.

## Root e utilitarios

- `GET /` - Metadados e links do servico.
- `GET /version` - Versao do backend para invalidacao externa de cache.
- `GET /cache` - Inspeciona o cache em memoria.
- `GET /clear-cache` - Limpa caches em memoria, incluindo o cache GET do NetBox e o cache de reconcile de custom fields.
- `GET /cache/metrics` - Snapshot JSON de metricas de cache, reconciliacao e auth-lockout agregadas, incluindo total de linhas de falha e gauges de reservas em voo/orfas.
- `GET /cache/metrics/prometheus` - Exposicao Prometheus das mesmas familias sem labels para scrape jobs.

## Autenticacao (`/auth`)

Todas as requisicoes, exceto os endpoints de bootstrap, requerem o header `X-Proxbox-API-Key`. Consulte [Autenticacao](../getting-started/authentication.md) para o fluxo completo de bootstrap e gerenciamento de chaves.

- `GET /auth/bootstrap-status` - Verifica se o registro inicial de chave ainda e necessario. Isento de autenticacao. `needs_bootstrap` e `false` assim que a reivindicacao duravel de bootstrap existe ou qualquer registro de chave (ativa ou inativa) existe.
- `POST /auth/register-key` - Registra a primeira chave de API. Isento de autenticacao; a reivindicacao singleton duravel de bootstrap e o hash bcrypt sao gravados em uma unica transacao, entao o bootstrap so pode ser consumido uma vez por banco de dados. Qualquer chamada posterior — inclusive depois de todas as chaves serem removidas ou desativadas — retorna `409 Conflict`.
- `POST /auth/keys` - Cria uma nova chave de API. Retorna o valor da chave uma unica vez; armazene com seguranca. Retorna `409` (`active_api_key_limit_reached`) se a ativacao ultrapassaria `PROXBOX_AUTH_MAX_ACTIVE_KEYS`.
- `GET /auth/keys` - Lista todas as chaves de API. Os valores sao ocultados (apenas metadados sao retornados).
- `DELETE /auth/keys/{key_id}` - Remove uma chave de API pelo ID. Recusa remover a ultima chave ativa com `409` (`last_active_api_key_required`); crie e verifique uma substituta antes.
- `POST /auth/keys/{key_id}/activate` - Reativa uma chave previamente desativada. Retorna `409` (`active_api_key_limit_reached`) se a ativacao ultrapassaria o teto configurado.
- `POST /auth/keys/{key_id}/deactivate` - Desativa uma chave ativa sem remove-la. Recusa desativar a ultima chave ativa com `409` (`last_active_api_key_required`).

## Admin

- `GET /admin/` - Dashboard HTML do admin para os registros configurados do NetBox. Esta rota fica fora do OpenAPI.
- `GET /admin/logs` - Buffer de logs em memoria com filtros opcionais para `level`, `limit`, `offset`, `since` e `operation_id`.
- `GET /admin/logs/stream` - Stream SSE de logs em tempo real. Suporta os parametros `level`, `errors_only`, `operation_id` e `newer_than_id`.

## Escritas Ceph v2

Mutacoes Ceph v2 exigem endpoint Proxmox exato, `allow_writes` atual, plano
canonico persistido com revisao estavel da configuracao, aprovador diferente e
token opaco de uso unico. Os flags `PROXBOX_ENABLE_CEPH_V2_WRITES` e
`PROXBOX_CEPH_TRUSTED_ACTOR_GATEWAY` sao falsos por padrao e ambos devem ser
habilitados. Apply inline e confirmacoes booleanas/previsiveis nao autorizam
escrita; leases expirados e UPIDs ausentes/invalidos viram `outcome_unknown`.
Cada operacao Proxmox vincula um node exato, usa payload tipado por kind/action
e exige um UPID completo, globalmente unico no provider e consistente com esse
node. Checkpoints duraveis sobrevivem a cancelamentos repetidos. `netbox-ceph`
resolve o ID canonico do endpoint backend; a PK do plugin nao o substitui. Dashboard e
external permanecem somente leitura/plan/reconcile ate existir autoridade
duravel de escrita.
Consulte
[Aprovacao e Recuperacao de Escritas Ceph v2](../operations/ceph-write-approvals.md)
para contratos, erros, recuperacao, rollout e rollback.

## Download de ISO do Proxmox (`/cloud/storage/download-url`)

`POST /cloud/storage/download-url` inicia o download HTTPS de uma ISO pelo
endpoint Proxmox persistido selecionado. A requisicao exige endpoint, node,
storage, nome de arquivo `.iso` e checksum SHA-256 ou SHA-512 explicitos. A rota
aplica `ProxmoxEndpoint.allow_writes`, a politica de seguranca de URLs e sempre
rejeita portas explicitas diferentes de 443 e sempre envia
`verify-certificates=1`. O hostname da URL deve corresponder exatamente a uma
entrada da configuracao `storage_download_allowed_hosts` do netbox-proxbox; uma
lista vazia desabilita os downloads. O proxbox-api armazena as configuracoes do
plugin em cache por ate cinco minutos, portanto a revogacao de uma entrada pode
demorar nesse limite. Um chamador upstream pode fazer uma verificacao adicional sem cache para
as requisicoes que passam por ele.

A lista de hostnames reduz o risco de alteracoes de DNS entre a validacao e o
download posterior feito pelo host Proxmox, mas nao elimina essa janela de DNS
TOCTOU. Os operadores devem permitir somente hosts de download de fornecedores
confiaveis que nao oferecam redirecionamentos abertos. A resposta `201` retorna o UPID da tarefa Proxmox
e o volume `storage:iso/filename` sem aguardar a conclusao. O proxy Proxmox
gerado em runtime permanece somente leitura; os clientes devem usar esta rota
tipada para downloads de ISO.

## Pipeline de imagens Cloud (`/cloud/templates/images`)

### Preflight somente leitura

`POST /cloud/templates/images/preflight` aceita os campos do contrato v1
`contract_version` (`"1.0"`), `endpoint_id`, `target_node`, `vmid`,
`image_storage`, `vm_storage` e os campos aditivos `provider`,
`snippets_required`, `snippets_storage` e `recipe_digest`. O provider e a unica autoridade para
o requisito de snippets: providers release/source exigem snippets e
`proxmox_iso` nao. `snippets_required` permanece somente como assercao de
compatibilidade v1 obsoleta; valores divergentes sao rejeitados. Clientes v1
antigos que omitem os campos aditivos preservam o readiness de
`provider="release_image"`, mas somente um request com o `recipe_digest`
renderizado pelo servidor recebe um plano executavel assinado.

A rota resolve o endpoint persistido habilitado exato e exige exatamente uma
sessao Proxmox originada do banco com o mesmo id; nunca usa a primeira sessao
como fallback. Em seguida faz somente leituras de status do node, storage do
node, `GET /cluster/nextid?vmid=...` autoritativo e recursos VM suplementares.
Assim, o preflight funciona com
`allow_writes=false`; `writes_enabled` e apenas informativo e nenhuma mutacao
Proxmox ou de banco ocorre.

A resposta v1 contem `ready`, `capabilities`, `findings` e o `recipe_digest`
recebido. Quando o readiness passa com digest, a resposta inclui `plan_id`,
`plan_digest`, `plan_token` e `expires_at`. O token assinado expira em cinco
minutos e vincula configuracao do endpoint, node, provider, storages, VMID e a
receita exata. Emitir o plano nao altera o banco; a execucao o consome uma unica
vez no journal duravel. O status de cada
capacidade e `passed`, `failed` ou `unsupported`. Cada finding contem somente
`code`, `severity`, `target` e `message`; excecoes upstream e credenciais do
endpoint nunca sao retornadas. Payloads de colecao malformados falham de forma
fechada como `unsupported`, e o storage so passa quando `enabled` e `active`
estao explicitamente saudaveis. As verificacoes cobrem sessao exata, node
online, `images` no storage de VM, `iso` no storage de imagem para
`provider="proxmox_iso"`; builds release/source usam staging privado em
`/var/tmp` e nao declaram capacidade de storage de imagem. `snippets` e
verificado quando o provider exige, junto com a disponibilidade do VMID pelo probe
autoritativo. A enumeracao de recursos pode confirmar uma colisao visivel, mas
nunca transforma negacao ou payload malformado de `nextid` em sucesso.

`import` nao e um tipo de conteudo configurado do storage Proxmox. O pipeline
envia `content=import` apenas no POST separado de `download-url`; o preflight
valida a capacidade configurada real `images` e nao exige uma entrada
`import`.

### Privacidade da resposta de build

O fluxo executavel possui tres etapas: renderizar com `execute=false` para
obter `recipe_digest`, um HMAC opaco com dominio separado e nunca um hash bruto
do script; executar o preflight com esse binding para obter o `plan_token`; e
enviar `execute=true` com `preflight_plan_token`. A ultima etapa revalida
assinatura, expiracao, binding de configuracao com chave separada e receita,
repete o preflight, atualiza autoritativamente endpoint/SSH imediatamente antes
da escrita e adquire atomicamente o bloqueador exclusivo `endpoint_id:vmid`.
Replay, drift e expiracao retornam codigos fixos; recovery, cancelamento, estado
desconhecido ou lease de execucao expirado retornam
`build_target_recovery_required` e continuam bloqueados sem release automatico.

`POST /cloud/templates/images` retorna o contrato v2. Respostas padrao e de
execucao omitem URLs de imagem/source, cloud-init gerado, scripts de first boot
e build, lista de comandos, stdout e stderr. A execucao expoe somente
diagnosticos tipados fixos, exit code e contadores limitados de bytes/linhas.
Falhas inesperadas de execucao ou do SDK Proxmox direto sao normalizadas sem
retornar ou registrar o texto bruto da excecao. Falhas diretas do SDK retornam
um detalhe `502` fixo com codigo `proxmox_build_failed`; falhas de cleanup nao
substituem uma resposta valida.

Material renderizado bruto so pode ser retornado em preview nao executavel com
`execute=false` e `include_sensitive_preview=true`. Ele fica em
`sensitive_preview`, e marcado como sensivel e pode conter credenciais, URLs
assinadas, chaves ou segredos de cloud-init; nao registre nem persista esse
objeto. A validacao rejeita preview sensivel com `execute=true` ou `execute`
omitido, tornando-o impossivel durante a execucao normal.

Requests executaveis derivam a autoridade SSH exclusivamente do
`ProxmoxEndpoint` persistido. Ele precisa estar habilitado, permitir escrita,
usar `access_methods="api_ssh"` e conter `ssh_target_node`, `ssh_host`,
`ssh_username`, `ssh_port`, `ssh_identity_file` e
`ssh_known_host_fingerprint`. Campos SSH legados do request sao apenas
assercoes; qualquer divergencia retorna `409` antes de subprocesso. A chave do
servidor e escaneada, comparada ao fingerprint SHA-256 persistido e entregue ao
OpenSSH com verificacao estrita.
O arquivo de identidade precisa ser regular, nao symlink, pertencer a root/conta
do servico e nao ter permissoes de grupo/mundo. Ele e aberto uma vez com
`O_NOFOLLOW`, verificado com `fstat` e herdado como `/proc/self/fd/<fd>`, de modo
que troca concorrente do pathname nao substitui a chave.
O processo SSH usa binarios absolutos, `-F none`, `ProxyCommand=none`,
`ProxyJump=none` e `CanonicalizeHostname=no`, impedindo que configuracao
ambiente redirecione a conexao.

A execucao usa `asyncio` e uma unidade `systemd-run` unica gerada pelo servidor.
Stdout/stderr sao drenados continuamente apenas para contadores, sem acumular,
registrar ou persistir conteudo. Timeout, cancelamento do request ou `POST
/cloud/templates/images/operations/{id}/cancel` interrompem a unidade exata;
`GET /cloud/templates/images/operations/{id}` expoe o journal sem segredos. Um
cleanup local/remoto, transicao do journal e fechamento da sessao terminam mesmo
sob cancelamento repetido. Cancelamento e completion usam compare-and-swap para
que um request stale nao sobrescreva o vencedor. Um
exit code zero permanece `verification_pending` ate a API Proxmox confirmar o
artefato. Estado parcial ou desconhecido vira `recovery_required` e nunca e
apagado automaticamente. Recovery, cancelamento, estado desconhecido e lease
expirado retêm o bloqueador ate um futuro fluxo explicito de reconciliacao; este
escopo nao expoe recovery destrutivo.

### Bloqueio de rollout do consumidor

A fixture `tests/fixtures/netbox_packer_preflight_v1.json` pertence ao
proxbox-api. Ela valida um parser com shape de consumidor mantido neste repo
produtor e, portanto, registra apenas a intencao de compatibilidade; nao prova
que o netbox-packer implementou ou validou o contrato. Ate existir contrato e
teste reais no consumidor, staging e producao devem manter
`PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION` ausente ou falso. Planejamento e
preflight somente leitura permanecem disponiveis enquanto a execucao falha de
forma fechada.

User-data, first-boot, metadata e authorized keys sao codificados em base64 em
comandos de escrita fixos, portanto conteudo do caller nao pode encerrar um
delimitador shell. Caminhos de snippets e ISO sao resolvidos pelo volume ID
exato com `pvesm path`; mappings customizados de `snippets_dir` sao rejeitados.
`source_build_command` aceita somente as assercoes tipadas
`pfsense_memstickserial` e `opnsense_dvd`. O catalogo controla wrappers fixos em
`/usr/local/libexec/proxbox`, roots canonicos em
`/opt/proxbox/image-sources` e artefatos fixos dentro desses roots. Caminhos do
caller sao apenas assercoes. O script valida `realpath`, owner root e ausencia
de escrita por grupo/outros. Todos os providers usam staging aleatorio privado
via `mktemp`.

`vm_storage` e a unica autoridade para o storage de disco. O nome legado
`storage` continua aceito como alias durante `0.0.21.x`, e normalizado para
`vm_storage`; enviar os dois com valores diferentes e rejeitado. O alias nao e
emitido no OpenAPI nem nas respostas. Quando ambos sao omitidos, o pipeline
preserva o destino legado `local-lvm`; valores explicitos nunca sao trocados.

Respostas de validacao de request sao genericas e nunca incluem `input` ou
contexto do Pydantic, campos do request, URLs assinadas, chaves ou user-data. O
caller recebe um `422` estavel com `request_validation_error` e deve validar
detalhes localmente contra o OpenAPI.

Janela de compatibilidade: preflight v1 e resposta segura v2 permanecem
suportados ate `0.0.21.x`. Uma substituicao breaking nao pode chegar antes de
`v0.0.22.0` e deve ser documentada primeiro. Campos brutos legados de
build/output foram removidos imediatamente das respostas padrao como correcao
de seguranca e nao fazem parte dessa janela.

## Rotas NetBox (`/netbox`)

- `POST /netbox/endpoint` - Cria o endpoint NetBox singleton. A resposta inclui
  um probe consultivo com timeout de request de 10 segundos e fechamento do
  client temporario limitado separadamente a um segundo. Falha de alcance ou
  fechamento lento nao desfaz nem bloqueia indefinidamente a escrita duravel.
- `GET /netbox/endpoint` - Lista os registros de endpoint NetBox.
- Updates e remocao de endpoint aposentam atomicamente todos os facades SDK em
  cache para aquele endpoint. Requests em andamento podem concluir com o
  transporte emprestado; a ultima lifespan fecha as geracoes atual e
  aposentadas, e fechamentos falhos permanecem disponiveis para retry.
- `GET /netbox/endpoint/{netbox_id}` - Busca um endpoint pelo ID.
- `GET /netbox/endpoint/{netbox_id}/probe` - Executa o mesmo probe autenticado e
  request-private usado apos as escritas. A resposta informa `reachable`, status
  estavel, versao da API quando disponivel e erro com credenciais redigidas.
- `PUT /netbox/endpoint/{netbox_id}` - Atualiza o endpoint e retorna o resultado
  consultivo do probe sem condicionar a escrita ao alcance.
- `DELETE /netbox/endpoint/{netbox_id}` - Remove o endpoint.
- `GET /netbox/status` - Busca o status da API NetBox.
- `GET /netbox/openapi` - Busca o OpenAPI do NetBox.

Um probe falho fica em cache por 30 segundos usando fingerprint exato de URL,
TLS e credencial, sem armazenar credenciais. Dependencias de sync falham rapido
com HTTP 502 para conexao ou HTTP 504 para timeout somente enquanto esse
resultado conhecido e recente; probe ausente, expirado, bem-sucedido ou de uma
configuracao diferente nao bloqueia sync.

### Regra singleton do NetBox

Tentar criar um segundo endpoint retorna HTTP 400 com:

```json
{
  "detail": "Only one NetBox endpoint is allowed"
}
```

## Rotas Proxmox (`/proxmox`)

### CRUD de configuracao de endpoints

- `POST /proxmox/endpoints`
- `GET /proxmox/endpoints`
- `GET /proxmox/endpoints/{endpoint_id}`
- `PUT /proxmox/endpoints/{endpoint_id}`
- `DELETE /proxmox/endpoints/{endpoint_id}`

Regras de validacao:

- Informe `password`, ou ambos `token_name` e `token_value`.
- `token_name` e `token_value` devem ser informados juntos.
- Os nomes dos endpoints devem ser unicos.
- `PUT` e idempotente: quando todos os campos informados, incluindo as credenciais,
  ja correspondem ao endpoint persistido, ele retorna a representacao atual sem
  repetir a validacao do host nem gravar no banco de dados.

### Sessao e descoberta

- `GET /proxmox/sessions`
- `GET /proxmox/version`
- `GET /proxmox/`
- `GET /proxmox/storage`
- `GET /proxmox/nodes/{node}/storage/{storage}/content`
- `GET /proxmox/{top_level}` onde `top_level` e um de `access`, `cluster`, `nodes`, `storage` ou `version`
- `GET /proxmox/{node}/{type}/{vmid}/config`

### Dados de cluster, node e replication

- `GET /proxmox/cluster/status`
  - Se a leitura do Proxmox falhar, a resposta HTTP 502 informa a causa em `message`. Consulte `detail.status_code` para obter o código HTTP do Proxmox, quando disponível. Uma falha de validação indica que os dados recebidos não correspondem ao esquema esperado.
- `GET /proxmox/cluster/resources`
- `GET /proxmox/nodes/`
- `GET /proxmox/nodes/{node}/network`
- `GET /proxmox/nodes/{node}/qemu`
- `GET /proxmox/replication`

### Alta Disponibilidade (somente leitura)

Endpoints agregados entre todos os clusters Proxmox configurados. Atendem a aba HA na pagina de detalhe da VM e a pagina de HA do cluster adicionadas pelo `netbox-proxbox` para a [issue #243](https://github.com/emersonfelipesp/netbox-proxbox/issues/243). Mutacoes (incluir/remover recurso, migrar/realocar, CRUD de grupos) ficam fora deste escopo e podem entrar em uma release seguinte.

- `GET /proxmox/cluster/ha/status` - Linhas por servico do CRM/LRM vindas de `/cluster/ha/status/current`, mais entradas de quorum/master.
- `GET /proxmox/cluster/ha/resources` - Recursos HA configurados, mesclados com o estado atual (node, CRM state, request state).
- `GET /proxmox/cluster/ha/resources/by-vm/{vmid}` - Conveniencia para uma VM/CT; tenta `vm:{vmid}` e cai para `ct:{vmid}`. Retorna `null` (nao 404) quando o guest nao esta sob HA, para que a aba do NetBox renderize estado vazio.
- `GET /proxmox/cluster/ha/groups` - Lista de grupos HA com detalhe mesclado (nodes, restricted, nofailback).
- `GET /proxmox/cluster/ha/groups/{group}` - Detalhe de um grupo unico; retorna `null` quando nenhum cluster possui o grupo.
- `GET /proxmox/cluster/ha/summary` - Envelope unico (`{status, groups, resources}`) composto em paralelo via `asyncio.gather`. Usado pela pagina HA do cluster para que cada render gere apenas um round-trip.

### Verbos Operacionais de VM

Verbos POST que atuam sobre uma unica VM QEMU ou container LXC. Implementados em `proxbox_api/routes/proxmox_actions.py`. Cada handler e protegido por [`ProxmoxEndpoint.allow_writes`](../getting-started/configuration.md#endpoints-proxmox); o gate roda antes de qualquer chamada ao NetBox ou ao Proxmox, entao um endpoint com escritas desabilitadas retorna 403 mesmo que os servicos a jusante estejam fora do ar.

Todos os verbos aceitam:

- `endpoint_id` (query parameter, obrigatorio) — seleciona o cluster Proxmox alvo entre varios.
- `Idempotency-Key` (header, opcional) — janela de cache de 60 segundos por `(endpoint_id, verb, vmid)`. Um segundo POST com a mesma chave retorna o corpo em cache sem re-despachar.
- `X-Proxbox-Actor` (header, opcional) — rotulo do ator gravado no journal entry do NetBox. Default: `proxbox-api`.

Toda invocacao (sucesso, falha ou no-op) escreve exatamente um journal entry no `VirtualMachine` correspondente do NetBox, resolvido pelo custom field `proxmox_vm_id`. Se a escrita do journal falhar, a rota falha fechada em vez de retornar sucesso sem registro de auditoria.

| Method | Path | Proposito |
|---|---|---|
| `POST` | `/proxmox/qemu/{vmid}/start` | Inicia uma VM QEMU. No-op por estado quando ja `running` (`result: "already_running"`). |
| `POST` | `/proxmox/lxc/{vmid}/start` | Inicia um container LXC. Mesma regra de no-op. |
| `POST` | `/proxmox/qemu/{vmid}/stop` | Para uma VM QEMU. No-op por estado quando ja `stopped` (`result: "already_stopped"`). |
| `POST` | `/proxmox/lxc/{vmid}/stop` | Para um container LXC. Mesma regra de no-op. |
| `POST` | `/proxmox/qemu/{vmid}/snapshot` | Cria snapshot QEMU. Corpo JSON opcional `{snapname, description}`; quando `snapname` e omitido a rota gera `proxbox-{idempotency_key[:8]}` ou `proxbox-{utc_stamp}`. Sempre despachado (sem no-op por estado). |
| `POST` | `/proxmox/lxc/{vmid}/snapshot` | Cria snapshot LXC. Mesmas regras de corpo e default. |
| `POST` | `/proxmox/qemu/{vmid}/migrate` | Migra uma VM QEMU. Corpo obrigatorio `{target, online}`. Executa um preflight contra `/nodes/{node}/qemu/{vmid}/migrate` e rejeita quando o target nao e permitido ou `online=true` esbarra em discos/recursos locais. Retorna **202 Accepted** com `proxmox_task_upid` e `sse_url` (endpoints de cancel/stream abaixo). |
| `POST` | `/proxmox/lxc/{vmid}/migrate` | Migra um container LXC. Mesmo corpo e shape 202. |
| `DELETE` | `/proxmox/qemu/{vmid}/migrate/{task_upid}` | Cancel best-effort de uma migracao em andamento. Audita a intencao de cancel mesmo que o Proxmox recuse. |
| `DELETE` | `/proxmox/lxc/{vmid}/migrate/{task_upid}` | Cancel best-effort para migrate de LXC. |
| `GET` | `/proxmox/qemu/{vmid}/migrate/{task_upid}/stream` | Stream SSE emitindo `migrate_dispatched`, varios `migrate_progress`, depois `migrate_succeeded` xor `migrate_failed`. |
| `GET` | `/proxmox/lxc/{vmid}/migrate/{task_upid}/stream` | Stream SSE para progresso de migrate de LXC. |

#### Gate `allow_writes` (formato do 403)

Quando `endpoint_id` falta, o endpoint nao existe ou `ProxmoxEndpoint.allow_writes` esta `false`, o handler retorna HTTP 403 com um dos tres codigos em `reason`:

```json
{
  "reason": "endpoint_writes_disabled",
  "detail": "Operational verbs are disabled on this endpoint. Enable ProxmoxEndpoint.allow_writes on the NetBox side after granting core.run_proxmox_action to the operator group.",
  "endpoint_id": 7
}
```

Outros formatos de 403 usam `reason: "endpoint_id_required"` ou `reason: "endpoint_not_found"` e omitem `endpoint_id`. O gate e a fronteira de confianca documentada em `docs/design/operational-verbs.md` §2.3 layer 3 — deve permanecer como o primeiro check de cada handler.

#### Shape da resposta (sucesso / no-op)

```json
{
  "verb": "start",
  "vmid": 100,
  "vm_type": "qemu",
  "endpoint_id": 7,
  "result": "ok",
  "dispatched_at": "2026-05-13T14:22:08Z",
  "proxmox_task_upid": "UPID:pve1:00012E34:...",
  "journal_entry_url": "/api/extras/journal-entries/42/"
}
```

`result` e um de `ok`, `already_running`, `already_stopped`, `accepted` (dispatch de migrate), `cancel_requested`, `cancel_failed`, `rejected` ou `failed`. Caminhos de erro adicionam `reason` e `detail`. A resposta 202 do migrate carrega tambem `sse_url`, `target`, `online` e `source_node`.

#### Criar um storage do Proxmox Backup Server

`POST /proxmox/storage/pbs?endpoint_id={id}` registra um datastore PBS como um
storage Proxmox somente para criacao. O corpo JSON contem `storage`, `server`,
`port` opcional (padrao `8007`), `datastore`, `namespace` opcional, `username`
no formato `user@realm!tokenname`, `password` somente para escrita,
`fingerprint` SHA-256 obrigatoria e `nodes` opcional. O servidor fixa
`type=pbs`, `content=backup` e `prune-backups=keep-all=1`; o caller nao pode
substituir esses valores. A retencao e fixa porque, sem ela, o Proxmox aplica a
retencao do storage ou do node depois de cada backup e pode apagar backups PBS
antigos, cuja retencao pertence aos prune jobs do PBS.

O gate `allow_writes` executa antes da validacao do corpo. Primeiro, o verbo
compara o storage existente normalizado. Um storage igual retorna
`result="already_present"` sem escrita. Uma diferenca retorna HTTP 409 com
`reason="storage_conflict"` e somente os nomes dos campos diferentes (um
storage existente sem `prune-backups=keep-all=1` e diferente). Um
timeout ou uma perda de conexao depois da unica requisicao de criacao causa
uma leitura da configuracao; um storage igual entao retorna `result="created"`,
e o POST nunca e repetido na mesma requisicao. O escopo de idempotencia e
`(endpoint_id, pbs_storage_create, storage, Idempotency-Key)` por 60 segundos.

Cada requisicao que passa pelo gate usa um journal entry write-ahead no NetBox
e uma atualizacao terminal atribuida ao `ProxmoxEndpoint` espelhado do
netbox-proxbox; um corpo invalido, que nao despacha nada, recebe um unico
journal entry terminal. Uma requisicao cancelada depois do gate (por exemplo,
desconexao do cliente ou shutdown gracioso) ainda conclui a chamada ao Proxmox,
a atualizacao terminal do journal e a entrada de cache antes de propagar o
cancelamento. Uma atualizacao terminal que falha e repetida duas vezes dentro da
requisicao. Se ainda falhar, a resposta e HTTP 502 com `journal_finalized=false`;
um replay com o mesmo `Idempotency-Key` dentro da janela de idempotencia de 60
segundos repete a atualizacao do journal entry original e entao retorna a
resposta terminal, sem outra escrita no Proxmox. Como nos outros verbos
operacionais, os metadados de reparo vivem somente nessa janela em memoria:
depois dela, ou depois de um restart, o journal entry original continua
`in_progress` embora a escrita no Proxmox tenha terminado. O password e excluido de respostas, logs, journals, excecoes,
detalhes de validacao e entradas do cache de idempotencia. Um corpo invalido
retorna HTTP 422 com `reason="request_validation_failed"` e somente os nomes dos
campos invalidos do schema (uma chave inesperada aparece como `unexpected field`,
nunca pelo nome). Uma recusa do Proxmox retorna HTTP 502 com
`reason="proxmox_dispatch_failed"`, o status HTTP do Proxmox e os nomes dos
parametros rejeitados, nunca os valores. A rota gerada
`POST /proxmox/api2/storage` continua somente leitura e retorna HTTP 403.

### Helpers do viewer e do contrato gerado

- `POST /proxmox/viewer/generate` - Exclusivo para desenvolvimento. O endpoint nao existe e retorna HTTP 404, a menos que o processo inicie com `PROXBOX_RUNTIME_CODEGEN_ENABLED=true`. Quando habilitado, valores de `version_tag` invalidos ou que nao permanecem contidos retornam HTTP 422 antes do crawler ou de qualquer escrita. Com `persist=true`, tags do pacote sao imutaveis e retornam HTTP 409; atualize-as somente instalando outro pacote. Origens nao padrao ficam em `custom/<version_tag>/` apenas para inspecao.
- `GET /proxmox/viewer/openapi` - Retorna somente um documento incluido no pacote por padrao. Os caminhos `regenerate=true` e de geracao para tag desconhecida retornam HTTP 404 sem o opt-in.
- `GET /proxmox/viewer/openapi/embedded`
- `GET /proxmox/viewer/integration/contracts`
- `POST /proxmox/viewer/routes/refresh` - Exclusivo para desenvolvimento. O endpoint nao existe e retorna HTTP 404 sem o opt-in.
- `GET /proxmox/viewer/pydantic` - Renderiza um schema incluido e validado por padrao. O trabalho ocorre fora do event loop, usa cache pelo digest do schema, tem limite de 2 MiB e aceita seis requisicoes por minuto por origem. A rota nunca le codigo-fonte Python persistido.

### Rotas live geradas em runtime

`proxbox-api` monta rotas Proxmox geradas em runtime a partir dos contratos
OpenAPI incluidos nos caminhos abaixo. `PROXBOX_RUNTIME_CODEGEN_ENABLED` e
`false` por padrao e deve permanecer desabilitado em producao.

- `/proxmox/api2/{version_tag}/*`
- `/proxmox/api2/*` como alias de compatibilidade para `latest`

Comportamento:

- O encaminhamento gerado permite apenas `GET`. Requisições `POST`, `PUT` e `DELETE` autenticadas e válidas conforme o schema retornam HTTP 403 antes da seleção do destino, da resolução de credenciais ou da abertura de uma sessão Proxmox. Requisições inválidas ainda podem retornar os erros normais de autenticação ou validação.
- Os schemas de mutação permanecem disponíveis para descoberta, marcados como descontinuados e com resposta 403 explícita. Clientes devem usar procedimentos RPC tipados e auditados que sejam suportados; um procedimento indisponível não autoriza tentar uma rota gerada. Não existe flag para habilitar essas escritas nem exceção por cabeçalho de lease.
- A recusa vale para todas as versões, o alias `latest`, a reutilização em memória, a recarga do cache persistido e a reconstrução forçada. Esse limite por método não certifica que todo `GET` upstream seja livre de efeitos e não altera os handlers manuais de ciclo de vida, console, Ceph ou Packer.
- Com a configuracao padrao, o registro de rotas e a descoberta leem somente schemas incluidos. O diretorio de usuario nao e examinado para schemas, e `GET /proxmox/viewer/pydantic` tambem renderiza somente schemas incluidos.
- Com `PROXBOX_RUNTIME_CODEGEN_ENABLED=true`, o startup tambem admite versoes de usuario sem conflito cujo digest em `provenance.json` corresponde a `openapi.json`. As tags incluidas sempre tem precedencia.
- Sidecars de proveniencia detectam corrupcao; eles nao autenticam artefatos. Um processo com o mesmo usuario do sistema operacional pode forjar o artefato e seu digest. Por isso, a producao mantem a geracao em runtime desabilitada.
- O conjunto montado e armazenado em `runtime_generated_routes_cache.json` no diretorio de usuario, com um sidecar separado. Esse cache derivado e o unico arquivo escrito ali em runtime com a configuracao padrao.
- Em um processo de desenvolvimento com opt-in, o startup usa o cache somente quando a proveniencia, os limites e os digests dos schemas autoritativos sao validos. Caso contrario, ele reconstrui sem substituir o conjunto last-known-good.
- A atualizacao persiste o cache completo e sua proveniencia antes de trocar as rotas e o schema OpenAPI montados. Uma falha de persistencia preserva o conjunto autoritativo em memoria.
- As rotas sao reconstruidas sob demanda com `POST /proxmox/viewer/routes/refresh` somente quando o opt-in esta habilitado.
- `POST /proxmox/viewer/routes/refresh` sem query params reconstrui todas as versoes disponiveis.
- `POST /proxmox/viewer/routes/refresh?version_tag=8.3.0` reconstrui apenas essa versao.
- O alias sem versao `/proxmox/api2/*` encaminha para o contrato `latest`.
- Request bodies e responses sao validados com modelos Pydantic gerados em runtime.
- O carregamento das rotas constroi esses modelos diretamente dos dados OpenAPI e nunca avalia o artefato de codigo-fonte Python renderizado.
- O startup coloca em quarentena arquivos `pydantic_models.py`, caches legados sem proveniencia valida e sidecars orfaos. A quarentena usa um lock entre processos e movimentos sem seguir links nem sobrescrever destinos. O operador pode executar a mesma etapa com `proxbox-schema quarantine-legacy`.
- Documentos OpenAPI sao rejeitados antes da persistencia, restauracao do cache ou construcao dos modelos quando excedem os limites fixos de bytes, profundidade, paths, operacoes, propriedades, modelos ou strings de metadados. Colisoes de nomes de campos, nomes reservados do Pydantic e nomes duplicados de modelos derivados de operacoes tambem sao rejeitados.
- O registro rejeita mais de 8 versoes elegiveis, mais de 32 MiB de OpenAPI agregado, mais de 16.384 modelos agregados ou mais de 32.768 rotas agregadas antes de construir modelos ou o cache.
- Os modelos gerados cobrem schemas de resposta object, array, scalar e `null`.
- Para respostas em array cujos itens sao objetos, a geracao emite `{Operation}ResponseItem` junto com `RootModel[list[{Operation}ResponseItem]]`.
- As rotas geradas aparecem no `/docs` e no `/openapi.json` do FastAPI.
- As rotas `latest` sao montadas antes de tags mais antigas para aparecerem primeiro no Swagger.
- As rotas geradas tem prioridade sobre rotas manuais `/proxmox/*` quando existe colisao de path.

Normalizacao de path parameters:

- Quando o viewer do Proxmox usa nomes de path parameters que nao sao identificadores validos do FastAPI, a rota montada usa um nome normalizado.
- Exemplo:
  - Caminho do contrato Proxmox: `/nodes/{node}/hardware/pci/{pci-id-or-mapping}`
  - Caminho montado no FastAPI: `/proxmox/api2/latest/nodes/{node}/hardware/pci/{pci_id_or_mapping}`
- A chamada via SDK proxmox-sdk continua usando o nome original do parameter do contrato gerado.

Descoberta de versao:

- Por padrao, uma versao so pode ser montada quando `proxbox_api/generated/proxmox/<version-tag>/openapi.json` existe no pacote instalado. Uma tag incluida, inclusive `latest`, so pode ser atualizada pela substituicao do pacote.
- Com o opt-in de desenvolvimento, uma versao de usuario sem conflito tambem pode ser montada depois que a proveniencia e os limites forem validados.
- Entradas como `__pycache__` e arquivos na raiz de `generated/proxmox/` sao ignorados.

Selecao de target:

- Se existir apenas um endpoint Proxmox, as rotas geradas usam ele automaticamente.
- Se existirem varios endpoints, informe um de:
  - `target_name`
  - `target_domain`
  - `target_ip_address`
- `source` define se os endpoints vem do banco local ou dos registros do plugin NetBox.

Integracao tipada do sync:

- As rotas de sync ainda chamam o Proxmox diretamente, mas passam por `proxbox_api/services/proxmox_helpers.py` com backend proxmox-sdk.
- Essa camada valida os payloads com os modelos gerados em `proxbox_api/generated/proxmox/latest/pydantic_models.py` antes de retornar para os handlers.
- Isso evita round-trips HTTP internos e mantem VM config, cluster status, cluster resources, storage listing e node storage content alinhados ao contrato usado por `/proxmox/api2/*`.

Exemplos de rotas geradas:

- `GET /proxmox/api2/latest/cluster/resources`
- `GET /proxmox/api2/8.3.0/nodes/{node}/qemu/{vmid}/config`
- `POST /proxmox/api2/latest/access/acl` (desabilitado; requisições autenticadas e válidas retornam 403)
- `GET /proxmox/api2/cluster/resources` como alias de compatibilidade para `latest`

Formato da resposta de refresh:

- Resposta top-level: resumo da registracao retornado por `register_generated_proxmox_routes()` mais o campo `message`.
- `state`: snapshot aninhado retornado por `generated_proxmox_route_state()`.
- `state.mounted_versions`: versoes atualmente montadas no FastAPI.
- `state.alias_version_tag`: versao usada por `/proxmox/api2/*`.
- `state.cache_path`: caminho do manifest persistido usado para preservar as rotas entre reloads.
- `state.cache_enabled`: indica se a persistencia de cache esta habilitada para as rotas geradas.
- `state.loaded_from_cache`: indica se a ultima registracao veio do cache persistido.
- `state.route_count`: total de rotas FastAPI atualmente montadas.
- `state.versions.<tag>.route_count`: total de rotas FastAPI montadas para a versao.
- `state.versions.<tag>.path_count`: total de paths OpenAPI montados para a versao.
- `state.versions.<tag>.method_count`: total de operacoes HTTP montadas para a versao.
- `state.versions.<tag>.schema_version`: valor de `info.version` do OpenAPI gerado.

Cobertura de testes:

- `tests/test_generated_proxmox_routes.py` executa uma suíte exaustiva de rotas mockadas para cada operação gerada em todas as versões disponíveis, mais o alias `latest`. Leituras devem ser encaminhadas e suas respostas validadas; mutações devem ser recusadas sem chamadas upstream.
- `tests/test_generated_write_boundary.py` fixa uma matriz independente de métodos recusados e verifica autenticação, recusa antes da resolução do destino, modos de registro e rejeição de métodos desconhecidos.
- `tests/test_pydantic_generator_models.py` verifica os modelos gerados para payloads array, scalar, `null` e object aliasados.
- `tests/test_session_and_helpers.py` valida a camada de helpers tipados do Proxmox e confirma que os handlers de sync continuam retornando payloads validados.

## Rotas DCIM (`/dcim`)

- `GET /dcim/devices`
- `GET /dcim/devices/create` - Cria devices NetBox a partir de nodes Proxmox.
- `GET /dcim/devices/create/stream` - Variacao SSE.
- `GET /dcim/devices/{node}/interfaces/create`
- `GET /dcim/devices/interfaces/create` - Sincroniza todas as interfaces de node em todos os clusters.
- `GET /dcim/devices/interfaces/create/stream` - Variacao SSE para sync de interfaces.

## Rotas de Virtualizacao (`/virtualization`)

- `GET /virtualization/cluster-types/create` - Stub que retorna HTTP 501.
- `GET /virtualization/clusters/create` - Stub que retorna HTTP 501.
- `GET /virtualization/virtual-machines/create` - Cria VMs NetBox a partir dos recursos Proxmox.
- `GET /virtualization/virtual-machines/create/stream` - Variacao SSE.
- `GET /virtualization/virtual-machines/{netbox_vm_id}/create` - Cria uma VM unica pelo ID do NetBox.
- `GET /virtualization/virtual-machines/{netbox_vm_id}/create/stream` - Variacao SSE para sync de uma VM.
- `GET /virtualization/virtual-machines/`
- `GET /virtualization/virtual-machines/{id}`
- `GET /virtualization/virtual-machines/{id}/summary` - Stub que retorna HTTP 501.
- `GET /virtualization/virtual-machines/summary/example`
- `GET /virtualization/virtual-machines/interfaces/create`
- `GET /virtualization/virtual-machines/interfaces/create/stream`
- `GET /virtualization/virtual-machines/interfaces/ip-address/create`
- `GET /virtualization/virtual-machines/interfaces/ip-address/create/stream`
- `GET /virtualization/virtual-machines/backups/create`
- `GET /virtualization/virtual-machines/backups/all/create`
- `GET /virtualization/virtual-machines/backups/all/create/stream`
- `GET /virtualization/virtual-machines/{netbox_vm_id}/backups/create/stream`
- `GET /virtualization/virtual-machines/snapshots/create`
- `GET /virtualization/virtual-machines/snapshots/all/create`
- `GET /virtualization/virtual-machines/snapshots/all/create/stream`
- `GET /virtualization/virtual-machines/{netbox_vm_id}/snapshots/create/stream`
- `GET /virtualization/virtual-machines/virtual-disks/create`
- `GET /virtualization/virtual-machines/virtual-disks/create/stream`
- `GET /virtualization/virtual-machines/{netbox_vm_id}/virtual-disks/create/stream`
- `GET /virtualization/virtual-machines/storage/create`
- `GET /virtualization/virtual-machines/storage/create/stream`
- `GET /virtualization/virtual-machines/task-history/create/stream` - Etapa SSE
- `GET /virtualization/virtual-machines/orphans/sweep`
- `GET /virtualization/virtual-machines/orphans/sweep/stream` - Varredura
  independente de VMs orfas para chamadores que disparam cada etapa
  separadamente. `run_id` e obrigatorio e nao pode ser vazio (ausente ou vazio
  retorna HTTP 422) e deve ser o `run_id` enviado a etapa de VMs. `dry_run`,
  `vm_stage_failed` e `endpoint_ids` / `proxmox_endpoint_ids` (separados por
  virgula; o alias tem precedencia; valor invalido e rejeitado antes da
  varredura) limitam a execucao. Uma varredura real (sem `dry_run`) sem escopo
  de endpoints e rejeitada com HTTP 422, pois `run_id` e `vm_stage_failed` sao
  informados pelo chamador; apenas `dry_run=true` pode ficar sem escopo. A configuracao `delete_orphans` decide se ha
  alteracao. Orfas recebem apenas soft-delete (`status=decommissioning` e a tag
  `proxbox-soft-deleted`). O resultado sempre inclui `skipped_reason` (`null`,
  `disabled`, `vm_stage_failed`, `sidecar_unavailable`, `sidecar_read_failed`,
  `run_not_found` ou `live_inventory_unavailable`). Uma varredura real tambem busca
  o inventario vivo de convidados do Proxmox nos endpoints do escopo e so marca VMs
  confirmadas como ausentes, falhando de forma fechada quando nao consegue obte-lo.
  Veja [Tratamento de VMs orfas](../sync/workflows.md#tratamento-de-vms-orfas).

### Parametros de overwrite dos streams de VM

Todos os endpoints de stream de VM acima aceitam os parametros de
`SyncOverwriteFlags` definidos em `proxbox_api/schemas/sync.py`, incluindo
`overwrite_vm_tags`, `overwrite_vm_role`, `overwrite_vm_platform`,
`overwrite_vm_description`, `overwrite_vm_custom_fields` e `overwrite_vlan`.

`overwrite_vm_platform` usa `false` por padrao. Habilite-o explicitamente para
reconciliar a plataforma de uma VM existente a partir do sistema operacional
convidado do Proxmox. Quando falso ou omitido, a plataforma continua gerenciada
pelo operador apos a criacao inicial da VM.
`overwrite_vlan` também usa `false` por padrão. Uma VLAN ausente é criada como
`VLAN <vid>`, mas uma VLAN existente preserva o nome, o status e as tags
gerenciadas pelo operador, a menos que o flag seja habilitado explicitamente.
  dedicada de task history; aceita `netbox_vm_ids` separado por virgulas.
  Omissao seleciona todas as VMs; valor vazio, malformado ou nao positivo recebe
  HTTP 422 antes do inicio do SSE. O parametro opcional `fetch_max_concurrency`
  precisa ser pelo menos 1. Cada
  requisicao limpa e testa novamente o cache de indisponibilidade do sidecar.
  Internamente os IDs selecionados sao enviados ao NetBox como valores
  repetidos em lotes deduplicados de no maximo 100; a falha de qualquer lote
  aborta a selecao explicita.

As quatro rotas de criacao de VM (geral/direcionada e suas variantes SSE)
aceitam `sync_task_history`, com padrao `true`. Quando `false`, a etapa de VM
pula o unico agregado de task history porque uma etapa dedicada e a dona. Um
agregado degradado preserva as linhas reconciliadas, mas o REST standalone
responde HTTP 502; o SSE publica o resumo degradado da etapa de task history.

O campo `created` do resultado de task history e mantido por compatibilidade e
conta todas as linhas reconciliadas (criadas, atualizadas e inalteradas), nao
somente operacoes POST.

### Resultados degradados por etapa

As rotas de etapa por VM (`virtual-machines`, `virtual-disks`, `backups`,
`snapshots`, `interfaces` e `interfaces/ip-address`) escolhem um modo de selecao
pela forma como enderecam as VMs, conforme descrito em
[Selecao em execucoes por etapa](../sync/workflows.md#selecao-em-execucoes-por-etapa-propriedade-estrita-versus-tolerante).
Rotas que enderecam uma VM pelo caminho (`/{netbox_vm_id}/...`) falham de forma
fechada em uma VM cuja propriedade Proxmox nao pode ser resolvida. Rotas de lista
e de todo o ambiente (uma selecao `netbox_vm_ids`, `/all/create` e as etapas de
interface de todo o ambiente) descartam essa VM com um aviso, processam as demais
e reportam o descarte em vez de devolver HTTP 502:

- `snapshots/all/create` e `virtual-disks/create` (e suas variantes `/stream`)
  devolvem seu objeto de resultado com duas chaves extras quando uma VM foi
  descartada: `degraded: true` e `warnings: [{"netbox_vm_id": <int>, "reason":
  "<texto>"}]`. Ambas as chaves ficam ausentes em uma execucao limpa.
- `backups/all/create`, `interfaces/create` e `interfaces/ip-address/create`
  continuam devolvendo uma lista simples em uma execucao limpa. Quando degradadas
  devolvem `{"<etapa>": [...], "count": <int>, "warnings": [...], "degraded":
  true}`, onde `<etapa>` e `backups`, `vm_interfaces` ou `vm_ip_addresses`. A
  resposta de `interfaces/create` ja usava esse formato para falhas parciais de
  interface; agora tambem carrega `degraded: true`.
- As variantes `/stream` colocam as mesmas chaves `warnings` e `degraded` no
  `result` dos eventos `step` da etapa e `complete` final, ao lado de `count`.
  `virtual-machines/create/stream` faz o mesmo para uma VM selecionada
  descartada; `virtual-machines/create` continua devolvendo uma lista simples
  quando limpa e devolve `{"virtual_machines": [...], "count": <int>,
  "warnings": [...], "degraded": true}` quando uma VM selecionada foi descartada.
  As rotas por ID `/{netbox_vm_id}/create` permanecem estritas.
- `GET /full-update` e `GET /full-update/stream` agregam os avisos de todas as
  etapas, cada um com sua `phase`, na chave `warnings` de nivel superior e
  definem `degraded: true`.

Se todas as VMs selecionadas forem descartadas, a etapa ainda termina com sucesso
e um resultado vazio mais os avisos. Uma varredura de sidecar ilegivel, um ID de
VM invalido ou uma selecao que o NetBox nao devolve por completo continuam sendo
erro em todos os modos. As rotas de task-history mantem seu proprio contrato
(veja acima).

## Full Update

- `GET /full-update` - Executa sync de devices, storages, VMs, task history, discos, backups, snapshots, interfaces de node, interfaces de VM, IPs de VM, replications e backup routines.
- `GET /full-update/stream` - Variacao SSE.

As duas variantes de full-update enviam `sync_task_history=false` para a etapa
de VM e depois executam exatamente uma etapa dedicada de task history. O
override opcional `fetch_max_concurrency` precisa ser pelo menos 1.

Os tres endpoints de `virtual-disks` tambem aceitam o parametro opcional
`fetch_max_concurrency` para sobrescrever a largura do fetch de config de VM
Proxmox naquela requisicao.

## WebSocket

- `GET /` - WebSocket basico de contagem para testes de conectividade.
- `GET /ws/virtual-machines` - WebSocket para sincronizacao de VMs.
- `GET /ws` - WebSocket orientado por comandos para orquestracao de sync.

## Formato SSE

Todos os endpoints `/stream` retornam `Content-Type: text/event-stream` e emitem tres tipos de evento:

| Evento | Descricao |
|--------|-----------|
| `step` | Frame de progresso com `step`, `status`, `message`, `rowid` e `payload`. |
| `error` | Frame de erro com `step`, `status: "failed"`, `error` e `detail`. |
| `complete` | Frame final com `ok`, `message` e, opcionalmente, `result` ou `errors`. |

Headers:

- `Cache-Control: no-cache`
- `X-Accel-Buffering: no`

## Rotas Individual Sync (`/sync/individual`)

- `GET /sync/individual/node`
- `GET /sync/individual/vm`
- `GET /sync/individual/vm/{cluster_name}/{node}/{type}/{vmid}`
- `GET /sync/individual/cluster`
- `GET /sync/individual/interface`
- `GET /sync/individual/ip`
- `GET /sync/individual/disk`
- `GET /sync/individual/storage`
- `GET /sync/individual/snapshot`
- `GET /sync/individual/task-history`
- `GET /sync/individual/backup`
- `GET /sync/individual/replication`
- `GET /sync/individual/backup-routines`

## Rotas Extras (`/extras`)

- `GET /extras/bootstrap-status`

`GET /extras/bootstrap-status` retorna o ultimo status de bootstrap do NetBox
e seus warnings. As rotas de criacao e reconciliacao de custom fields do
Proxbox foram removidas; o estado de reflexao e armazenado somente nos sidecars
tipados do netbox-proxbox.

## Rotas de configuracao do plugin Proxbox

Estes handlers existem em `proxbox_api/routes/proxbox/__init__.py`, mas nao estao montados atualmente em `main.py`:

- `GET /netbox/plugins-config`
- `GET /netbox/default-settings`
- `GET /settings`

Para montar essas rotas, e preciso incluir esse router no startup da aplicacao.

Os handlers importam no proprio processo o modulo de settings Django do NetBox
e o pacote `netbox_proxbox`, entao so funcionam quando o backend compartilha um
ambiente Python com o NetBox. Um backend standalone (em seu proprio container ou
servico) nao consegue importar nenhum dos dois modulos. Por isso nenhuma rota
montada pode usar esses handlers como dependencia. `GET /sync/individual/cluster`
deixou de usar, e um teste de regressao verifica todas as rotas montadas. As
configuracoes de runtime chegam ao backend pelo plugin, atraves do settings
client.
