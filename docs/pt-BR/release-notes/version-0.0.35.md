# proxbox-api 0.0.35

## Resumo

Esta versão adiciona opções de provisionamento LXC estritamente validadas,
preserva prefixos de endereços LXC durante a sincronização em tempo de execução
e impede que a sincronização regrave, por padrão, registros VLAN existentes no
NetBox. Ela também alinha a matriz E2E com o requisito mínimo do Python 3.13.

O plugin publicado compatível é `netbox-proxbox 0.0.34.post1`. A versão do
plugin que segue esta versão do backend move a declaração recíproca de
pareamento para proxbox-api `0.0.35`.

## Identidade da versão e compatibilidade

| Componente | Versão ou contrato |
| --- | --- |
| proxbox-api | `0.0.35` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post3` |
| NetBox SDK | `netbox-sdk 0.0.13` |
| Python | `>=3.13,<3.14` |
| Alteração no banco de dados do backend | Nenhuma |
| Plugin publicado compatível | `netbox-proxbox 0.0.34.post1` |

Python 3.12 continua sem suporte. As instalações que usam Python 3.12 devem
migrar para Python 3.13 antes da atualização.

## Provisionamento LXC configurável

`POST /cloud/lxc/provision` agora aceita configuração explícita de rede, DNS,
chaves públicas SSH, `unprivileged` e `onboot` para contêineres administrados
pelo operador. A configuração de rede valida a bridge, o endereço IP, o gateway
opcional, a tag VLAN opcional e o indicador de firewall. Servidores DNS, o
domínio de pesquisa e as chaves públicas SSH são limitados e validados antes de
qualquer gravação no serviço upstream.

Entradas de ambiente do runtime OCI do Proxmox VE 9.1 e posteriores podem ser
fornecidas pelo novo campo `env`. Não coloque segredos nesse campo. O Proxmox
armazena esses valores em texto simples na configuração do contêiner.

A rede gerenciada pela nuvem continua sendo autoritativa. Uma requisição que
usa a rede gerenciada não pode também fornecer rede, servidor DNS ou domínio de
pesquisa explícitos, e o serviço recusa esse conflito antes de alocar um IP no
NetBox. Erros e logs de provisionamento ocultam senhas, chaves SSH, pares
`KEY=value` do ambiente OCI e valores com quatro ou mais caracteres.

## Reconciliação segura de VLAN

A sincronização de interfaces não regrava mais uma VLAN existente no NetBox
apenas porque o mesmo VID aparece no Proxmox. Por padrão, a sincronização
associa a interface à VLAN existente sem alterar seu nome, estado ou tags. Uma
VLAN ausente ainda é criada como `VLAN <vid>`.

O novo indicador de sincronização `overwrite_vlan` tem valor padrão `false`.
Defina-o como `true` somente quando o proxbox-api deve administrar o nome, o
estado e as tags das VLANs existentes. O indicador é aplicado de forma
consistente à rede de nós, à sincronização legada de interfaces de nó, às
interfaces de VMs, à reconciliação em lote de VLANs de VMs e à rota individual
de interface. Plugins antigos que não enviam o indicador recebem o
comportamento seguro de somente criação.

O resolvedor compartilhado de VLAN substitui a lógica duplicada das interfaces
de VM. A complexidade ciclomática de `sync_vm_interfaces` caiu de 37 para 17 sem
alterar o contrato de seleção de interfaces.

## Preservação de endereços LXC em tempo de execução

O Proxmox pode retornar os prefixos IPv4 e IPv6 do LXC como strings decimais. A
sincronização agora normaliza esses valores no limite compartilhado da
interface do guest antes da agregação de endereços, da geração de chaves e da
limpeza de endereços obsoletos. Assim, endereços do NetBox com prefixo de
sub-rede continuam correspondendo e não são excluídos como registros
obsoletos. Prefixos inteiros, respostas do guest agent QEMU e payloads CIDR
legados `inet` e `inet6` do Proxmox 8 continuam compatíveis.

## Contrato do plugin publicado e matriz de CI

O contrato reverso verificado usa o OpenAPI real do NetBox no appliance
imutável publicado do netbox-proxbox `0.0.34.post1`. Ele verifica todos os
paths, métodos, filtros de consulta e chaves de corpo graváveis usados pelo
proxbox-api. O contrato direto verifica todas as rotas da CLI e todos os paths
do backend usados pelo código publicado do plugin. A versão preserva todas as
331 operações HTTP publicadas do backend. Ela não remove schemas e adiciona
somente campos opcionais dos contratos de LXC e VLAN.

A matriz E2E do Docker agora cobre as imagens oficiais do NetBox `v4.6.0` até
`v4.6.6`. As imagens NetBox 4.5 foram removidas porque usam Python 3.12 e não
conseguem instalar o plugin publicado que exige Python 3.13. Essa alteração
afeta apenas a seleção de cobertura da CI; ela não amplia nem reduz a política
de versões Python do runtime.

O conjunto de operações montadas permanece inalterado. O inventário regenerado
atualiza somente os digests de proveniência de código das alterações revisadas
de sincronização e provisionamento.

## Atualização e rollback

1. Migre todas as instalações com Python 3.12 para Python 3.13.
2. Implante `proxbox-api 0.0.35` e reinicie o serviço.
3. Confirme `/health` e os fluxos de sincronização existentes.
4. Mantenha `netbox-proxbox 0.0.34.post1` até a disponibilidade da versão
   seguinte com o pareamento recíproco.
5. Mantenha `overwrite_vlan=false`, a menos que o proxbox-api seja
   intencionalmente a autoridade para nomes, estados e tags das VLANs
   existentes.

Nenhuma migração de banco de dados é necessária. Antes de fazer rollback para
`0.0.34`, interrompa a sincronização de interfaces ou proteja de outra forma os
registros VLAN administrados pelo operador: essa versão anterior restaura o
comportamento antigo que pode regravar nomes, estados e tags das VLANs
existentes. Pare de enviar os novos campos de provisionamento LXC antes do
rollback porque `0.0.34` não os aceita.
