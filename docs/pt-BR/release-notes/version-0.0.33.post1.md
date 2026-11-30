# proxbox-api 0.0.33.post1

## Resumo

Esta pós-versão adiciona uma rota tipada e auditada que baixa uma imagem ISO para um storage do
Proxmox a partir de uma URL, equivalente à ação "Download from URL" do Proxmox. Ela também mantém a
sincronização de interfaces dos nós funcionando quando um nó de um cluster Proxmox está offline.

A versão não adiciona migração de banco de dados no backend. A versão pareada é
`netbox-proxbox 0.0.33.post1`, que contém a configuração `storage_download_allowed_hosts` lida
por esta rota. Implante este backend primeiro.

## Identidade da versão e compatibilidade

| Componente | Versão ou contrato |
| --- | --- |
| proxbox-api | `0.0.33.post1` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post1` (inalterado) |
| NetBox SDK | `netbox-sdk 0.0.13` (inalterado) |
| Python | 3.12 e 3.13 |
| Migração de banco de dados do backend | Nenhuma |
| Plugin pareado | `netbox-proxbox 0.0.33.post1` |

## Rota tipada de download de ISO no Proxmox

`POST /cloud/storage/download-url` inicia um download de ISO no Proxmox, com verificação de
certificado, em um endpoint Proxmox persistido, e retorna o UPID da tarefa, o nó, o storage, o nome
do arquivo e o ID do volume resultante. O proxy Proxmox gerado em tempo de execução continua somente
leitura: o seu POST de `download-url` rejeitava todas as requisições, então esta rota tipada é a
forma suportada de iniciar um download.

- A requisição é validada de forma estrita: URL HTTPS absoluta sem credenciais e sem porta
  diferente de 443, nome de arquivo `.iso` sem separadores de caminho ou `..`, checksum
  hexadecimal em minúsculas com o tamanho correspondente a `sha256` ou `sha512`, e nenhum campo
  extra.
- O controle de escrita do endpoint é aplicado.
- O hostname da URL deve constar exatamente na configuração `storage_download_allowed_hosts` do
  `netbox-proxbox`. Uma lista vazia desativa os downloads. As configurações do plugin ficam em
  cache por até cinco minutos, então a remoção de um host pode levar esse tempo para valer aqui.
- As faixas de SSRF configuradas são aplicadas, e o Proxmox sempre verifica o certificado da
  origem.
- Os erros usam códigos de motivo estáveis (`download_host_not_allowed`,
  `download_allowlist_unavailable`, `download_url_rejected`, `proxmox_session_unavailable`,
  `proxmox_download_failed`, `proxmox_invalid_response`) com detalhe limitado e query string da URL
  ocultada. O log de auditoria registra somente o host da URL.

A lista de hosts permitidos reduz, mas não elimina, a janela entre a validação da URL e o download
posterior feito pelo host Proxmox. Adicione somente hosts de fornecedores confiáveis sem
redirecionamentos abertos.

## Nós offline na sincronização de interfaces dos nós

Quando um membro de um cluster Proxmox estava offline, o Proxmox respondia à requisição de rede
desse nó com HTTP 595, e a etapa de interfaces de rede da atualização completa falhava para todos os
nós do cluster. A sincronização de interfaces agora ignora os nós que o status do cluster informa
como offline e registra um aviso estruturado `node_offline`, para que os demais nós, as interfaces
das VMs e os endereços IP dos convidados continuem sendo sincronizados. Contribuição da comunidade.
