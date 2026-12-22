# proxbox-api 0.0.37

## Requisitos incompatíveis com versões anteriores

Atualize para o NetBox 4.7.0 ou posterior e o Python 3.14 antes de instalar esta versão. O backend exige Python 3.14.x. Confira se a instalação do netbox-proxbox suporta o NetBox 4.7 e oferece pelo menos o contrato da API 0.0.34.post3. O backend fixa proxmox-sdk 0.0.17, netbox-sdk 0.0.15, FastAPI 0.168.3 e SQLModel 0.0.51. Esta versão do backend dispensa migração de banco de dados.

## Métricas do cluster

Defina `PROXBOX_OTEL_METRICS_HOST` no backend com o nome DNS do coletor HTTPS. Um operador autorizado pode chamar `PUT /proxmox/metrics/otel/servers/proxbox-otel?endpoint_id=15` com `X-Proxbox-Actor` e um corpo JSON contendo `expected_cluster`, `expected_address` e `confirm: true`. Substitua o ID de exemplo pelo endpoint desejado. Confira primeiro o acesso de escrita, o endereço do endpoint, a identidade do cluster e o quórum. A operação cria o servidor fixo com verificação do certificado na porta 443 em `/v1/metrics` e relê a configuração. Um servidor idêntico permanece inalterado. Resolva conflitos de configuração separadamente.

Verifique o recebimento de amostras no coletor. O sucesso da API confirma apenas a configuração. Reverter o backend mantém o exportador no cluster. Se necessário, desative-o separadamente por um fluxo de gerenciamento autorizado.

## Outras alterações

As conexões com o NetBox preservam subcaminhos da URL. A retenção dos logs administrativos é limitada e a sincronização evita expandir grafos de objetos. A imagem offline usa um ambiente Python 3.14 limpo e copia apenas as ferramentas do cliente SSH da imagem anterior. O CI verifica o pacote extraído sem acesso à rede.
