# proxbox-api 0.0.36

## Resumo

Esta versão corrige o provisionamento LXC quando o Proxmox conclui uma tarefa
de criação ou inicialização com avisos. Ela também aplica o padrão de nesting
da interface do Proxmox aos contêineres não privilegiados.

O plugin publicado compatível é `netbox-proxbox 0.0.34.post1`. A versão do
plugin que segue esta versão do backend move a declaração recíproca de
pareamento para proxbox-api `0.0.36`.

## Identidade da versão e compatibilidade

| Componente | Versão ou contrato |
| --- | --- |
| proxbox-api | `0.0.36` |
| Proxmox SDK | `proxmox-sdk 0.0.16.post3` |
| NetBox SDK | `netbox-sdk 0.0.13` |
| Python | `>=3.13,<3.14` |
| Alteração no banco de dados do backend | Nenhuma |
| Plugin publicado compatível | `netbox-proxbox 0.0.34.post1` |

Python 3.12 continua sem suporte. As instalações que usam Python 3.12 devem
migrar para Python 3.13 antes da atualização.

## Conclusão bem-sucedida de LXC com avisos

O Proxmox pode concluir uma tarefa LXC com `exitstatus=WARNINGS: <n>`. Esse
estado significa que a tarefa foi concluída com um ou mais avisos. Versões
anteriores do proxbox-api tratavam esse estado como falha. Um contêiner podia
ser criado, mas a rota retornava HTTP 502 antes de enviar ou verificar a tarefa
de inicialização.

As esperas das tarefas de criação e inicialização agora usam uma única regra de
sucesso. Elas aceitam `OK`, a ausência de estado de saída e um estado exato
`WARNINGS: <n>`. A conclusão com aviso é registrada somente com a operação, o
nó e o estado. O corpo da requisição, senhas, chaves SSH, valores de ambiente,
credenciais e dados da sessão não são registrados. Outros estados terminais
continuam sendo erros.

O fluxo de provisionamento agora espera o UPID retornado pela inicialização.
Quando o contêiner é criado, mas a tarefa de inicialização falha ou excede o
tempo limite, a rota registra a condição e retorna o contêiner criado com o ID
da tarefa de inicialização. Ela não libera a reserva de IP gerenciada, pois o
contêiner existe e ainda usa esse endereço. Verifique o estado do contêiner no
Proxmox antes de tentar novamente.

## Padrão de nesting para contêineres não privilegiados

`POST /cloud/lxc/provision` adiciona o booleano opcional `nesting`. A rota envia
`features=nesting=1` somente quando `unprivileged` é `true` e `nesting` não é
`false`. Assim, um campo omitido ativa o nesting em contêineres não
privilegiados. Esse comportamento corresponde ao padrão da interface do Proxmox
e permite systemd 256 ou posterior em contêineres Debian 13 não privilegiados.

Defina `nesting` como `false` para omitir o recurso explicitamente. Uma
requisição que define `nesting` como `true` sem `unprivileged=true` é rejeitada
com HTTP 422, pois o nesting em um contêiner privilegiado reduz o isolamento do
host. Requisições privilegiadas que omitem o campo permanecem inalteradas. O
campo é aditivo e não exige migração de banco de dados.

## Validação e segurança

Os testes unitários cobrem a conclusão com avisos e falhas reais para criação e
inicialização. Eles também cobrem cada estado de nesting e a espera do UPID de
inicialização. Os testes existentes de ocultação de segredos, liberação da
reserva de rede gerenciada, contrato do plugin e regressão completa continuam
sendo requisitos da versão.

A versão preserva todas as operações publicadas do backend. Ela não remove
campos de requisição ou resposta. O contrato do plugin compatível continua
sendo `netbox-proxbox 0.0.34.post1`.

## Atualização e rollback

1. Implante `proxbox-api 0.0.36` e reinicie o serviço.
2. Confirme que `/health` informa a versão `0.0.36`.
3. Mantenha `netbox-proxbox 0.0.34.post1` até a disponibilidade da versão
   seguinte com o pareamento recíproco.
4. Envie `nesting=false` somente quando a carga do contêiner não puder usar
   nesting.

Nenhuma migração de banco de dados é necessária. Um rollback para `0.0.35`
remove o novo campo e restaura o comportamento anterior para estados com aviso.
Pare de enviar `nesting` antes do rollback. Revise manualmente qualquer
requisição LXC que falhou, pois uma versão anterior pode deixar um contêiner que
o Proxmox criou antes de o proxbox-api retornar um erro.
