# proxbox-api 0.0.33.post2

## Resumo

Esta pós-versão restaura a sincronização individual de cluster quando o proxbox-api executa como
serviço independente, que é a implantação documentada com Docker e Compose. A versão não adiciona
migração de banco de dados no backend nem altera dependências. A versão pareada é
`netbox-proxbox 0.0.33.post2`. Implante este backend primeiro.

## Identidade da versão e compatibilidade

| Componente | Versão ou contrato |
| --- | --- |
| proxbox-api | `0.0.33.post2` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post1` (inalterado) |
| NetBox SDK | `netbox-sdk 0.0.13` (inalterado) |
| Python | 3.12 e 3.13 |
| Migração de banco de dados do backend | Nenhuma |
| Plugin pareado | `netbox-proxbox 0.0.33.post2` |

## Sincronização individual de cluster em implantações independentes

`GET /sync/individual/cluster` falhava em todas as requisições em implantações independentes. A
ação **Sync** de um único cluster no plugin retornava HTTP 400 com a mensagem
`Could not import PLUGINS CONFIG from configuration.py`, e o handler da rota nunca executava. A
rota declarava uma dependência que importava o módulo de configurações Django do NetBox e o pacote
do plugin `netbox_proxbox` no processo do backend. Esses módulos existem apenas dentro de um
processo do NetBox. A atualização completa não era afetada.

A rota não usa mais essa dependência. O snapshot de configurações que ela fornecia nunca era lido
pelo reconciliador de clusters. O acesso ao NetBox e ao Proxmox, a seleção de endpoints e a
resolução de credenciais não mudaram.

- A rota não anuncia mais os parâmetros de consulta `plugin_name` e `list_all`, que não eram
  usados. O `netbox-proxbox` nunca os enviava.
- Testes de regressão resolvem a rota pelo solucionador de dependências do FastAPI com os módulos
  de runtime do NetBox impossíveis de importar. Uma verificação falha se qualquer rota montada
  depender dos handlers de configuração do plugin, que existem apenas localmente.
- O workflow de ponta a ponta com Docker tem uma nova qualificação independente. Ela executa o
  contêiner do backend, um NetBox descartável com `netbox-proxbox` e o mock HTTP do Proxmox. Ela
  exige uma simulação (dry run), uma primeira sincronização que cria o cluster e uma repetição
  idempotente.
