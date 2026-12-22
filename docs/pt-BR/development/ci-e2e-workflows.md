# Workflows de CI e E2E

Esta pagina documenta a superficie de GitHub Actions para desenvolvedores do
`proxbox-api`: validacao rapida, smoke tests de imagens Docker, matriz E2E com
NetBox e publicacao em etapas.

## Mapa dos workflows

| Workflow | Gatilho | Finalidade |
|---|---|---|
| `.github/workflows/ci.yml` | Push em main ou tag `v*`; PR para main/develop/testing; release publicada; dispatch manual | Roda checagens principais e a matriz E2E Docker com NetBox + Proxmox. |
| `.github/workflows/publish-testpypi.yml` | Tag RC ou dispatch manual exclusivo para RC; GitHub Release publicada | Publica RCs imutaveis no TestPyPI e releases finais/post no PyPI, seguidas por imagens Docker e E2E pos-publicacao. |
| `.github/workflows/docker-hub-publish.yml` | Workflow reutilizavel / dispatch manual | Constroi e publica variantes raw, nginx, granian e experimentais PyO3/Rust da imagem Docker. |
| `.github/workflows/release-docker-verify.yml` | Chamado apos publicacao Docker bem-sucedida / dispatch manual | Baixa as tags Docker publicadas, incluindo as tags experimentais PyO3/Rust, e verifica startup dos conteineres. |
| `.github/workflows/docs.yml` | Mudancas de docs em main / PR | Constroi e publica o site MkDocs. |
| `.github/workflows/nightly-schema-refresh.yml` | Agendamento / dispatch manual | Atualiza schemas Proxmox gerados e abre PR quando houver mudanca. |

## Agendamento do CI

O grafo completo de CI executa em pushes de main e em pull requests para
main, develop ou testing. Pushes espelhados de develop/testing nao iniciam
outro grafo completo. Os eventos opened, synchronize e reopened executam todos
os produtores obrigatorios, inclusive em PRs de rascunho. Marcar um rascunho
sem alteracoes como pronto nao repete o mesmo grafo de CI ou Rust. Todas as
versoes suportadas do NetBox, transportes, servicos Proxmox, modos de
dependencia e seletores de teste permanecem iguais.

Os testes de smoke dos roteadores preservam cada parametro HTTP isolado de
autenticacao e verificam que cada requisicao mantem a configuracao das rotas
e o estado do schema. Um teste dedicado verifica todos os caminhos protegidos
no documento OpenAPI completo, sem reconstruir o schema em cada caso de
autenticacao. A publicacao de documentacao exclui alteracoes apenas de CI
neste teste de smoke e nos seus guias de agente, alem dos workflows e guias de
CI ja previstos. Outros testes e alteracoes normais ou mistas de documentacao
mantem a classificacao de publicacao existente.

Uma nova execucao do mesmo PR cancela a execucao obsoleta, incluindo a
preparacao de imagens e os jobs E2E dependentes. Cada PR tem seu proprio
grupo de concorrencia do workflow. Execucoes de main, tags de versao,
releases publicadas e dispatch manual usam grupos exclusivos por run-id e
desabilitam o cancelamento. Elas nao cancelam nem substituem umas as outras
pela concorrencia, inclusive quando outra certificacao esta pendente.

Eventos de tag de versao e release publicada continuam executando suas
checagens completas de CI. O dispatch manual continua executando o modo de
dependencia solicitado. Esses eventos podem certificar o mesmo commit
separadamente. Um commit validado nao justifica ignorar outra execucao quando
dependencias de desenvolvimento podem mudar. Os workflows de publicacao de
pacotes e imagens continuam separados e mantem suas validacoes existentes.

## Fluxo do CI

```mermaid
flowchart TD
    Push[Push / PR / execucao manual]
    Core[test\nruff + ty + compile + pytest]
    Free[test-free-threaded\nregressao focada obrigatoria]
    Bind[Docker bind-host smoke\nraw + granian]
    Setup[setup\ngera matriz E2E]
    BuildNB[build-netbox-image\npull ou build NetBox uma vez]
    BuildSvc[prepare-e2e-service-images\nPostgreSQL + Redis + nginx]
    BuildPM[prepare-proxmox-image\nimagens mock Proxmox]
    BuildPB[build-proxbox-image\ntargets Proxbox API]
    E2E[e2e-docker\nmatriz transporte x versao NetBox]

    Push --> Core
    Push --> Free
    Push --> Bind
    Push --> Setup
    Setup --> BuildNB
    Setup --> BuildPM
    Setup --> BuildPB
    Push --> BuildSvc
    Core --> E2E
    Setup --> E2E
    BuildNB --> E2E
    BuildSvc --> E2E
    BuildPM --> E2E
    BuildPB --> E2E
```

O CI prepara imagens Docker uma vez como artefatos temporarios do workflow, e
cada job da matriz E2E carrega esses artefatos antes de subir a stack. Isso
evita pulls repetidos do Docker Hub e rebuilds do Proxbox API em uma matriz
grande de versoes do NetBox. Imagens oficiais de Python, PostgreSQL, Redis,
nginx e a base fallback do NetBox sao baixadas por `mirror.gcr.io/library` para
evitar falhas por cota do Docker Hub. A imagem mock do Proxmox e construida a
partir do pacote local `proxmox-mock/` com `Dockerfile.dev` para cada marcador
de servico `pve`, `pbs` e `pdm`. Essa receita baseada no lock e exclusiva para
desenvolvimento e CI E2E; o `proxmox-mock/Dockerfile` package-first exige um
contexto de release qualificado e e usado somente pelo workflow de imagem com
aprovacao separada. O job do NetBox baixa a imagem publica quando disponivel e faz
fallback para build a partir do codigo-fonte quando a imagem do registro nao
existe. Esse build fallback segue a base atual do `netbox-docker`,
`ubuntu:26.04`, usando a referencia via mirror.

O job nao bloqueante `test-free-threaded` e um probe focado de compatibilidade
com Python 3.14t, nao uma declaracao de suporte ao modo livre de GIL. Ele
instala somente as dependencias focadas necessarias para compilar e importar o
pacote e executar
`python -m scripts.verify_free_threaded_auth_heartbeat`, que exercita de forma
deterministica o heartbeat da reserva de autenticacao. A suite completa permanece
nos Pythons suportados porque o teardown do event registry da extensao C do
SQLAlchemy pode causar segfault durante `engine.dispose()` no runtime free-threaded,
mesmo com `PYTHON_GIL=1`.

## Stack E2E

O `ci.yml` sobe uma stack real e verifica que o `proxbox-api` consegue
autenticar, configurar endpoints do NetBox e rodar testes de sincronizacao em
todos os transportes suportados.

```mermaid
flowchart LR
    GA[GitHub Actions runner]

    subgraph Stack[Docker network: proxbox-e2e]
        NB[Container NetBox\nnetbox-proxbox instalado]
        NGINX[nginx HTTPS opcional]
        API[Container proxbox-api\ntarget raw, nginx ou granian]
        PM[Container mock Proxmox\nproxmox-mock local]
        PMTLS[Adaptador TLS com CA\nsomente qualificacao PVE]
        PG[(PostgreSQL)]
        RD[(Redis)]
    end

    GA --> NB
    GA --> API
    GA --> PM
    NB --> PG
    NB --> RD
    API -->|REST NetBox| NB
    API -->|API Proxmox| PM
    API -->|Endpoint PVE configurado| PMTLS
    PMTLS -->|Upstream HTTP| PM
    NGINX --> NB
```

Regras importantes do E2E:

- A prontidao do NetBox aguarda ate 20 minutos por migracoes/indexacao.
- `/api/status/` precisa estar pronto antes de configurar tokens e endpoints.
- Imagens Docker sao carregadas a partir de artefatos preparados; os jobs da
  matriz E2E nao fazem pull do Docker Hub nem rebuild direto dos conteineres
  Proxbox API.
- Containers mock do Proxmox usam o pacote local de mock schema-driven e expoem
  `PROXMOX_MOCK_SERVICE` para validar o marcador ativo em testes PBS/PDM.
- Cada perna PVE da matriz registra um endpoint Proxmox correspondente no backend
  standalone e no netbox-proxbox. Como o cliente configurado do backend usa HTTPS
  enquanto o mock descartavel publica HTTP, um adaptador nginx local ao job
  apresenta a CA do job e encaminha para o mock real. A qualificacao descobre o
  nome do cluster mock por `GET /proxmox/cluster/status` e exige HTTP 200 nas
  requisicoes dry-run, inicial e repetida de `GET /sync/individual/cluster`. A
  primeira sincronizacao precisa reportar `created`, e a repeticao precisa
  reportar `unchanged`. As pernas PBS e PDM ignoram essa verificacao porque os
  mocks desses servicos nao implementam o contrato de status de cluster do PVE.
- Testes Docker com mock Proxmox usam o marker `mock_http`.
- A passagem em processo com `MockBackend` roda separadamente com o marker
  `mock_backend`.
- Eventos de release rodam modos `dev` e `pypi` do `netbox-proxbox`; CI normal
  de push/PR usa o modo de desenvolvimento.

## Validacao de release

O CI pré-carrega três imagens fixadas por digest para a versão offline. O Python 3.14 Alpine fornece o ambiente de execução e um ambiente virtual limpo, a imagem raw anterior fornece apenas `ssh` e `ssh-keyscan`, e a imagem uv fornece o instalador. O CI compila o pacote fonte verificado sem acesso à rede e confere o ambiente Python, a importação da aplicação, o Uvicorn e as ferramentas OpenSSH.

```mermaid
sequenceDiagram
    participant Tag as Tag de versao
    participant WF as publish-testpypi.yml
    participant TP as TestPyPI
    participant PY as PyPI
    participant DH as Docker Hub
    participant E2E as Stack E2E NetBox

    Tag->>WF: vX.Y.ZrcN
    WF->>WF: Validar pyproject + uv.lock + tag
    WF->>TP: Publicar proxbox-api
    WF->>TP: Reinstalar a versao exata em Python 3.14
    WF->>WF: Rodar lint, tipos, compile, import, schema e pytest

    Tag->>WF: GitHub Release publicada para vX.Y.Z ou vX.Y.Z.postN
    WF->>E2E: Rodar E2E pre-publicacao com dependencias dev
    WF->>PY: Publicar proxbox-api
    WF->>PY: Reinstalar pacote exato
    WF->>DH: Publicar imagens raw, nginx, granian + variantes experimentais PyO3/Rust
    WF->>E2E: Rodar E2E pos-publicacao com pacote + imagem publicados
```

Uploads de pacote intencionalmente nao usam `twine --skip-existing`. Se alguma
validacao falhar depois do upload, publique uma versao fix-forward:
`vX.Y.ZrcN` para novas tentativas de release candidate no TestPyPI e
`vX.Y.Z.postN` para correcoes pos-release.

### Publicacao de pacote no Gitea

`.gitea/workflows/publish-gitea.yml` e o controle exclusivo de pacotes para o
Gitea Package Registry. Ele somente pode ser acionado a partir da `main`
canonica com uma tag imutavel exata. Ele nao espelha tags, cria releases no
GitHub, implanta servicos nem acessa ambientes de runtime.

O workflow faz checkout isolado da tag solicitada, valida sua versao, constroi
exatamente um wheel e um source distribution e registra tamanhos e digests
SHA-256 em um manifesto canonico. Por padrao, a versao deve estar ausente.
`resume_existing=true` so e aceito quando todos os artefatos existentes, o
vinculo ao repositorio, o commit de origem, os tamanhos e os digests coincidem
com o manifesto reconstruido. Os bytes do registro sao verificados antes da
publicacao do manifesto vinculado ao repositorio; portanto, o manifesto continua
sendo o sinal final de que a versao pode ser consumida.

O workflow usa o grupo de dependencias `publish` bloqueado pelo repositorio e o
secret existente `PKG_TOKEN`. Credenciais ficam limitadas aos passos que leem ou
escrevem no registro. Uma versao incompleta nunca e sobrescrita: a recuperacao
exige retomada com bytes identicos ou uma nova versao fix-forward.

### Entrega para implantacao externa

A publicacao do pacote produz o artefato publico terminal para implantacao
deste repositorio. O workflow de implantacao versionado no Gitea somente pode
consumir uma release publicada depois que o plano de controle externo vincular,
de forma independente, todos os valores abaixo a uma unica decisao imutavel:

- o repositorio e a tag imutavel da origem;
- o commit de origem registrado no manifesto canonico da release;
- o nome e a versao do pacote;
- os nomes, tamanhos e digests SHA-256 do wheel e da distribuicao de codigo-
  fonte; e
- o resultado exato de CI exigido pela politica desse sistema de implantacao.

O plano de controle externo controla autorizacao, selecao de ambiente, rollout,
verificacao de saude, rollback, retencao de auditoria e prevencao de replay. O
workflow versionado valida a autorizacao de uso unico e as identidades dos
artefatos antes de invocar pontos de entrada fixos do host. Esses controles
falham de forma fechada quando qualquer identidade ou digest divergir, enquanto
credenciais, topologia privada e a implementacao do rollout no host permanecem
fora do repositorio publico. O CI publico nao exige acesso a credenciais de
implantacao nem a ambientes de runtime.
