# proxbox-api 0.0.33.post3

## Resumo

Esta pós-versão alinha o backend ao contrato de requisição e resposta do plugin do NetBox. Uma
comparação campo a campo dos dois projetos encontrou pontos em que um lado enviava ou armazenava um
valor que o outro lado não lia. A versão não adiciona migração de banco de dados no backend nem
altera dependências. A versão pareada é `netbox-proxbox 0.0.33.post4`. Implante este backend
primeiro.

## Identidade da versão e compatibilidade

| Componente | Versão ou contrato |
| --- | --- |
| proxbox-api | `0.0.33.post3` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post1` (inalterado) |
| NetBox SDK | `netbox-sdk 0.0.13` (inalterado) |
| Python | 3.12 e 3.13 |
| Migração de banco de dados do backend | Nenhuma |
| Plugin pareado | `netbox-proxbox 0.0.33.post4` |

## Campos de retenção de storage

A sincronização de storage lia os campos `prune_backups` e `max_protected_backups` do plugin por
meio de aliases com hífen que a API REST do plugin não emite. Os dois valores eram sempre lidos
como vazios, e cada sincronização os gravava novamente. O backend agora lê os nomes que o plugin
emite. O modelo de estado também declarava uma relação `backups` que o plugin não expõe. Essa
relação foi removida.

## Escopo de branch do NetBox em todas as rotas de sincronização

Quando um branch do NetBox está ativo, o plugin envia `netbox_branch_schema_id` em toda requisição
de sincronização. Apenas algumas rotas ativavam o branch. Nas demais, as gravações iam para o
schema principal. Uma única dependência com escopo de requisição agora ativa o branch durante todo
o ciclo da resposta, incluindo as gravações feitas enquanto uma resposta de eventos enviados pelo
servidor é transmitida. Todas as rotas de sincronização e todas as rotas de sincronização
individual a utilizam. Uma requisição sem o parâmetro não muda.

## Buscas estritas com escopo do objeto pai

A sincronização individual de storage, a sincronização individual de snapshot e a sincronização de
route maps e prefix lists de SDN agora buscam os registros existentes do plugin com um filtro
estrito e com escopo do objeto pai. Um registro de outro endpoint ou cluster com o mesmo nome não é
selecionado nem regravado.

## Campos do payload de aplicação de intent

`POST /intent/apply` ignorava `memory`, `description`, `swap` e a chave `name` de LXC enviados pelo
plugin, e uma atualização de intent retornava `skipped` sem alterar nada. Os modelos de payload
agora aceitam `memory` como alias de `memory_mib` e, para LXC, `name` como alias de `hostname`.
`description` é aplicado na criação e na atualização, `swap` de LXC na criação e na atualização, e
`rootfs` de LXC e `iso` de QEMU na criação. Um `disk_gb` informado ou uma chave desconhecida é
citado na mensagem de resultado como `Not applied (unsupported fields): …`.

## Atualização

1. Implante `proxbox-api 0.0.33.post3`.
2. Atualize o plugin para `netbox-proxbox 0.0.33.post4`.

Nenhuma alteração de configuração é necessária.
