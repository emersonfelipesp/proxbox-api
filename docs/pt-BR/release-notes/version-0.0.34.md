# proxbox-api 0.0.34

## Resumo

Esta versão amplia o contrato tipado do serviço Proxmox para operações de disco, rede de nó e nó Proxmox aninhado. Ela também corrige a compatibilidade com versões atuais do OpenTelemetry e com o contrato publicado do plugin do NetBox.

O plugin publicado compatível é `netbox-proxbox 0.0.33.post7`. A versão do plugin que segue esta versão do backend move a declaração recíproca de pareamento para proxbox-api `0.0.34`.

## Identidade da versão e compatibilidade

| Componente | Versão ou contrato |
| --- | --- |
| proxbox-api | `0.0.34` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post3` |
| NetBox SDK | `netbox-sdk 0.0.13` |
| Python | `>=3.13,<3.14` |
| Alteração no banco de dados do backend | 2 tabelas de operação criadas pelo serviço; sem migração manual |
| Plugin publicado compatível | `netbox-proxbox 0.0.33.post7` |

Python 3.12 não é mais compatível. As instalações que usam Python 3.12 devem migrar para Python 3.13 antes da atualização.

## Operações de disco QEMU e rede de nó

Novas rotas tipadas listam discos QEMU e enviam movimentações limitadas de disco. Novas rotas de rede de nó retornam interfaces normalizadas e o estado pendente. Elas também preparam e aplicam alterações protegidas de VLAN-aware em bridges e revertem alterações pendentes.

Uma requisição de aplicação usa uma alteração correspondente já preparada sem repetir a atualização. O serviço recusa por padrão uma alteração pendente não relacionada. Endpoints do Proxmox que contêm somente um nome de domínio agora são resolvidos corretamente.

## Ciclo de vida de nó Proxmox aninhado

Novas rotas tipadas clonam um template sem Cloud-Init e editam CPU e hardware de rede QEMU. Rotas do guest agent leem e gravam a identidade do guest. Rotas de pacotes listam versões, iniciam atualizações e informam o estado durável da operação.

Rotas de cluster informam o estado, criam um cluster, associam um peer, informam o estado da operação e confirmam operações com falha. O serviço exige confirmações exatas do VMID, nome do cluster e identificador da operação. Todas as gravações ainda exigem a proteção de provisionamento da nuvem e um endpoint do Proxmox com gravações permitidas.

A associação ao cluster exige uma credencial de senha armazenada no endpoint peer. Um token de API sozinho é recusado. Credenciais do peer, fingerprints do cluster e arquivos renderizados do guest nunca são armazenados, registrados em log ou retornados.

## Armazenamento de operações e rollback

O serviço cria `nested_node_operation` e `nested_node_operation_lease` na inicialização. Nenhuma migração manual é necessária. As tabelas armazenam o estado durável e impõem uma operação ativa por guest ou endpoint.

Uma versão anterior deixa essas tabelas no banco e não as utiliza. Antes de um rollback, use as rotas de estado e aguarde a conclusão de todas as operações em estado `running`. Uma versão anterior não consegue observar nem confirmar essas operações.

## Alinhamento com o contrato publicado do plugin

A sincronização individual de backup agora normaliza subtipos de backup. A sincronização de replicação valida tipos de job antes de uma gravação no plugin. A sincronização de fabric SDN lê com uma consulta `OPTIONS` as opções de `fabric_type` anunciadas pelo plugin antes de ignorar um protocolo não aceito.

Uma requisição de sessão Proxmox com origem no NetBox agora falha com HTTP 422. O plugin mantém senhas e valores de token somente para gravação e não possui uma rota que revele credenciais.

`GET /admin/encryption/status` agora retorna `attestation_version`, `active_key_source` e `encrypted_credentials_verified`. Esses campos permitem a rotação de chave do plugin sem expor material de chave ou valores de credencial.

O contrato verificado usa o OpenAPI publicado do netbox-proxbox `0.0.33.post7`. Ele verifica paths, métodos, filtros de consulta e chaves do corpo para backups, fabrics SDN, associações SDN e jobs de replicação.

## Confiabilidade e dependências

As rotas de entrada de IP set do firewall codificam um CIDR como um único segmento de path do Proxmox e recusam chaves inseguras. Os caminhos do coletor SDN e da sincronização com o plugin foram divididos em funções menores sem alteração de comportamento.

Novas instalações sem lock agora funcionam com versões atuais do OpenTelemetry. A telemetria usa namespaces públicos de log quando disponíveis e fallbacks protegidos para versões anteriores compatíveis. A versão mínima declarada do OpenTelemetry é 1.44.0. A CI testa esse limite e a resolução desbloqueada mais recente no CPython 3.13.14.

Esta versão fixa `proxmox-sdk 0.0.16.post3`. Ela não publica nem altera o proxmox-sdk.

## Atualização

1. Migre todas as instalações com Python 3.12 para Python 3.13.
2. Implante `proxbox-api 0.0.34`.
3. Reinicie o serviço e confirme que as tabelas de operação estão presentes.
4. Mantenha `netbox-proxbox 0.0.33.post7` até a disponibilidade da versão de pareamento seguinte.

Nenhuma migração manual do banco de dados é necessária.
