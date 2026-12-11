# Fluxos de Sincronizacao

Esta pagina explica os principais fluxos de sincronizacao entre Proxmox e NetBox.

## Fluxo de Full Update

Endpoint HTTP:

- `GET /full-update`

Ordem atual de execucao:

1. Sincroniza os nodes Proxmox para devices do NetBox.
2. Sincroniza storages Proxmox para registros de storage do plugin NetBox.
3. Sincroniza as VMs Proxmox para VMs do NetBox.
4. Sincroniza task history.
5. Sincroniza discos virtuais das VMs descobertas.
6. Sincroniza backups das VMs.
7. Sincroniza snapshots das VMs.
8. Sincroniza interfaces de node e enderecos IP.
9. Sincroniza interfaces das VMs.
10. Sincroniza IPs das VMs e a primary IP.
11. Sincroniza jobs de replicacao entre clusters Proxmox.
12. Sincroniza backup routines (configuracoes de backups agendados).

A variacao em `GET /full-update/stream` emite os mesmos estagios via Server-Sent Events.

### Clusters nativos vinculados ao endpoint

Antes de criar ou atualizar um cluster nativo do NetBox, a sincronizacao chama
`POST /api/plugins/proxbox/endpoints/proxmox/{id}/sync-cluster/` no endpoint
Proxmox exato do NetBox. O plugin estabelece a relacao entre endpoint, cluster
nativo, registro de acompanhamento Proxmox e sidecar tipado em uma unica
transacao. Depois, o backend atualiza os metadados nativos pela chave primaria
retornada. O contrato vale para atualizacoes completas, sincronizacao individual
de cluster e node e criacao de dependencias de VM, nos modos cluster e standalone.

Uma relacao existente continua sendo a autoridade apos renomear o cluster
Proxmox ou repetir uma sincronizacao. Nomes iguais em endpoints diferentes nao
autorizam compartilhar um cluster nativo. Se as restricoes de nome e localizacao
do NetBox impedirem criar um cluster separado, a sincronizacao informa um
conflito e nao atualiza o cluster de outro endpoint. Corrija o inventario ou a
localizacao conflitante antes de repetir.

Os IDs de endpoint do backend e do NetBox pertencem a espacos independentes.
A sincronizacao verifica a origem da sessao e confirma host e porta antes de
selecionar o endpoint do plugin. Identidade ausente, hosts conflitantes,
correspondencias duplicadas, endpoints desativados ou resposta invalida da acao
interrompem as escritas de cluster. Nao existe fallback por nome ou por
endpoint unico. A omissao de site ou tenant preserva a localizacao existente; a
sincronizacao normal de dependencias envia os IDs resolvidos quando disponiveis.

Uma versao do netbox-proxbox sem a acao `sync-cluster` (anterior a 0.0.31rc2)
nao consegue criar nem fazer o claim de um cluster. Antes do claim, a
sincronizacao envia um GET sem cache e sem redirecionamento para a URL da acao.
Somente um HTTP 404 com corpo HTML prova que a rota nao existe; qualquer outra
resposta, incluindo um 404 JSON, mantem o claim atomico. Quando a rota nao
existe, a sincronizacao adota um cluster nativo existente somente para leitura,
pelos registros de acompanhamento do plugin que pertencem a cada endpoint. Toda
leitura desse caminho ignora os caches. O token NetBox do backend precisa
pertencer a um superusuario, comprovado quando o proprio usuario corresponde a
`is_superuser=true` e nao corresponde a `is_superuser=false`, para que os
registros lidos sejam o conjunto completo. O endpoint e resolvido de novo a
partir de uma pagina completa e precisa ser o mesmo endpoint ativo com a mesma
identidade de transporte, todos os registros de acompanhamento vem de uma unica
pagina completa e o cluster e lido pelo ID com a identidade validada. Ela
adota um cluster somente quando exatamente um registro do endpoint tem o nome
exato do cluster e aponta para esse cluster, todo registro vinculado do
endpoint aponta para o mesmo cluster, nenhum registro de outro endpoint aponta
para ele e o nome atual dele e igual ao nome do cluster. Essa e a regra de
unicidade da migracao de vinculo do netbox-proxbox 0.0.31. Em todos os outros
casos, as escritas de cluster param com uma mensagem que cita a acao ausente. O
caminho de compatibilidade nunca cria, vincula, renomeia ou associa clusters
por nome entre endpoints. Ele tambem nunca grava o cluster adotado nem o sidecar
de estado de sincronizacao dele: apenas permite que devices e VMs deste
endpoint referenciem o cluster. A visao completa de superusuario e o que torna
seguro que a sincronizacao de devices do endpoint adote devices sem dono nesse
cluster; qualquer outro token recusa a adocao. O
caminho sera removido quando todos os ambientes suportados executarem um plugin
com a acao.

A identidade do host segue a precedencia real da conexao: o dominio configurado
tem prioridade sobre o endereco IP. Um IP secundario nao utilizado nao autoriza
outro host efetivo. A sessao pode usar seu IP configurado quando o dominio falha;
esse host alternativo da origem tambem deve constar na configuracao do endpoint
selecionado. Dominios iguais com IPs alternativos diferentes interrompem a
vinculacao, mesmo quando o dominio funciona. Uma origem que usa somente IP pode
corresponder a um endpoint cujo host preferido seja esse IP e cujo IP alternativo
seja diferente; essa origem nao pode conectar ao host alternativo exclusivo do
endpoint. Corrija configuracoes antigas de dominio e IP antes de repetir.

Um endpoint com dominio e sem endereco IP e suportado. O plugin do NetBox envia
`127.0.0.1` ao backend para esse endpoint, porque o endereco do backend e
obrigatorio. Esse valor e um marcador, nao um host alternativo. O backend o
ignora na resolucao do endpoint quando o endpoint do NetBox nao tem endereco IP
e a sessao autenticou pelo dominio. Se a tentativa pelo dominio falhar e a
sessao alcancar `127.0.0.1`, o endpoint e recusado. Um endereco IP definido no
endpoint do NetBox e sempre verificado.

A sincronizacao em lote exige IDs de endpoint positivos e
unicos antes de qualquer escrita de dependencia. A sincronizacao individual
recusa varias sessoes com o mesmo nome. O dry run verifica os IDs retornados do
endpoint e do cluster nativo e nunca chama a acao de vinculacao.

A resposta da acao valida a identidade nativa e inclui o indicador booleano
`changed` para alteracoes substanciais. A criacao informa `created`. Uma
renomeacao, mudanca de tipo ou localizacao na vinculacao, ou uma alteracao
posterior de metadados, informa `updated`. Uma repeticao sem alteracoes informa
`unchanged`. A ausencia de `changed` permanece compativel com `false`.

Implante este backend primeiro como protecao de compatibilidade para os caminhos
alterados de criacao do cluster nativo. Verifique sua revisao final exata e
comprove a substituicao dos processos antigos e a conclusao ou interrupcao de
todo trabalho que ainda executa codigo antigo. Somente depois implante e migre o
plugin. Enquanto o plugin antigo nao fornecer a acao, a sincronizacao pode falhar
temporariamente apos reconciliar dependencias de tipo e site; a ausencia da acao
impede escritas de metadados do cluster nativo, sem fallback por nome. Verifique
a capacidade da acao e as permissoes do token de servico; depois confirme a
sincronizacao bem-sucedida e a relacao exata entre endpoint e cluster nativo.
Registre a revisao do backend, a conclusao do trabalho antigo, a implantacao do
plugin, as permissoes e a sincronizacao no diario da versao. Nao exponha o plugin
novo a um backend antigo que ainda executa escritas nativas baseadas em nome.

A reconciliacao de Devices de node usa o template efetivo documentado em
[Configuracao](../getting-started/configuration.md#template-de-nome-do-device-de-node).
Os mapas usam o cluster Proxmox e o nome curto do node como chave, enquanto as
escritas e buscas no NetBox usam o nome renderizado. O estado tipado de sync
sempre registra os nomes curtos originais do node e do cluster, mantendo VMs e
interfaces ligadas ao Device correto quando clusters reutilizam um nome ou um
Device gerenciado e renomeado.

A flag de comportamento `sync_node_interfaces` (`GET /full-update?sync_node_interfaces=true`
e o mesmo parametro de query em `GET /full-update/stream`) e repassada a etapa de
interfaces de node nas execucoes com e sem streaming. Quando ativa, a etapa
reconcilia a topologia completa de `/nodes/{node}/network`, incluindo a opcao
`hwaddress` fixada em uma bridge como endereco MAC primario, exatamente como
`GET /dcim/devices/interfaces/create?sync_node_interfaces=true`. Sem ela, a
etapa mantem o comportamento legado por interface, que nao define MAC.

No caminho de topologia completa, uma escrita de VLAN, endereco IP ou MAC que
falha nao interrompe o node e nunca e relatada como uma execucao limpa. Cada
escrita ignorada vira um aviso `{"device", "interface", "kind", "reason"}`, onde
`kind` e `vlan`, `ip` ou `mac`, e a etapa termina degradada (HTTP 200,
`ok=true`). Os avisos seguem o mesmo formato das demais etapas degradadas:
`GET /dcim/devices/interfaces/create` retorna
`{"interfaces": [...], "count", "warnings", "degraded": true}` em vez da lista
simples, o resultado do stream e o evento de conclusao por node trazem
`warnings` e `degraded`, e o `full_update` os adiciona (marcados com
`"phase": "node-interfaces"`) a `warnings` e `degraded` de nivel superior. Uma
execucao limpa retorna exatamente a lista simples, como antes. Quando a VLAN de
uma subinterface VLAN nao pode ser reconciliada, a interface mantem o `mode` e
as `tagged_vlans` existentes no NetBox; eles ficam fora do patch de topologia em
vez de serem limpos, entao uma falha transitoria nao apaga atribuicoes de VLAN.
As demais interfaces continuam tendo a topologia obsoleta limpa quando o Proxmox
a remove.

As reconciliacoes de interface de node em `sync_node_network` e
`ensure_node_bridge_interface` ficam restritas ao device do proprio node. As
escritas da fase um e da topologia em `sync_node_network`, e a reconciliacao
de fallback em `ensure_node_bridge_interface`, procuram linhas
`dcim.Interface` por `device_id` e `name` com `strict_lookup=True`, como o
caminho legado por interface ja fazia. Nodes Proxmox normalmente tem interfaces com os
mesmos nomes (`vmbr0`, `eno1`), entao um fallback de reuso apenas por nome
selecionaria a interface de outro node e tentaria move-la, o que o NetBox recusa
com `Components cannot be moved to a different device.` Quando a interface de um
node ainda nao existe, o estagio a cria nesse node.

As gravações de VLAN são somente de criação por padrão. O Proxmox conhece uma
VLAN apenas pelo VID; quando uma interface de nó ou de VM contém um VID ausente
no NetBox, a sincronização cria `VLAN <vid>`. Quando já existe uma VLAN com esse
VID, o comportamento padrão vincula a interface sem alterar o nome, o status ou
as tags gerenciadas pelo operador. Defina `overwrite_vlan=true` para restaurar a
reconciliação desses três campos a partir do payload de VLAN gerado. Toda
reconciliação de VLAN usa o helper compartilhado da política de sobrescrita, e
`tests/test_vlan_reconcile_create_only.py` protege novos pontos de chamada.

## Fluxo de Sync de VM

Endpoint principal:

- `GET /virtualization/virtual-machines/create`

Comportamento principal:

- Le os cluster resources das sessoes Proxmox.
- Resolve configs por VM (`qemu` e `lxc`).
- Monta payloads normalizados para o NetBox.
- Cria dependencias como cluster, device e role quando necessario.
- Cria interfaces e IPs da VM quando possivel.
- Escreve journal entries para auditoria.
- No modo full-update, a criacao de VM nao faz writes de rede nem task history,
  porque as etapas dedicadas de interface, IP e task history sao as unicas donas
  desses trabalhos.
- Nomes duplicados de VM dentro de um mesmo cluster NetBox sao resolvidos de forma deterministica antes da fila de operacoes. Veja [Resolvedor de Colisoes de Nome de VM](./name-collision-resolver.md).

### Modelo Assincrono com Ordem de Dependencias

O sync de VM e assincrono de ponta a ponta, mas nem todas as etapas podem rodar em paralelo. O fluxo aplica uma cadeia estrita de dependencias antes de abrir fan-out por VM.

Preflight sequencial de dependencias:

1. Garante objetos pai globais no NetBox:
	- Manufacturer
	- Device type (depende de manufacturer)
	- Role de node Proxmox
2. Para cada cluster, garante objetos pai do escopo do cluster:
	- Cluster type
	- Cluster
	- Site
3. Para cada node do cluster, garante o device:
	- Device (depende de cluster + device type + role + site)
4. Garante objetos de role de VM por tipo (`qemu` e `lxc`).

Depois desse preflight, as operacoes por VM rodam concorrentemente com limite por semaforo.

Ordem obrigatoria por VM:

1. Buscar dados da VM no Proxmox (resource/config).
2. Reconciliar VM no NetBox (create/patch).
3. Reconciliar interfaces e IPs da VM (quando habilitado).
4. Reconciliar discos da VM.
5. Depois de conhecer todas as VMs bem-sucedidas, reconciliar o task history em
   um unico agregado por nodes (a menos que `sync_task_history=false`).

Assim, o async e usado para throughput quando os objetos sao independentes, mas dependencias pai-filho sempre sao aguardadas em sequencia.

### Propriedade do task history

As rotas de criacao gerais e direcionadas usam `sync_task_history=true` por
padrao, preservando o comportamento standalone. Elas enviam somente os IDs
NetBox das VMs reconciliadas com sucesso para uma unica chamada agregada. O
full-update define a flag da etapa de VM como `false` e executa depois uma unica
etapa dedicada para todas as VMs. O coletor pagina uma vez o arquivo de cada
node selecionado, em vez de consultar todos os nodes para cada VM; cobertura
parcial retorna `degraded=true`. O REST standalone converte esse agregado
degradado em HTTP 502 depois de preservar as linhas reconciliadas, enquanto o
SSE publica o resumo degradado da etapa. Consultas de IDs selecionados no NetBox
usam lotes limitados de valores repetidos e falham de forma fechada se qualquer
lote nao puder ser lido. Veja
[Sincronizacao de Task History](./task-history.md).

### Selecao em execucoes por etapa: propriedade estrita versus tolerante

As etapas por VM (`virtual-machines`, `virtual-disks`, `backups`, `snapshots`,
`vm-interfaces` e `vm-ip-addresses`) resolvem o dono Proxmox de cada VM a partir
do sidecar tipado de estado de sync (endpoint, cluster, VMID e tipo de VM) e,
nas rotas com lista selecionada, contra os recursos Proxmox ativos. Uma VM cujo
dono nao pode ser resolvido e tratada por um modo de selecao explicito escolhido
pela rota:

| Modo | Usado por | Comportamento |
|---|---|---|
| Estrito | Rotas que enderecam uma VM pelo caminho: `/{netbox_vm_id}/create`, `/{netbox_vm_id}/backups/create/stream`, `/{netbox_vm_id}/snapshots/create/stream`, `/{netbox_vm_id}/virtual-disks/create/stream` | Falha de forma fechada na primeira VM com propriedade inutilizavel (HTTP 502 ou um `complete` SSE com `ok=false`). Nao ha outra VM para avancar e um dono errado nunca deve ser adivinhado. |
| Tolerante | Execucoes por etapa e de todo o ambiente: rotas com lista `netbox_vm_ids`, `/all/create`, as etapas `interfaces/create` e `interfaces/ip-address/create` de todo o ambiente, o cache de propriedade do backup completo e as duas variantes de full-update | Descarta a VM com um `WARNING` que nomeia o ID da VM no NetBox e o motivo, processa normalmente as demais VMs e reporta o descarte. |

Rotas que nao dizem escolhem pelo enderecamento: rotas de lista e de todo o
ambiente sao tolerantes e rotas de VM unica por caminho sao estritas, de modo que
um plugin orquestrador antigo, que nao envia nenhum parametro novo, continua
funcionando sem mudanca.

No modo tolerante uma VM e descartada quando o sidecar esta incompleto (sem ID de
endpoint, cluster, VMID positivo ou tipo de VM), quando ha mais de um sidecar,
quando uma VM explicitamente selecionada nao tem sidecar, quando o cluster nao
tem fonte Proxmox disponivel ou e ambiguo entre endpoints, quando o endpoint do
sidecar discorda do dono do cluster, quando nenhum recurso Proxmox ativo
corresponde (por exemplo um guest apagado no Proxmox mas ainda no NetBox) ou
varios correspondem, e quando duas VMs selecionadas reivindicam o mesmo
endpoint/cluster/VMID/tipo. Todos os que reivindicam um dono compartilhado sao
descartados, pois nao e possivel saber qual esta certo. Essa verificacao ocorre
no caminho de correspondencia de dono e novamente apos a hidratacao dos sidecars,
de modo que os estagios de snapshots, discos virtuais e backups tambem descartam
toda VM do NetBox cujos sidecars validos apontam para o mesmo endpoint, cluster
(comparado sem diferenciar maiusculas), VMID e tipo de VM. A deteccao cobre toda
VM do NetBox com sidecar completo, inclusive reivindicantes que nao fazem parte da
selecao: uma VM selecionada e descartada (ou, no modo estrito, rejeitada) quando
outra VM do NetBox reivindica o mesmo dono, e o motivo cita todos os
reivindicantes. Reivindicantes nao selecionados nao sao processados e um sidecar
com identidade incompleta nao e reivindicante. O modo estrito levanta
erro antes de qualquer escrita. O mesmo endpoint e VMID em clusters diferentes
nao e um dono compartilhado. Em uma varredura de todo
o ambiente, uma VM sem nenhum sidecar e nao gerenciada e e ignorada em silencio,
sem aviso.

Permanecem fatais nos dois modos por nao serem problemas de propriedade por VM:
uma varredura de sidecar ilegivel ou indisponivel, um ID de VM invalido e uma
selecao que o NetBox nao devolve por completo.

Uma VM descartada nunca e tocada pela etapa. Ela fica fora do cache de
propriedade; portanto nao e reconciliada nem coberta pela limpeza de backups ou
snapshots obsoletos, e suas linhas existentes no NetBox permanecem como estao.

As VMs descartadas sao reportadas como avisos estruturados,
`[{"netbox_vm_id": <int>, "reason": "<texto>"}]`, e o resultado da etapa fica
`degraded=true`; a execucao nao falha e, se todas as VMs selecionadas forem
descartadas, a etapa devolve um resultado vazio com os avisos em vez de lancar
erro:

- Resultados em dict (`snapshots`, `virtual-disks`) carregam as chaves `degraded`
  e `warnings`. Os eventos SSE `complete` e `step` da etapa carregam o mesmo
  resultado.
- Resultados em lista (`backups`, `vm-interfaces`, `vm-ip-addresses`) carregam os
  avisos no resultado. O resultado SSE ganha `warnings` e `degraded` ao lado de
  `count`. A resposta REST continua sendo uma lista simples quando limpa e vira
  `{"<etapa>": [...], "count": n, "warnings": [...], "degraded": true}` quando
  degradada.
- O stream de `virtual-machines` reporta os mesmos `warnings` e `degraded` no
  resultado de `complete`. A rota REST `/create` continua devolvendo uma lista
  simples quando limpa e, quando uma VM selecionada foi descartada, devolve
  `{"virtual_machines": [...], "count": n, "warnings": [...], "degraded": true}`.
  As rotas por ID `/{netbox_vm_id}/create` permanecem estritas e nunca degradam.
- O full-update (REST e SSE) agrega os avisos de todas as etapas, cada um com sua
  `phase`, em `warnings` no nivel superior e define `degraded=true`.

O task-history mantem seu proprio contrato e nao faz parte deste modo: uma VM
explicitamente selecionada sem identidade continua fatal ali, e seu agregado
degradado continua gerando HTTP 502 no REST standalone. Veja
[Sincronizacao de Task History](./task-history.md).

Um sidecar fica incompleto quando o sync da VM grava sua identidade somente com
`overwrite_vm_custom_fields` habilitado e descarta um ID de endpoint ausente. O
gravador registra um aviso que nomeia a VM sempre que o endpoint, o cluster, o
VMID ou o tipo de VM ao vivo estiver ausente ou o tipo for `unknown`, tornando a
causa visivel onde ocorre; o que e persistido nao muda.

### Escopo por endpoint nas etapas de discos e snapshots de VM

Uma execucao da etapa de discos ou de snapshots de VM sem selecao explicita de
VMs lista todas as VMs do NetBox. A etapa entao mantem somente as VMs que os
endpoints Proxmox da execucao podem possuir, antes de iniciar qualquer trabalho
por VM.

Uma VM e deixada de fora somente quando todas estas condicoes sao verdadeiras:

- o sidecar de sync-state da VM tem um id de endpoint;
- toda sessao Proxmox da execucao expoe um id de endpoint;
- nenhuma sessao tem o id de endpoint da VM.

A etapa grava uma linha `INFO` com a quantidade de VMs deixadas de fora. Essa
VM nao e contada, nao recebe mensagem de progresso e nao gera aviso de skip.
Uma VM sem id de endpoint continua sendo processada, como antes. Uma selecao
explicita de VMs (`netbox_vm_ids` ou rota de VM unica) nao e filtrada.

Antes desta regra, uma execucao para um endpoint em um ambiente com 30 clusters
relatava milhares de VMs ignoradas em cada uma das duas etapas, e uma execucao
para todos os endpoints repetia esse trabalho uma vez por endpoint.

### Regras de Paralelismo

Permitido em paralelo:

- VMs diferentes no mesmo cluster ou em clusters diferentes, depois do preflight.
- Operacoes de interface de uma VM quando o objeto VM ja existe.
- Operacoes de disco de uma VM quando o objeto VM ja existe.

Nao permitido em paralelo:

- Criar objetos filho antes dos objetos pai necessarios existirem.
- Reconciliar estado da VM no NetBox antes de buscar os dados da VM no Proxmox.
- Criar device antes de manufacturer/device type/site/cluster estarem prontos.

### Busca em duas fases no full-update

No modo full-update o lote de VMs roda em duas fases distintas para que o
semaforo de concorrencia nunca segure uma resposta HTTP do Proxmox enquanto
trabalho de CPU ou de NetBox nao relacionado executa:

1. **Fase de busca** — a config de cada VM no Proxmox e buscada primeiro em um
   lote assincrono enxuto. O semaforo (`PROXBOX_VM_SYNC_MAX_CONCURRENCY`)
   protege *apenas* a chamada `get_vm_config`, entao as respostas HTTP pendentes
   sao drenadas rapidamente.
2. **Fase de processamento** — as configs buscadas viram o estado desejado no
   NetBox. O trabalho sincrono e ligado a CPU (Pydantic `model_validate`,
   construcao do payload NetBox) e descarregado com `asyncio.to_thread` e roda a
   partir de dados em memoria.

Antes dessa separacao, um unico slot do semaforo cobria busca + validacao +
chamadas ao NetBox + construcao do payload; enquanto os slots estavam ocupados
com CPU ou NetBox, o event loop nao conseguia drenar as respostas do Proxmox em
voo, entao o timeout de requisicao a nivel de sessao disparava falsamente e
produzia falhas espurias de `ProxmoxTimeoutError` em clusters com muitas VMs.
Falhas por VM permanecem isoladas nas duas fases (uma busca ou preparacao que
falha incrementa o contador de falhas e o restante do lote prossegue), e uma
linha de log de tempo reporta `fetch_ms`, `process_ms` e a contagem de falhas de
busca.

### Modos de sync (VM e template de VM)

O plugin encaminha os parametros de query `sync_mode_vm` e
`sync_mode_vm_template` (`always` / `bootstrap_only` / `disabled`, padrao
`always`) em cada requisicao de stage de VM, e o backend aplica a filtragem por
registro: um recurso Proxmox com o campo `template` verdadeiro e regido por
`sync_mode_vm_template`, e qualquer outro recurso QEMU/LXC por `sync_mode_vm`.
Um modo `disabled` pula os recursos correspondentes na passagem sem conta-los
como falha; um valor desconhecido cai para `always` com um aviso, para que um
parametro malformado nunca bloqueie um sync silenciosamente.

A filtragem e aplicada **na origem**, antes da descoberta e do precompute de
dependencias, entao um modo `disabled` nao cria nem atualiza objetos
dependentes no NetBox (manufacturer, device type, cluster, site, devices de
node, roles de VM) para VMs que nunca serao sincronizadas.

## Tratamento de VMs orfas

A configuracao `delete_orphans` e a variavel `PROXBOX_DELETE_ORPHANS`
controlam a varredura de orfas no fim da execucao. Quando desabilitada, a
varredura nao consulta nem altera o NetBox. Quando habilitada, uma VM QEMU ou um
container LXC descoberto pelo Proxbox mas nao tocado pela execucao atual nunca e
removido: o backend define `status=decommissioning` e adiciona a tag
`proxbox-soft-deleted`, preservando as tags existentes. Um dry-run apenas
relata os candidatos, sem enviar PATCH. Se o guest reaparecer no Proxmox, a
reconciliacao normal remove o marcador e preserva as demais tags.

### Executando a varredura em um sync por etapas

As rotas de full-update executam a varredura sozinhas. Um chamador que dispara
cada etapa separadamente, como o plugin NetBox, deve chamar a varredura
independente depois das suas etapas:

- `GET /virtualization/virtual-machines/orphans/sweep`
- `GET /virtualization/virtual-machines/orphans/sweep/stream`

`run_id` e obrigatorio e deve ser o mesmo valor enviado a etapa de VMs, pois e o
identificador gravado no sidecar de estado de cada VM reconciliada; uma VM com
outro `run_id` e candidata a orfa. `dry_run=true` apenas simula.
`endpoint_ids` ou `proxmox_endpoint_ids` (separados por virgula; o alias tem
precedencia) limitam a varredura as VMs dos endpoints Proxmox informados, e
`vm_stage_failed=true` pula a varredura. Uma varredura real (sem `dry_run`)
precisa informar o escopo de endpoints: sem ele a rota responde HTTP 422, porque
`run_id` e `vm_stage_failed` nao sao verificados e uma varredura real sem escopo
poderia marcar todas as VMs gerenciadas. Um dry-run pode ficar sem escopo. A rota le `delete_orphans` como o
full-update: com a configuracao desabilitada retorna `enabled=false` sem
consultar nem alterar nada.

Todo resultado inclui `skipped_reason` (`null` quando a varredura foi
executada):

| `skipped_reason` | Significado |
|---|---|
| `disabled` | `delete_orphans` esta desabilitado e a chamada nao era dry-run. |
| `vm_stage_failed` | A etapa de VMs relatou falhas. Uma VM ativa que falhou ao reconciliar nao recebe o `run_id` e pareceria orfa. |
| `sidecar_unavailable` | A API de sidecar de estado nao existe (plugin antigo); nao ha como verificar. |
| `sidecar_read_failed` | A leitura do sidecar falhou de forma transitoria; nao ha como verificar. |
| `run_not_found` | Nenhum sidecar no escopo possui o `run_id` informado, entao a execucao nao esta comprovada. Verificado antes de qualquer PATCH ou criacao de tag, na rota independente e no full-update. |
| `live_inventory_unavailable` | A varredura real independente nao conseguiu obter o inventario vivo de convidados do Proxmox para todos os endpoints no escopo (uma sessao falhou, um endpoint do escopo ficou sem sessao ou a consulta deu erro); a ausencia no Proxmox nao pode ser confirmada. |

Como `vm_stage_failed` e `run_id` sao informados pelo chamador, a varredura
tambem verifica no proprio Proxmox: uma candidata so recebe soft-delete quando o
convidado (nome do cluster, vmid e tipo) esta confirmado como ausente dos
recursos vivos do cluster nas sessoes do escopo. A varredura real independente
busca esse inventario nas sessoes selecionadas por `endpoint_ids` e falha de forma
fechada com `live_inventory_unavailable` quando falta algum; o full-update busca um
inventario novo na fronteira da varredura (nao o instantaneo do inicio da chamada, de
modo que um convidado criado durante a execucao e visto) e falha de forma fechada do
mesmo jeito. Uma linha de recurso de convidado cujo tipo ou vmid nao pode ser
determinado (derivado de ids como `qemu/123` quando faltam campos) tambem torna o
inventario indisponivel. Uma candidata ainda presente e ignorada e
registrada (`still_present_in_proxmox`), assim como uma cujo sidecar nao tem nome
do cluster, vmid ou tipo (`identity_incomplete`). Dry-runs nao buscam o inventario.

Logo antes de cada PATCH a varredura le a VM novamente e monta a lista de tags a partir
das tags atuais mais o marcador, preservando tags adicionadas depois da descoberta. Ela
ignora a VM com `vm_unreadable` quando nao pode le-la e com `already_swept` quando o
marcador ja existe. O NetBox nao oferece adicao atomica de tag, entao resta uma janela
muito pequena entre essa leitura e o PATCH.

Uma varredura pulada nao envia PATCH e nao cria a tag marcadora. Imediatamente
antes de cada PATCH a varredura le novamente o sidecar da VM e a pula (contada
como ignorada, reportada como `restamped`) quando o sidecar ja traz o `run_id`
desta execucao ou mudou desde a descoberta; o NetBox nao oferece
compare-and-set, entao isso reduz a janela de corrida sem eliminá-la. Uma VM que
reaparece e readotada pela etapa de VMs em lote, que remove a marca e restaura o
status em um unico PATCH. Quando ha
escopo, um sidecar sem `proxmox_endpoint_raw_id` valido nunca e candidato. Por
isso a varredura real independente exige os mesmos IDs de endpoint usados na
execucao do chamador (apenas um full-update sem restricao varre sem escopo). Um full-update
restrito por `endpoint_ids`, `proxmox_endpoint_ids`, `name`, `domain` ou
`ip_address` deriva o escopo das sessoes Proxmox realmente usadas.

Os IDs de endpoint sao os mesmos gravados pela etapa de VMs em cada sidecar (o
ID do endpoint da sessao Proxmox); use os valores das requisicoes das etapas. O
resultado `complete` SSE da etapa de VMs traz apenas `count`; um chamador por
etapas le a contagem de falhas no campo `failed` do resumo de fase
`virtual-machines`.

### VMs desativadas nas etapas seguintes

As etapas de discos virtuais, snapshots, interfaces de VM e IPs de VM ignoram
VMs com status `decommissioning` ou com a tag `proxbox-soft-deleted`, registrando
uma linha INFO com a quantidade ignorada. A etapa de VMs continua processando
essas VMs, de modo que um guest que reaparece seja readotado. Quando a etapa de
discos nao encontra o guest no Proxmox, registra um aviso (nao um erro) e conta
a VM como ignorada.

### Reflexao das chaves do cloud-init

Para VMs QEMU que bootam com cloud-init, o sync de VM reflete as chaves SSH
configuradas, o usuario e o bag de IP/Gateway/DNS para a metadata Proxbox da
VM no NetBox para que operadores auditem o estado do cloud-init sem abrir a
UI do Proxmox. O mapeamento fica em `proxbox_api/proxmox_to_netbox/` e e
coberto por `tests/test_vm_cloudinit_mapping.py`; a aba correspondente no
plugin NetBox renderiza o mesmo payload. Rastreado em
[netbox-proxbox#363](https://github.com/emersonfelipesp/netbox-proxbox/issues/363).

### Parsing de `netbox-metadata` a partir das descricoes do Proxmox

Operadores podem embutir um bloco JSON com cerca (`netbox-metadata`) dentro
da descricao da VM no Proxmox. O sync extrai o bloco, valida-o por um schema
Pydantic permissivo e usa o resultado para semear campos do NetBox geridos
por usuario (description, tags, custom fields) antes do payload Proxmox-derivado
normal mesclar. A logica de parsing fica centralizada em
`proxbox_api/proxmox_to_netbox/description_metadata.py` e e travada por
`tests/test_description_metadata.py`. JSON invalido ou violacoes de schema
sao logadas mas nao falham o sync — o sync cai para a string bruta da descricao.

## Fluxo de Backup

Endpoints:

- `GET /virtualization/virtual-machines/backups/create`
- `GET /virtualization/virtual-machines/backups/all/create`
- `GET /virtualization/virtual-machines/backups/all/create/stream`
- `GET /virtualization/virtual-machines/{netbox_vm_id}/backups/create/stream`

Comportamento principal:

- Descobre conteudo de backup no storage do Proxmox.
- Mapeia backups para VMs do NetBox.
- Cria objetos de backup no modelo do plugin NetBox.
- Trata duplicidade.
- Pode remover backups que nao existem mais na origem Proxmox quando
  `delete_nonexistent_backup=true`.

As rotas direcionadas e as selecoes por `netbox_vm_ids` resolvem cada VM do
NetBox para seu dono exato `(ID do endpoint Proxmox, nome normalizado do cluster,
VMID Proxmox)`. A descoberta consulta somente esse endpoint e cluster; ela nunca
amplia o escopo selecionado para outro endpoint que reutilize o mesmo VMID.
Propriedade ausente, sessao do dono indisponivel ou varias VMs selecionadas
reivindicando a mesma identidade falham de forma fechada, sem adivinhacao. A
reconciliacao identifica cada backup pela VM dona no NetBox mais o `volume_id`,
portanto volume IDs iguais pertencentes a VMs diferentes continuam independentes.

A remocao de registros obsoletos e limitada as VMs cuja descoberta no
endpoint/cluster dono terminou com sucesso. Qualquer falha de descoberta em
node/storage torna a execucao parcial e suprime a etapa de remocao de backups.
Por outro lado, uma descoberta totalmente bem-sucedida que encontra zero
backups e autoritativa e pode remover registros obsoletos, mas somente para as
VMs com cobertura comprovada dentro do escopo solicitado.

## Fluxo de Snapshot

Endpoints:

- `GET /virtualization/virtual-machines/snapshots/create`
- `GET /virtualization/virtual-machines/snapshots/all/create`
- `GET /virtualization/virtual-machines/snapshots/all/create/stream`
- `GET /virtualization/virtual-machines/{netbox_vm_id}/snapshots/create/stream`

Comportamento principal:

- Descobre snapshots para VMs do NetBox mapeadas para VM IDs do Proxmox.
- Reconcilia objetos de snapshot no modelo do plugin NetBox.
- Resolve registros de storage relacionados quando possivel.

As rotas direcionadas e as selecoes por `netbox_vm_ids` preservam o escopo de
propriedade exato da VM do NetBox, endpoint Proxmox, cluster e VMID. Somente a
sessao do endpoint correspondente pode ser consultada. Uma sessao dona ausente
ou ambigua, ou um node nao resolvido, falha de forma fechada para aquela VM, sem
fallback para outro endpoint com o mesmo VMID. A reconciliacao de snapshots
tambem inclui a VM dona no NetBox na identidade de lookup, evitando patches
entre donos quando nomes e VMIDs colidem.

Com `delete_nonexistent_snapshot=true`, a limpeza de registros obsoletos tem
escopo por dono e so e habilitada para uma VM depois que sua descoberta de
snapshots termina com sucesso. Uma falha parcial de endpoint, node ou fetch
suprime a limpeza destrutiva para aquele dono. Uma descoberta vazia e totalmente
bem-sucedida pode remover snapshots obsoletos daquela VM exata no NetBox;
snapshots de VMs fora do escopo com cobertura comprovada nao sao alterados.

## Requisicoes de Sync com Escopo de Branch

Toda rota de sync individual sob `/sync/individual/` e toda rota SSE por etapas
chamada por `netbox-proxbox` aceita o parametro de query opcional
`netbox_branch_schema_id`. Quando ele esta presente, proxbox-api ativa o
contexto de branch do SDK do NetBox durante todo o ciclo da requisicao e da
resposta. Assim, o escopo continua ativo enquanto o corpo SSE e gerado e
enquanto as tasks do stream fazem escritas no NetBox. Requisicoes sem o
parametro continuam escrevendo no destino normal da sessao. Os contratos de
branch existentes para full-update e cluster individual permanecem inalterados.

## Fluxo de Storage

Endpoints:

- `GET /virtualization/virtual-machines/storage/create`
- `GET /virtualization/virtual-machines/storage/create/stream`

Comportamento principal:

- Descobre definicoes de storage do Proxmox.
- Reconcilia registros de storage do plugin NetBox usados pelos fluxos de backup e snapshot.
- Envia `prune_backups` e `max_protected_backups` com os nomes sublinhados do
  serializer em criacoes e patches. As chaves de origem do Proxmox continuam
  sendo `prune-backups` e `max-protected-backups` somente na fronteira de entrada.
- Nunca envia o campo sem suporte `backups` ao serializer do plugin.
- Resolve um storage existente somente pelo escopo pai completo
  `(cluster, name)`. O sync individual de storage nunca usa um registro com o
  mesmo nome em outro cluster.

## Fluxo de Sync de SDN

Endpoint:

- `GET /proxmox/sdn/create/stream`

Comportamento principal:

- Le controllers, zones, VNets, subnets, fabrics, route maps e prefix lists do
  SDN do Proxmox sem alterar a configuracao do Proxmox.
- Reconcilia os metadados do plugin e as projecoes opcionais de `netbox_bgp`.
- Reconcilia registros de route map e prefix list do plugin pelo lookup completo
  de endpoint, cluster, nome e ordem ou CIDR. Nunca reutiliza um registro com o
  mesmo nome em outro escopo pai.
- Trata APIs opcionais ausentes e caminhos sem suporte em clusters antigos como
  avisos ignorados, sem falhar endpoints saudaveis.

## Modo SSE

Cada fluxo de sync possui um endpoint `/stream` correspondente que emite Server-Sent Events em tempo real:

- `GET /full-update/stream`
- `GET /dcim/devices/create/stream`
- `GET /virtualization/virtual-machines/create/stream`

Como funciona:

1. O endpoint de stream cria uma instancia de `WebSocketSSEBridge`.
2. O servico de sync e chamado com `use_websocket=True` e o bridge como argumento `websocket`.
3. Enquanto o servico processa cada objeto, ele chama `await websocket.send_json(...)` com o progresso por objeto.
4. O bridge converte cada payload de websocket em um evento SSE `step` com campos normalizados.
5. O endpoint de stream itera `bridge.iter_sse()` e envia cada frame SSE ao cliente HTTP.
6. Ao concluir, o bridge e fechado e um evento final `complete` e emitido.

Isso fornece progresso granular como:

- `Processing device pve01`
- `Synced device pve01`
- `Processing virtual_machine vm101`
- `Synced virtual_machine vm101`

## Modo WebSocket

O endpoint WebSocket `/ws` fornece sync interativo com o mesmo progresso por objeto, mas via canal bidirecional.
O comando `Full Update Sync` dispara a mesma logica de sync, mas envia mensagens JSON diretamente ao cliente WebSocket.

## Rastreamento e observabilidade

- Os sync-process records sao criados em objetos do plugin NetBox.
- Journal entries sao escritos com resumo e erros.
- Fluxos WebSocket e SSE fornecem status em tempo real.

### Tempo das etapas e das requisicoes ao NetBox

As etapas de discos e de snapshots de VM gravam uma linha ao terminar, tambem
quando falham:

```text
Sync stage virtual-disks completed in 41.3s; NetBox requests during stage: 212 (33.9s waiting on NetBox, 2 slow)
```

Os numeros do NetBox sao do processo inteiro. Quando duas etapas rodam ao mesmo
tempo, cada linha inclui as requisicoes das duas. Uma requisicao ao NetBox que
leva 5 segundos ou mais tambem grava
`Slow NetBox request: <METHOD> <path> took <N>s` em `WARNING`. A linha contem
somente o caminho, nunca os valores da query.

Use essas linhas para decidir se uma execucao longa espera pelo NetBox ou pelo
Proxmox antes de alterar um timeout ou uma configuracao de concorrencia.

### Decisoes de nome de device de no

A sincronizacao de devices registra, em `INFO`, o
`node_device_name_template` efetivo de cada endpoint. Um template de endpoint
em branco herda o template global.

Um device existente mantem o nome quando o nome nao e o nome do no Proxmox e o
device nao tem a tag Proxbox junto com a descricao
`Proxmox Node <nome atual>`. O Proxbox trata esse nome como definido por um
operador e grava um `WARNING` com o device, o nome do template que nao foi
aplicado e as duas formas de permitir a aplicacao do template. Um template que
nao gera um nome de device valido no NetBox tambem grava um `WARNING`; o no e
ignorado. Um nome ja usado por outro device no mesmo site e relatado em
`ERROR`, como antes.

## Tratamento de falhas

O tratamento de erros usa decorators e utilitarios de validacao:

### Validacao de erros

- Respostas NetBox sao validadas para garantir que contem os campos obrigatorios.
- Respostas Proxmox sao validadas com modelos Pydantic quando ha helpers tipados.
- Respostas invalidas levantam excecoes tipadas como `NetBoxAPIError` ou `ProxmoxAPIError`.

### Hierarquia de erros de sync

Tipos de excecao customizados fornecem contexto detalhado:

- `VMSyncError`: falhas no sync de VM
- `DeviceSyncError`: falhas no sync de node/device
- `StorageSyncError`: falhas na definicao de storage
- `NetworkSyncError`: falhas em interface de rede e VLAN
- Base: `SyncError` para falhas genericas de sync

### Retry e resiliencia

- Os helpers de retry aplicam exponential backoff para falhas transientes.
- O comportamento e configuravel por `PROXBOX_NETBOX_MAX_RETRIES` e `PROXBOX_NETBOX_RETRY_DELAY`.
- Tentativas falhas sao logadas com contexto antes de tentar novamente.
- A falha final sobe com contexto completo.

### Enderecos em tempo de execucao de LXC

Containers LXC nao tem guest agent do QEMU. Para containers, o sync completo de
VM, o estagio apenas de interfaces e o estagio apenas de IPs leem os enderecos
em tempo de execucao pelo endpoint somente leitura do Proxmox
`GET /nodes/{node}/lxc/{vmid}/interfaces`, entao um container configurado com
`ip=dhcp` tem seus enderecos concedidos no NetBox. A resposta e validada com o
modelo fixado do proxmox-sdk; tanto a lista `ip-addresses` quanto os campos
antigos de CIDR unico `inet`/`inet6` sao aceitos. Os enderecos passam pelo mesmo
casamento por MAC/nome, filtragem de enderecos (loopback e link-local sao
descartados), propriedade de interface e reconciliacao de IP que os dados do
guest agent do QEMU. Como os containers agora fornecem dados de guest, a
estrategia padrao `guest_os_model` tambem grava linhas `GuestVMInterface` e de
endereco do netbox-proxbox para containers em execucao, e a estrategia
depreciada `legacy_rename` pode renomear a VMInterface core de um container para
o nome da interface dentro do container.

Comprimentos de prefixo recebidos como strings decimais, como `"24"` ou `"64"`,
sao normalizados para inteiros antes da comparacao dos enderecos. Isso preserva
o CIDR completo de IPv4 ou IPv6 durante a sincronizacao e impede que a limpeza
de IPs obsoletos remova um endereco correspondente existente no NetBox.
Prefixos inteiros e os formatos antigos `inet`/`inet6` do Proxmox 8 continuam
aceitos. A normalizacao tambem se aplica ao Proxmox 9 e a versoes posteriores
que usam esses formatos de resposta.

Um container que os recursos do cluster informam como parado e ignorado sem
requisicao, porque o Proxmox serve esse endpoint apenas para containers em
execucao. Quando a leitura falha ou retorna dados malformados, o estagio registra
um aviso sem o texto do erro upstream e volta aos enderecos estaticos da
configuracao do container. A leitura exige o mesmo privilegio `VM.Audit` da
configuracao do container.

### Guests com muitas interfaces

O sync de interfaces de VM le as interfaces do guest pelo guest agent do QEMU
(`network-get-interfaces`). Guests com muitas interfaces (roteadores VRRP,
enderecos alias) exigem cuidado extra:

- **Modelo duplo de interface de VM** — o padrao
  `vm_interface_sync_strategy=guest_os_model` mantem a interface core do NetBox
  `virtualization.VMInterface` nomeada pela config do Proxmox (`net0`, `net1`,
  ...). Quando ha dados do guest-agent, o proxbox-api tambem faz upsert das
  linhas de plugin `GuestVMInterface` do netbox-proxbox com nomes do sistema
  operacional guest (`ens18`, `eth0`, ...) e liga suas linhas de endereco aos
  mesmos IDs core de `ipam.IPAddress` ja reconciliados na VMInterface core. Ele
  nunca cria registros IPAM duplicados para o lado guest. Releases antigos do
  netbox-proxbox sem esses endpoints retornam 404; essas escritas de plugin sao
  logadas e ignoradas sem falhar o sync core de interface/IP.
- **Rename legado depreciado** — `vm_interface_sync_strategy=legacy_rename`
  preserva o comportamento anterior em que `use_guest_agent_interface_name=true`
  renomeia a VMInterface core de `net0` para o nome do sistema operacional
  guest. O backend registra um aviso de depreciacao para esse modo.
- **Timeout dedicado com um retry** — a chamada ao guest-agent usa
  `PROXBOX_GUEST_AGENT_TIMEOUT` somente (padrao 15 s, intervalo 1-600; nao e
  configuracao do plugin NetBox) em vez do timeout curto de sessao, e tenta novamente uma vez em caso de
  timeout, ja que uma unica enumeracao lenta costuma ser transiente. O
  proxmox-sdk nao tem timeout por chamada, entao o backend amplia
  temporariamente o timeout do backend HTTPS durante a chamada e o restaura
  depois.
- **Agregacao por MAC de alias** — entradas alias do guest-agent nomeadas
  `"<pai>:<N>"` (ex.: `ens20:1`) compartilham o MAC da NIC pai e carregam
  enderecos extras. Elas sao mescladas na interface pai (enderecos deduplicados
  por `(ip_address, prefix)`) em vez de deixar a ultima entrada por MAC vencer,
  o que antes resolvia nomes de interface errados e descartava os enderecos do
  pai. Interfaces realmente distintas que compartilham um MAC mas nao tem nome
  de alias (interfaces VRRP reais) sao preservadas intactas.
- **Falhas do bulk-reconcile aparecem** — quando a reconciliacao em lote das
  interfaces de VM falha, ou termina com registros com falha (falha parcial), o
  stage agora levanta excecao (e emite um frame de falha no stream) em vez de
  retornar um sucesso vazio/parcial, para que interfaces nunca fiquem
  silenciosamente ausentes no NetBox.

O dispatch por VM tambem e isolado: a falha de criacao/atualizacao de uma VM e
logada e contada no total de falhas da execucao, em vez de abortar a fila
inteira, entao uma VM ruim nao derruba mais todas as VMs enfileiradas depois
dela.

### Structured logging

Todas as operacoes de sync usam structured logging:

- Phase logging: cada fase distinta emite logs com contexto de operacao e fase.
- Resource logging: eventos por objeto sao logados com ID, tipo e status.
- Completion logging: os resultados incluem contagem de sucessos e falhas e tempo decorrido.
- Error logging: falhas incluem detalhes da excecao, stack trace e contexto completo.

### Response handling

- Erros de dominio sao levantados via `ProxboxException` e retornados como JSON estruturado pelos handlers da app.
- Excecoes nao tratadas sao capturadas pelo handler global e retornadas como JSON estruturado com status 500.
- Os handlers tentam continuar em alguns loops batch quando faz sentido.
- No modo SSE, erros sao emitidos como frames `error` seguidos de um `complete` final com `ok: false`.

Para detalhes de implementacao, veja `proxbox_api/utils/sync_error_handling.py` e `proxbox_api/utils/structured_logging.py`.
