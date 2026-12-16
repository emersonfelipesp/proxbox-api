# proxbox-api 0.0.36.post1

Quando um nó Proxmox independente entra em um cluster nomeado, a descoberta pode gerar outro site padrão. A sincronização agora usa esse site somente na criação do cluster e preserva o escopo existente. A configuração explícita de site continua válida. O serviço também explica falhas de consulta do estado do cluster e remove pressupostos específicos de provedor na rota do serviço systemd.

Instale o netbox-proxbox 0.0.34.post3 antes de ativar esta versão em produção. Não há migração de banco de dados. As versões dos SDKs permanecem proxmox-sdk 0.0.16.post3 e netbox-sdk 0.0.13.

Execute a sincronização duas vezes e confira o ID do cluster, o site dos hosts e os vínculos das máquinas virtuais. Revise a configuração explícita em caso de conflito de escopo. Em caso de conflito de propriedade, confira os vínculos do endpoint e do cluster. Se necessário, restaure o pacote anterior.
