# Configuracao


## Política de execução interativa

O padrão exclusivo do processo é `PROXBOX_EXECUTION_MODE=rpc_only`; somente
`rpc_only` e `legacy` são aceitos. Configure `PROXBOX_EXECUTION_GENERATION` com
uma geração compartilhada, sem segredos. Sua ausência permite iniciar o
inventário, mas mantém a prontidão falsa. Configurações do plugin e flags do
endpoint não substituem esses valores; mudanças no ambiente não alteram a
política de uma aplicação já iniciada.

```dotenv
PROXBOX_EXECUTION_MODE=rpc_only
PROXBOX_EXECUTION_GENERATION=geracao-escolhida-pelo-operador
```

Consulte [Limite interativo exclusivo de RPC](../operations/interactive-rpc-boundary.md)
para compatibilidade legada, status local, encerramento e capacidades exigidas
dos componentes parceiros. Este exemplo não autoriza ativação em produção.

`proxbox-api` usa SQLite para configuracao local de bootstrap e dependencias em runtime.

## Localizacao do banco

- Arquivo SQLite padrao: `$XDG_DATA_HOME/proxbox/database.db` ou
  `~/.local/share/proxbox/database.db` fora de containers; imagens publicadas
  usam um fallback interno `/data/database.db` sem definir variavel do operador.
- `PROXBOX_DATABASE_PATH` seleciona outro caminho absoluto.
- `DATABASE_URL` mantem compatibilidade com URLs absolutas `sqlite`,
  `sqlite+pysqlite` e `sqlite+aiosqlite`. URLs relativas/em memoria e todo
  delimitador de query `?` literal sao recusados.
- Se ambas as variaveis estiverem presentes, devem resolver para o mesmo
  arquivo. Nao ha regra de precedencia nem fallback para o diretorio corrente.
- ORM: SQLModel.
- Um `.startup.lock` persistente e especifico do destino serializa probe WAL,
  criacao de tabelas, validacao completa dos schemas de buckets, reservas,
  metricas e bind de chave do auth-lockout e todas as migrations entre workers.
  O SQLite instala o busy timeout de cinco segundos antes de inspecionar ou
  negociar o modo WAL. Uma falha e fatal.
- Todo destino e comparado aos locais legados implicitos para impedir que um
  banco vazio reabra o bootstrap de chave. O override exato de um startup esta
  documentado no guia de operacoes.

Veja [Operacoes do banco de dados](../operations/database.md) para configuracao
em container e systemd, migracao segura, backup e troubleshooting de startup.
- Bloqueios isolados por credencial usam `auth_lockout_buckets` versionada junto
  com reservas independentes por token em `auth_lockout_reservations`. A
  expiracao da reserva altera capacidade sem apagar evidencia de crash; cada
  expiracao renovavel e limitada por deadline absoluto persistido para que um
  verificador travado nao retenha admissao. As
  linhas duraveis de falha usam particoes limitadas separadas de credencial e
  origem. A tabela legada `authlockout` permanece intacta para rollback, mas suas
  linhas ambiguas por IP nao sao importadas.

## Endpoint NetBox

A configuracao do endpoint NetBox e gerenciada por:

- `POST /netbox/endpoint`
- `GET /netbox/endpoint`
- `PUT /netbox/endpoint/{netbox_id}`
- `DELETE /netbox/endpoint/{netbox_id}`

Apenas um registro NetBox e permitido.

O modelo armazenado agora inclui:

- `token_version`: `v1` ou `v2`
- `token_key`: necessario para token v2, ignorado no token v1
- `token`: o segredo do token
- `verify_ssl`: controla a verificacao do certificado TLS em todas as chamadas HTTPS ao NetBox, incluindo buscas de runtime settings em `ProxboxPluginSettings`. Use `false` apenas em labs ou ambientes privados com certificados self-signed.
- `base_path`: o subcaminho de URL do NetBox, igual a configuracao `BASE_PATH`. O padrao e vazio, ou seja, o NetBox esta na raiz do dominio. A maioria das instalacoes mantem o padrao. Exemplo para `https://example.com/netbox/`: `netbox`.

### Exemplo de token NetBox v1

```json
{
  "name": "netbox-primary",
  "ip_address": "10.0.0.20",
  "domain": "netbox.local",
  "port": 443,
  "token_version": "v1",
  "token": "<NETBOX_API_TOKEN>",
  "verify_ssl": true
}
```

### Exemplo de token NetBox v2

```json
{
  "name": "netbox-secondary",
  "ip_address": "10.0.0.21",
  "domain": "netbox.local",
  "port": 443,
  "token_version": "v2",
  "token_key": "token-name",
  "token": "<NETBOX_API_TOKEN_SECRET>",
  "verify_ssl": true
}
```

## Endpoints Proxmox

Os registros de endpoint Proxmox sao gerenciados por:

- `POST /proxmox/endpoints`
- `GET /proxmox/endpoints`
- `GET /proxmox/endpoints/{endpoint_id}`
- `PUT /proxmox/endpoints/{endpoint_id}`
- `DELETE /proxmox/endpoints/{endpoint_id}`

Regras de autenticacao para create/update:

- Informe `password`, ou ambos `token_name` e `token_value`.
- `token_name` e `token_value` devem ser enviados juntos.
- Os nomes dos endpoints devem ser unicos.

Os campos opcionais do endpoint no banco `timeout`, `max_retries` e
`retry_backoff` herdam os valores efetivos de `ProxboxPluginSettings` quando
estao nulos. Valores explicitos no endpoint prevalecem, inclusive zero retries
ou zero retry backoff. Uma carga do banco sem endpoints, ou com valores
concretos em todos eles, nao faz requisicao de configuracoes ao plugin. Quando
a heranca e necessaria, uma unica busca de metadados limita a espera do chamador
assincrono a 0,5 segundo. Ela retorna aos valores padrao documentados sem
armazenar esse fallback temporario no cache. Metadados nunca fornecem a chave.
Cada aquisicao de credencial vinculada ao plugin usa autoridade privada atual
separada, inclusive para plaintext legado. O prazo dos metadados nao limita essa
autorizacao. Autoridade recusada ou ciphertext nao resolvido causa `503`; o
ciphertext nunca vira uma credencial do Proxmox. Um worker de metadados pode
continuar depois que o prazo do chamador termina.

### Template de nome do device de node

`node_device_name_template` controla o nome do Device do NetBox criado para
cada node Proxmox. O valor global em `ProxboxPluginSettings` usa `{node}` por
padrao; `PROXBOX_NODE_DEVICE_NAME_TEMPLATE` pode substitui-lo, e um valor nao
vazio no endpoint Proxmox tem a maior precedencia. Os placeholders permitidos
sao `{node}`, `{cluster}`, `{cluster_slug}` e `{endpoint}`. O template deve
conter `{node}` e nao aceita format specs, conversions, acesso a atributos ou
indices. O resultado deve ser DNS-safe, cada label pode ter no maximo 63
caracteres e o nome completo do Device no maximo 64 caracteres.
Quando o template contem `{endpoint}`, a criacao e a atualizacao do endpoint
validam o nome efetivo literal do endpoint; a requisicao e rejeitada em vez de
alterar ou gerar um slug silenciosamente. Uma atualizacao simultanea do nome do
endpoint e do template valida os novos valores em conjunto.

Por exemplo, `{node}.{cluster}.example.com` separa clusters que reutilizam o
mesmo nome curto de node. O Proxbox mantem o nome curto nos paths da API
Proxmox e na identidade tipada de sync. Quando o template muda, o sync renomeia
um nome curto legado ou um nome anteriormente gerenciado pelo Proxbox, mas
preserva nomes definidos pelo operador. A identidade do sync-state do Device
inclui ID do endpoint, cluster e node, portanto endpoints que expoem o mesmo
cluster e nome curto de node continuam distintos. Se um template fornecido pelo backend
falhar na validacao de sintaxe, o Proxbox registra um erro com o endpoint e o
template e usa `{node}` como fallback seguro. Se um template valido produzir um
nome invalido ou com mais de 64 caracteres para um node especifico, o Proxbox
pula a criacao ou renomeacao do Device desse node, registra um erro acionavel
por node e continua com os demais nodes. As VMs do node ignorado permanecem sem
Device e sao reportadas pelo tratamento existente de Device ausente. O plugin
Antes de aplicar qualquer renomeacao planejada, o Proxbox verifica todos os
nomes renderizados no site efetivo. Um nome pertencente ao mesmo Device e
seguro; um ocupante diferente faz somente o node em conflito ser ignorado, sem
aplicar parcialmente uma renomeacao anterior antes de detectar a colisao.
O plugin
do NetBox tambem valida os templates contra o inventario sincronizado.

### Campo `allow_writes`

`ProxmoxEndpoint.allow_writes` (boolean, padrao `false`) atua como um gate de confianca para os [Verbos Operacionais de VM](../api/http-reference.md#verbos-operacionais-de-vm). Quando `false`, qualquer `POST` para `/proxmox/{qemu|lxc}/{vmid}/{start,stop,snapshot,migrate}` retorna `403` com `reason="writes_disabled_for_endpoint"`, mesmo que a chave de API e o `X-Proxbox-Actor` sejam validos. O campo so pode ser alterado por administradores e e auditado via journal entry. Adicionado na migracao `0037_proxmoxendpoint_allow_writes`.

### Binding SSH para Cloud Image

Builds executaveis do Cloud Image Pipeline exigem
`access_methods="api_ssh"` e um binding persistido e completo de endpoint/node:
`ssh_target_node`, `ssh_host`, `ssh_username`, `ssh_port`,
`ssh_identity_file` e `ssh_known_host_fingerprint`. Configure todos os campos
do binding juntos ou deixe todos os campos opcionais ausentes; bindings
parciais sao rejeitados. O caminho da identidade deve resolver dentro de
`PROXBOX_SSH_KEY_DIR`, e o fingerprint deve usar a forma canonica OpenSSH
`SHA256:<43 caracteres base64>`.
`ssh_port` pode ser omitido no update, mas JSON `null` explicito e rejeitado
antes que uma falha `NOT NULL` possa chegar ao banco.

O `target_node` do request deve corresponder a `ssh_target_node`. Campos SSH
legados no request sao apenas assertions opcionais: eles nao podem redirecionar
a execucao, e divergencias sao rejeitadas antes de `ssh-keyscan` ou `ssh`. A
chave do servidor obtida pelo scan deve corresponder exatamente ao fingerprint
persistido. A execucao usa binarios OpenSSH absolutos com `-F none` e desabilita
ProxyCommand, ProxyJump e canonicalizacao de hostname; configuracao SSH do
operador nao pode redirecionar a conexao.

Planos executaveis de preflight usam HMAC com uma chave derivada de
`PROXBOX_ENCRYPTION_KEY`. Configure a mesma chave em todos os workers de
producao para validar o plano de cinco minutos entre workers e restarts. Sem a
chave, o modo de desenvolvimento usa uma seed local ao processo e invalida
planos pendentes quando o processo muda.

### Exemplo com senha

```json
{
  "name": "pve-lab-1",
  "ip_address": "10.0.0.10",
  "domain": "pve-lab-1.local",
  "port": 8006,
  "username": "root@pam",
  "password": "<PASSWORD>",
  "verify_ssl": false
}
```

### Exemplo com token

```json
{
  "name": "pve-lab-token",
  "ip_address": "10.0.0.11",
  "domain": "pve-lab-token.local",
  "port": 8006,
  "username": "root@pam",
  "token_name": "api-token",
  "token_value": "<TOKEN_VALUE>",
  "verify_ssl": true
}
```

### Privilegios minimos do papel Proxmox

O usuario/token usado pelo `proxbox-api` precisa de leitura em cluster,
datastore e VMs, alem do endpoint de leitura do guest-agent QEMU para que os
IPs das VMs sejam sincronizados com o NetBox.

Privilegios minimos:

| Privilegio             | Motivo                                                         |
|------------------------|----------------------------------------------------------------|
| `Datastore.Audit`      | Listar storages e ler status.                                  |
| `Sys.Audit`            | Ler status do cluster e dos nos.                               |
| `VM.Audit`             | Ler config, snapshots, backups e replicacao das VMs.           |
| `VM.Monitor`           | Necessario para `agent network-get-interfaces` no PVE 8.       |
| `VM.GuestAgent.Audit`  | Necessario para `agent network-get-interfaces` no PVE >= 9.    |

Criar ou atualizar um papel somente-leitura a partir de qualquer no:

```bash
pveum role add NetBoxReadOnly --privs \
  "Datastore.Audit,Sys.Audit,VM.Audit,VM.Monitor,VM.GuestAgent.Audit"

pveum role modify NetBoxReadOnly --privs \
  "Datastore.Audit,Sys.Audit,VM.Audit,VM.Monitor,VM.GuestAgent.Audit"
```

Vincular o papel ao usuario/token na raiz, com propagacao:

```bash
pveum acl modify / --users netbox@pam --roles NetBoxReadOnly --propagate 1
```

!!! warning "PVE 9 separou `VM.GuestAgent.*`"

    O Proxmox VE 9 introduziu privilegios separados `VM.GuestAgent.Audit`,
    `VM.GuestAgent.FileRead`, `VM.GuestAgent.FileWrite`,
    `VM.GuestAgent.FileSystemMgmt` e `VM.GuestAgent.Unrestricted`. Um papel
    criado no PVE 8 (ou copiado de `PVEAuditor`) **nao** inclui
    `VM.GuestAgent.Audit`, e `agent network-get-interfaces` retorna HTTP 403.
    Sintoma: as VMs sincronizam, mas os IPs delas nao aparecem no NetBox. A
    correcao e adicionar `VM.GuestAgent.Audit` ao papel.

## Comportamento de sessoes em runtime

- A sessao NetBox e derivada do endpoint NetBox armazenado.
- O valor `verify_ssl` do endpoint NetBox tambem e usado nas buscas de plugin settings, entao certificados self-signed funcionam de forma consistente quando a verificacao esta desabilitada.
- As sessoes Proxmox usam por padrao registros de endpoint do banco local.
- A aquisicao de sessoes Proxmox aceita somente a fonte de endpoints do banco de dados local. Requisicoes com `source=netbox` falham com HTTP 422 e `detail.reason=netbox_proxmox_credentials_unavailable`, pois o serializer de endpoints do plugin nunca retorna senhas nem valores de token do Proxmox.
- `ProxmoxSessionsDep` usa aquisicao estrita de todos os endpoints. As leituras agregadas do resumo de firewall e dos modelos de CPU do datacenter usam aquisicao parcial: os dados dos endpoints saudaveis mantem o corpo como lista no nivel superior, enquanto `X-Proxbox-Endpoint-Errors` fornece a quantidade limitada de falhas e ate 20 IDs de endpoint, sem nomes ou mensagens. A falha de todos os endpoints continua retornando erro HTTP.

## Resolucao de tunaveis em runtime

A maioria dos tunaveis em runtime resolvem agora na ordem **variavel de ambiente > `ProxboxPluginSettings` (pagina de configuracoes do plugin no NetBox) > padrao embutido**, via `proxbox_api/runtime_settings.py`. O TTL do cache de configuracoes e de 5 minutos, entao mudancas feitas na pagina de configuracoes do plugin entram em efeito no proximo run de sync sem precisar reiniciar o backend. Definir uma variavel de ambiente continua funcionando como override; deixa-la em branco torna a pagina de configuracoes do plugin a fonte autoritativa.

Algumas variaveis permanecem somente em nivel de processo porque sao lidas antes da conexao com o NetBox existir ou sao infraestrutura exclusiva do operador: `PROXBOX_BIND_HOST`, `UVICORN_WORKERS`, `PROXBOX_DATABASE_PATH`, o `DATABASE_URL` SQLite, `PROXBOX_ALLOW_FRESH_DATABASE_WITH_LEGACY`, `PROXBOX_RATE_LIMIT`, `PROXBOX_AUTH_LOCKOUT_THRESHOLD`, `PROXBOX_AUTH_LOCKOUT_SOURCE_THRESHOLD`, `PROXBOX_AUTH_LOCKOUT_WINDOW_SECONDS`, `PROXBOX_AUTH_LOCKOUT_MAX_BUCKETS`, `PROXBOX_AUTH_LOCKOUT_MAX_IN_FLIGHT`, `PROXBOX_AUTH_LOCKOUT_MAX_GLOBAL_IN_FLIGHT`, `PROXBOX_AUTH_LOCKOUT_VERIFICATION_MAX_SECONDS`, `PROXBOX_AUTH_MAX_ACTIVE_KEYS`, `PROXBOX_AUTH_LOCKOUT_HMAC_KEY` / `PROXBOX_AUTH_LOCKOUT_HMAC_KEY_FILE`, `PROXBOX_TRUSTED_PROXIES`, `PROXBOX_ENCRYPTION_KEY` / `PROXBOX_ENCRYPTION_KEY_FILE`, `PROXBOX_STRICT_STARTUP`, `PROXBOX_SKIP_NETBOX_BOOTSTRAP`, `PROXBOX_GENERATED_DIR`, `PROXBOX_RUNTIME_CODEGEN_ENABLED`, `PROXBOX_CORS_EXTRA_ORIGINS` e `PROXBOX_GUEST_AGENT_TIMEOUT`. As demais mapeiam 1:1 para campos de `ProxboxPluginSettings` e podem ser editadas pela pagina de configuracoes do plugin no NetBox.

## Variaveis de ambiente

| Variavel | Padrao | Descricao |
|----------|--------|-----------|
| `PROXBOX_DATABASE_PATH` | nao definido | Caminho absoluto opcional do SQLite operacional. Caminhos relativos sao recusados e o servico nunca usa o diretorio corrente como fallback. |
| `DATABASE_URL` | nao definido | Entrada compativel para URL SQLite local absoluta, como `sqlite:////var/lib/proxbox-api/database.db`. Se usada com `PROXBOX_DATABASE_PATH`, ambas devem selecionar o mesmo arquivo. Queries e `?` literal sao recusados. |
| `UVICORN_WORKERS` | padrao da imagem `1`; producao pode alterar | Contagem usada pelo entrypoint raw. Deve ser explicitamente `1` no recovery isolado de banco novo. |
| `PROXBOX_ALLOW_FRESH_DATABASE_WITH_LEGACY` | nao definido | Override sensivel com valor exato `1` para um startup auditado de control plane novo enquanto outro banco legado existe. Pare os workers, defina `UVICORN_WORKERS=1`, isole trafego, registre a primeira chave, remova o override e restaure workers. Um marcador duravel impede reuso. |
| `PROXBOX_NETBOX_TIMEOUT` | `120` | Timeout da API NetBox em segundos. Aplicado ao `netbox-sdk` e as requisicoes internas. |
| `PROXBOX_NETBOX_MAX_RETRIES` | `5` | Numero de tentativas para falhas transientes do NetBox. |
| `PROXBOX_NETBOX_RETRY_DELAY` | `2.0` | Delay inicial, em segundos, para retries do NetBox. |
| `PROXBOX_NETBOX_MAX_CONCURRENT` | `1` | Maximo de requisicoes simultaneas ao NetBox. Mantenha baixo (1-2) para evitar agotar o pool de conexoes PostgreSQL do NetBox. |
| `PROXBOX_VM_SYNC_MAX_CONCURRENCY` | `4` | Maximo de fetches concorrentes de configuracao de VM Proxmox durante o sync de VMs e discos. |
| `PROXBOX_GUEST_AGENT_TIMEOUT` | `15` | Timeout por chamada (segundos, intervalo 1-600) para a requisicao `network-get-interfaces` do guest-agent QEMU. Guests com muitas interfaces (VRRP/alias) podem demorar a enumerar; aumente este valor se as buscas de interface via guest-agent expirarem. Somente variavel de ambiente (sem configuracao no plugin NetBox); reinicio necessario apos alteracao. |
| `PROXBOX_CEPH_TASK_TIMEOUT` | `300` | Espera total maxima por uma tarefa Ceph submetida ao Proxmox (faixa 1-3600). Mapeia para `ProxboxPluginSettings.ceph_task_timeout`; um valor imutavel limita cada chamada de status e sleep. |
| `PROXBOX_CEPH_TASK_POLL_INTERVAL` | `1` | Intervalo entre consultas de status da tarefa Ceph (faixa 0,1-60). Mapeia para `ProxboxPluginSettings.ceph_task_poll_interval` e e limitado ao timeout da tarefa. |
| `PROXBOX_CEPH_RUN_LEASE_SECONDS` | `360` | Lease duravel e renovavel do run Ceph (faixa 1-3600). Mapeia para `ProxboxPluginSettings.ceph_run_lease_seconds` e e persistido no run para que mudancas posteriores nao alterem heartbeat ou recuperacao em curso. A cadencia do heartbeat independe do polling do provider. |
| `PROXBOX_NETBOX_WRITE_CONCURRENCY` | `8` (sync de VM, discos) / `4` (snapshots) | Maximo de operacoes concorrentes de escrita no NetBox. O padrao varia por servico de sync. A reconciliacao de task history usa requisicoes bulk limitadas em vez de dispatch de escrita por VM. |
| `PROXBOX_PROXMOX_FETCH_CONCURRENCY` | `8` (maioria dos fluxos) / `4` (task-history) | Maximo de operacoes concorrentes de leitura no Proxmox. O padrao varia por servico de sync. |
| `PROXBOX_SESSION_ACQUIRE_CONCURRENCY` | `8` | Maximo de aberturas concorrentes de sessoes Proxmox na aquisicao parcial multi-endpoint. Mapeia para `ProxboxPluginSettings.session_acquire_concurrency` e tem limite minimo de 1. |
| `PROXBOX_FETCH_MAX_CONCURRENCY` | `8` | Override legado de concorrencia usado por alguns entrypoints de sync. |
| `PROXBOX_RATE_LIMIT` | `300` | Maximo de requisicoes por minuto por endereco IP. |
| `PROXBOX_AUTH_LOCKOUT_THRESHOLD` | `5` | Falhas permitidas por bucket composto de origem/credencial. Intervalo 1-100; valor invalido interrompe o startup. |
| `PROXBOX_AUTH_LOCKOUT_SOURCE_THRESHOLD` | `50` | Falhas permitidas entre todas as credenciais apresentadas por uma origem normalizada. Intervalo 1-100000. |
| `PROXBOX_AUTH_LOCKOUT_WINDOW_SECONDS` | `300` | Janela fixa de falhas/bloqueio em segundos. Intervalo 1-86400; valor invalido interrompe o startup. |
| `PROXBOX_AUTH_LOCKOUT_MAX_BUCKETS` | `10000` | Maximo total de linhas duraveis de falha, dividido em particoes independentes de credencial/origem. Intervalo 2-1000000. Falhas sem chave alocam somente linhas de origem. A admissao sempre usa o pool normal por origem/global e nao depende de linha de falha livre. Na saturacao, a linha expirada segura mais antiga e removida primeiro; uma rejeicao que nao pode ser persistida falha fechada e avanca a contabilidade agregada limitada. |
| `PROXBOX_AUTH_LOCKOUT_MAX_IN_FLIGHT` | `32` | Concorrência bcrypt separada por bucket. Intervalo 1-1024; esgotamento é pressão transitória e nunca incrementa falhas. |
| `PROXBOX_AUTH_LOCKOUT_MAX_GLOBAL_IN_FLIGHT` | `256` | Concorrência bcrypt global entre workers, imposta atomicamente pelas reservas compartilhadas. Intervalo 1-4096; pares distintos de origem/chave não a contornam. |
| `PROXBOX_AUTH_LOCKOUT_VERIFICATION_MAX_SECONDS` | `180` | Lifetime absoluto de um verificador bcrypt admitido. Intervalo 0.1-3600 segundos. Heartbeats não passam do deadline persistido; a capacidade é recuperada e resultados tardios são descartados, embora a thread possa consumir CPU até o bcrypt retornar. |
| `PROXBOX_AUTH_MAX_ACTIVE_KEYS` | `32` | Maximo de hashes de chaves de API ativas examinados por uma requisicao. Intervalo 1-1024. Criacao/reativacao autenticadas nao ultrapassam o teto. O startup avisa sobre banco legado acima do limite e o recovery examina somente as chaves mais antigas dentro do bound. |
| `PROXBOX_AUTH_LOCKOUT_HMAC_KEY` | não definido | Chave explícita opcional para identidades opacas; mínimo de 32 bytes. Quando ausente, o proxbox-api publica atomicamente um arquivo privado irmão por meio de arquivo temporário no mesmo diretório, flush/fsync, `os.replace` e fsync do diretório pai. Mantenha a fonte estável durante rotações da chave de criptografia. |
| `PROXBOX_AUTH_LOCKOUT_HMAC_KEY_FILE` | `<banco>.auth-lockout.key` | Caminho opcional para a chave de identidade criada/lida automaticamente. O arquivo não pode ter permissões para grupo/outros e deve compartilhar o armazenamento durável do SQLite. Depois do bind do fingerprint não secreto, o startup fixa o material verificado na memória; perda/substituição é fatal no próximo startup, e mutação do arquivo após startup não altera identidades vivas. Use recovery offline `proxbox-auth-lockout rebind-key`. |
| `PROXBOX_TRUSTED_PROXIES` | vazio em raw/Granian/comandos customizados; `127.0.0.1/32` na topologia nginx distribuida | CIDRs/IPs de proxies reversos confiaveis, separados por virgula. Entradas invalidas interrompem o startup. Somente esses peers podem fornecer `X-Forwarded-For`, e confianca nunca ignora autenticacao ou bloqueio. A imagem nginx adiciona o hop loopback apenas ao iniciar supervisor/nginx; comandos customizados mantem o padrao vazio. Deployments externos devem configurar os CIDRs exatos dos peers e manter a porta privada. Execute Uvicorn/FastAPI CLI com `--no-proxy-headers`; os entrypoints distribuidos ja fazem isso. |
| `PROXBOX_ENABLE_CLOUD_IMAGE_EXECUTION` | nao definido | Quando `1`, `true` ou `yes`, permite execucao SSH remota no Cloud Image Pipeline. Desabilitado por padrao. Mantenha ausente/falso em staging e producao ate o netbox-packer possuir e validar seu contrato real de consumidor; a fixture consumer-shaped local pertence ao produtor e nao remove este HOLD. |
| `PROXBOX_BACKUP_BATCH_SIZE` | `5` | Tamanho do lote de sync de backups. Reduza para diminuir a pressao de escrita no NetBox. |
| `PROXBOX_BACKUP_BATCH_DELAY_MS` | `200` | Delay em milissegundos entre lotes de backup; `0` desabilita o delay. |
| `PROXBOX_BULK_BATCH_SIZE` | `50` | Tamanho do lote para requisicoes em massa relacionadas a VMs (volumes, backups). |
| `PROXBOX_BULK_BATCH_DELAY_MS` | `500` | Delay em milissegundos entre lotes em massa; `0` desabilita o delay. |
| `PROXBOX_NETBOX_GET_CACHE_TTL` | `60` | TTL em segundos do cache de GETs no NetBox. `0` desabilita o cache. |
| `PROXBOX_NETBOX_GET_CACHE_MAX_ENTRIES` | `4096` | Maximo de entradas armazenadas no cache de GETs do NetBox antes de eviccao LRU. |
| `PROXBOX_NETBOX_GET_CACHE_MAX_BYTES` | `52428800` (50 MiB) | Tamanho total maximo em bytes do cache de GETs do NetBox. |
| `PROXBOX_DEBUG_CACHE` | nao definido | Quando `1`, `true` ou `yes`, emite logs detalhados de hit/miss/evict do cache. |
| `PROXBOX_GENERATED_DIR` | `$XDG_DATA_HOME/proxbox/generated/proxmox` | Override do diretorio de saida da CLI geradora de schema (`proxbox-schema generate`). |
| `PROXBOX_RUNTIME_CODEGEN_ENABLED` | `false` | Opt-in de processo exclusivo para desenvolvimento. Quando falso, os endpoints HTTP de geracao e atualizacao nao existem, e o registro de rotas, a descoberta e a renderizacao Pydantic usam somente schemas incluidos. A producao deve manter essa opcao desabilitada, pois sidecars de proveniencia detectam corrupcao, mas nao autenticam arquivos gravaveis pelo mesmo usuario do sistema operacional. |
| `PROXBOX_CORS_EXTRA_ORIGINS` | (vazio) | Lista de origens CORS extras, separadas por virgula. |
| `PROXBOX_EXPOSE_INTERNAL_ERRORS` | nao definido | Quando `1`, `true` ou `yes`, respostas HTTP 500 incluem detalhes internos da excecao. |
| `PROXBOX_STRICT_STARTUP` | nao definido | Quando `1`, `true` ou `yes`, falha no mount de rotas Proxmox geradas interrompe o startup. |
| `PROXBOX_SKIP_NETBOX_BOOTSTRAP` | nao definido | Quando `1`, `true` ou `yes`, nao cria o cliente NetBox padrao no startup. |
| `PROXBOX_ENCRYPTION_KEY` | nao definido | Chave secreta para criptografar credenciais em repouso. Veja [Criptografia de credenciais](#criptografia-de-credenciais) abaixo. |
| `PROXBOX_ENCRYPTION_KEY_FILE` | nao definido | Caminho opcional para arquivo local usado somente quando env e configuracao do plugin estao vazias. O fallback padrao e `<repo_root>/data/encryption.key`. |
| `PROXBOX_ALLOW_PLAINTEXT_CREDENTIALS` | nao definido | Permite explicitamente writes de credenciais sem chave. Desligado por padrao: startup e operacoes sem credencial continuam disponiveis, mas writes de credenciais falham fechado. Use apenas em lab isolado. |

### Tratando erros de NetBox sobrecarregado

Quando o pool de conexoes PostgreSQL do NetBox esta saturado, o proxbox-api retorna erros `netbox_overwhelmed`. Para mitigar:

1. **Reduza a concorrencia**: Defina `PROXBOX_NETBOX_MAX_CONCURRENT=1` para serializar requisicoes
2. **Aumente os retries**: Mais tentativas com delays maiores dao tempo ao NetBox para recuperar
3. **Estenda o TTL do cache**: Use `PROXBOX_NETBOX_GET_CACHE_TTL=300` para reduzir fetches redundantes

A logica de retry aplica backoff agressivo (ate 30 segundos) quando erros de sobrecarga sao detectados.

## Comportamento de CORS

- Origens sao montadas a partir de endpoints NetBox mais origens de desenvolvimento padrao.
- Metodos sao liberados para todos (`allow_methods=["*"]`).

## Criptografia de credenciais

O proxbox-api armazena tokens de API do NetBox e senhas/tokens do Proxmox em um banco SQLite local. Quando uma chave de criptografia esta configurada, esses campos sao criptografados em repouso usando **Fernet** (AES-128-CBC com HMAC-SHA256).

### Ordem de resolucao da chave

O proxbox-api resolve a chave de criptografia na seguinte ordem de prioridade:

1. **Variavel de ambiente `PROXBOX_ENCRYPTION_KEY`** — prioridade maxima, aplicada imediatamente no startup.
2. **`ProxboxPluginSettings.encryption_key`** — obtida pela autoridade privada de runtime vinculada ao cliente de servico NetBox padrao. Cada aquisicao da raiz exige uma nova resposta autorizada. Metadados comuns nao selecionam essa fonte.
3. **Arquivo local** — `PROXBOX_ENCRYPTION_KEY_FILE`, ou o padrao `<repo_root>/data/encryption.key`. A selecao inicial pode usar essa chave independente do operador quando a fonte do plugin estiver indisponivel. Ela nao substitui uma fonte do plugin ja selecionada e depois revogada.
4. **Nenhuma** — nenhuma fonte configurada. Operacoes sem credencial continuam disponiveis, mas writes de credenciais sao recusados, exceto quando `PROXBOX_ALLOW_PLAINTEXT_CREDENTIALS` habilita explicitamente armazenamento plaintext apenas para lab. Um log `CRITICAL` e emitido. Uma autoridade do plugin recusada e um erro, nao este estado.

### Autorizacao das configuracoes de runtime

O endpoint de runtime do plugin exige um superusuario ativo e autenticado ou
a autorizacao explicita por usuario `can_access_sensitive_data=True`.
Essa autorizacao inicia como `False`. Somente superusuarios ativos e
autenticados podem conceder ou revogar a autorizacao. Permissoes de visualizacao
ou alteracao de modelos e o atributo staff nao permitem acesso sensivel.

Use uma conta de servico sem privilegios de superusuario, provisionada pelo
operador e com autorizacao explicita, quando o backend precisar obter a chave
do plugin. Preserve as permissoes de objetos exigidas, incluindo acesso de
visualizacao ao registro de configuracoes do plugin. Nao crie tokens pelo
fluxo de exportacao do navegador nem substitua o token por outro usuario.
A autorizacao nao concede acesso ao provedor de segredos nem permite alteracoes
na infraestrutura.

O cliente consulta `/api/plugins/proxbox/settings/runtime/` primeiro.
Somente HTTP 404 permite compatibilidade com `/api/plugins/proxbox/settings/`.
Essa resposta de metadados nunca fornece uma chave, mesmo quando um serializer
antigo a inclui. HTTP 401, 403, falhas de transporte e outros erros de runtime
retornam nenhum payload e nao acionam o fallback. As duas requisicoes
compartilham um prazo para distribuir os timeouts. A criacao do cliente consome
esse prazo, e o fallback recebe somente o tempo restante. Isso nao limita a
duracao real do trabalho bloqueante: DNS sincrono, criacao e leitura da resposta
podem levar mais tempo. Todos os resultados comuns de configuracao,
caches e overrides por thread removem a raiz, inclusive respostas de runtime
bem-sucedidas.

Leituras comuns da politica de runtime tambem exigem a permissao de modelo
`view_proxboxpluginsettings`. O cliente distingue HTTP 401/403 de falhas
transitorias de transporte. Quando a autorizacao e negada depois de uma leitura
bem-sucedida, a ultima politica conhecida permanece autoritativa. Quando a
autorizacao e negada antes de qualquer leitura bem-sucedida, callers sensiveis a
SSRF recebem defaults estritos (`allow_private_ips=false` sem ranges permitidos
implicitos), e `/health` retorna HTTP 503 com uma instrucao sem segredos para
conceder `view_proxboxpluginsettings`. Um waiter com prazo limitado e sem
politica anterior tambem usa o fallback SSRF estrito. Enquanto essa recusa no
inicio mantiver a prontidao em HTTP 503, cada probe de prontidao solicita uma
atualizacao ao single-flight existente do processo. O cache de falha de dez
segundos limita a frequencia dessas tentativas, e o budget especifico da
requisicao de prontidao e de um segundo. Assim, conceder a permissao pode
restaurar a prontidao somente por probes, sem trafego da aplicacao nem restart.
Requisicoes de
configuracoes nunca seguem redirects com o token do NetBox e rejeitam corpos de
resposta maiores que 4 MiB.

A autoridade privada usa entradas imutaveis do cliente de servico NetBox padrao.
Ela nao cria uma nova sessao que precisa descriptografar credenciais para obter
a propria raiz. Cada criptografia, descriptografia, aquisicao de Fernet e
assinatura derivada da raiz do plugin exige uma nova resposta HTTP 200 com chave
nao vazia. A resposta comprova a autorizacao sensivel atual e a visualizacao do
registro exato de configuracoes. Nao existe cache de autorizacao positiva nem
compartilhamento da autorizacao por lote. Cada aquisicao usa timeout de socket de
dois segundos e uma janela separada de dois segundos para aceitar o resultado.
Uma leitura nao inicia depois desse prazo, e uma resposta concluida depois dele
e recusada. Essas verificacoes nao interrompem DNS sincrono ou uma leitura em
andamento. A duracao bloqueante pode ultrapassar dois segundos. Cancelar o
chamador assincrono nao termina seu worker. Redirecionamentos, respostas comprimidas,
corpos grandes demais, chaves invalidas e falhas de transporte sao recusados com
erro fixo. Consumidores assincronos devem executar essa autoridade sincrona fora
do event loop, sem mover a sessao do banco para o worker.

Invalidacao de clientes, mudancas de conexao e liberacao do ultimo proprietario
de lifespan aposentam a geracao vinculada e limpam referencias da chave derivada
e Fernet. Respostas atrasadas nao podem restaurar material aposentado. A fonte
do plugin fica bloqueada ate um reset explicito do cache de criptografia e nova
selecao do cliente padrao. Ela nao troca silenciosamente para outro NetBox,
chave de ambiente ou local, armazenamento plaintext ou seed de desenvolvimento.
Chaves independentes do operador mantem seu proprio cache.

No startup frio, um token NetBox criptografado sob uma raiz indisponivel do
plugin nao pode autenticar a requisicao que obteria essa mesma raiz. O backend
recusa esse bootstrap circular antes de criar o cliente. Provisione uma chave
independente pelo mecanismo de segredos da implantacao. Nao use uma raiz antiga
ou o token de outro usuario como excecao de bootstrap.

AVISO: A chave de criptografia e uma credencial administrativa. Proteja-a pelo
mecanismo de segredos da implantacao. Verificacoes atuais impedem uma nova
aquisicao da raiz do plugin depois da revogacao. Elas nao recuperam bytes ja
retornados, nao apagam todas as copias da memoria Python e nao cancelam uma
operacao criptografica ja admitida. Essa politica de fonte nao estabelece a
autorizacao do chamador para todas as rotas do backend. Revogacao nao autoriza
implantacao, rotacao de chaves ou remocao de dados historicos.

### Definindo a chave

Gere uma chave segura:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Defina via variavel de ambiente:

```bash
export PROXBOX_ENCRYPTION_KEY="<cole a chave aqui>"
```

Ou defina na pagina de configuracoes do plugin no NetBox em **Encryption** → **Encryption key**.

### Atestacao do status de criptografia

`GET /admin/encryption/status` retorna `configured` e `source` junto com a atestacao de rotacao de chave usada pelo netbox-proxbox. `attestation_version` e `1`. `active_key_source` identifica de forma fiel a fonte que forneceu a chave ativa (`env`, `plugin` ou `local`), ou e `null` quando nenhuma chave esta configurada. A rotacao da chave do plugin aceita somente as fontes independentes `env` e `local`; ela rejeita `plugin` e `null`. `encrypted_credentials_verified` e `true` somente quando toda credencial armazenada com prefixo `enc:` pode ser descriptografada com a chave ativa. Um conjunto vazio de credenciais criptografadas e considerado verificado. O campo e `false` quando qualquer ciphertext nao pode ser descriptografado ou quando existe ciphertext sem uma chave ativa. O plugin tambem exige que esse campo seja o booleano literal `true`. A resposta nunca contem material de chave nem valores de credenciais.

### Compatibilidade retroativa

Se as credenciais ja estavam armazenadas em texto puro antes da criptografia ser ligada, elas continuam funcionando — `decrypt_value` retorna o valor inalterado quando nenhum prefixo `enc:` esta presente. Elas sao recriptografadas na proxima vez que o endpoint for salvo.

Se a chave de criptografia mudar depois das credenciais ja terem sido criptografadas, o proxbox-api emite um warning e retorna o ciphertext bruto (inutilizavel como credencial). Salve cada endpoint novamente com as credenciais corretas apos a rotacao da chave.

## OpenTelemetry

Todas as aplicações Python deste repositório usam `fastapi[standard]==0.168.3`, incluindo o backend, o agente Firecracker e o mock Proxmox independente. O FastAPI registra traces HTTP nativos, métricas de requisições, logs de validação/erros e traces e logs de WebSocket. Este projeto público não configura nenhum endpoint de coletor. A exportação automática nativa fica desativada por padrão. Ela exige uma ativação explícita e um endpoint OTLP HTTP/protobuf escolhido pelo operador antes da inicialização:

O backend aceita `opentelemetry-api>=1.45.0,<1.46` e `opentelemetry-sdk>=1.45.0,<1.46`, a faixa aceita pela versão fixada do `proxmox-sdk`. O mock independente aceita `opentelemetry-api>=1.44.0` e `opentelemetry-sdk>=1.44.0`. Eles preferem os namespaces públicos de logging das versões atuais e mantêm compatibilidade protegida com os namespaces legados das versões anteriores aceitas. O projeto não importa módulos `_internal` do OpenTelemetry. O CI verifica o piso declarado 1.45.0 do backend e as versões mais novas permitidas pelos metadados do pacote. Esses testes do wheel são executados independentemente do arquivo de lock.

```sh
export FASTAPI_OTEL_AUTO_CONFIGURE=true
export OTEL_SERVICE_NAME=proxbox-api
export OTEL_EXPORTER_OTLP_ENDPOINT=https://collector.example.com
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
```

Estes são exemplos escolhidos pelo operador, não valores padrão da aplicação. Configurar somente o endpoint não ativa a exportação automática nativa. Também é possível passar `telemetry={"auto_configure": True}` à fábrica; um valor explícito falso prevalece sobre `FASTAPI_OTEL_AUTO_CONFIGURE=true`. Provedores configurados pelo chamador continuam permitindo instrumentação sem configuração automática nativa. Escolha um `OTEL_SERVICE_NAME` distinto para processos separados do agente e do mock. O endpoint base recebe `/v1/traces`, `/v1/metrics` e `/v1/logs`; as variáveis de endpoint específicas de cada sinal substituem a URL correspondente. `OTEL_TRACES_EXPORTER=none`, `OTEL_METRICS_EXPORTER=none` e `OTEL_LOGS_EXPORTER=none` desativam exportações individuais. Sem variáveis de endpoint, não ocorre exportação remota. Proteja credenciais em `OTEL_EXPORTER_OTLP_HEADERS` pelo mecanismo de segredos da implantação.

`OTEL_SDK_DISABLED=true` desativa a configuração automática nativa e os quatro controles nativos (`auto_configure`, `tracing`, `metrics` e `logs`) em uma cópia interna antes da criação da aplicação. O mapeamento do chamador não é alterado. Um provedor SDK de trace, métrica ou log selecionado explicitamente ou já definido globalmente mantém sua identidade e continua sob responsabilidade do chamador. A aplicação não emite telemetria de requisição por esses provedores enquanto o SDK está desativado. Os processadores de privacidade ainda são registrados uma vez nos provedores SDK selecionados de trace e log para que emissões posteriores do chamador usem a política de privacidade limitada por escopo. Esse registro não ativa sinais nativos nem cria um provedor implícito.

Cada fábrica aceita o parâmetro opcional e exclusivo por palavra-chave `telemetry`. Quando outra biblioteca já gerencia a exportação por ambiente, use `telemetry={"auto_configure": False}` para evitar exportação duplicada; a instrumentação nativa continua usando os provedores configurados. Passe `tracer_provider`, `meter_provider` e `logger_provider` explícitos quando necessário. O chamador encerra esses provedores; o FastAPI descarrega seus próprios componentes de exportação ao terminar o lifespan. Não adicione `FastAPIInstrumentor` nem instrumentação ASGI em torno destas aplicações. Os provedores globais são compartilhados pelo processo; aplicações montadas não têm garantia de configuração independente.

Antes de o FastAPI adicionar exportadores nativos, o projeto registra processadores de privacidade do SDK. Os spans mantêm templates de rota, método e status, mas substituem o caminho concreto e a query por `REDACTED`. Os logs nativos preservam tipo de exceção, evento e correlação, removendo mensagens e stack traces arbitrários. Não ocorre captura nativa de corpo ou cabeçalhos. Provedores existentes são preservados. A redação de span ocorre quando um span do escopo FastAPI inicia; portanto, um processador exportador instalado antes ainda recebe o span concluído e redigido. Processadores de log executam na ordem de registro: instale um exportador do chamador depois da criação da aplicação ou registre `ExceptionPrivacyProcessor` antes de um exportador anterior. Registros já observados por um exportador de log anterior não podem ser saneados retroativamente. Provedores personalizados sem a interface de processadores do SDK também exigem redação pelo chamador. A proteção não altera o logger operacional existente nem configura instrumentação de terceiros.

Consulte [OpenTelemetry do FastAPI](https://fastapi.tiangolo.com/advanced/opentelemetry/) para configurações nativas de sinais e provedores.
