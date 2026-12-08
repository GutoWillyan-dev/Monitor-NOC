# Monitor NOC — v0.7 | Teste seletivo de NVR (Ping + TCP 9090)

Nova interface desktop para Windows, em Python + Tkinter + SQLite, baseada na lógica do arquivo `Teste_Geral_NVRs_Avantia_9090.ps1`.

## Atualizar pelo Git

1. Faça `git pull` na branch `main`.
2. Execute `Iniciar.bat`.
3. O inicializador extrai a versão atual do programa de `releases/MonitorNOC_0.7_app.zip` para `_runtime` e abre a interface.

É necessário Python 3.10+ e Windows PowerShell. A interface usa somente bibliotecas padrão do Python. A base SQLite fica em `_runtime/data/` e permanece local no computador.

## Fluxo de uso

1. Clique em **Importar arquivo PS1** e selecione o script que contém o bloco `$unidades = @(...)`. A aplicação importa somente sigla, nome e IP da lista; não executa o conteúdo do arquivo importado.
2. Selecione uma ou mais unidades na tabela (Ctrl/Shift para seleção múltipla), ou use **Selecionar todas**. Se houver uma busca ativa, a seleção em massa considera as unidades atualmente exibidas.
3. Clique em **Testar selecionadas**. Somente as unidades selecionadas serão testadas.
4. O teste padrão executa três pings (`ping.exe -n 3 -w 1000`) e verifica a porta TCP configurada (padrão 9090), independentemente do resultado do ping.
5. Clique em **Exportar CSV** para salvar os resultados da última execução.

## Cadastrar uma unidade

Clique em **Adicionar unidade**, preencha sigla, nome, IP/hostname e porta. O programa gera o código PowerShell individual daquela unidade. É possível ajustar o código no editor e salvar. O script salvo passa a ser usado nos próximos testes daquela unidade.

Para editar uma unidade existente, selecione exatamente uma linha e clique em **Editar código** (ou dê duplo clique na linha). O botão **Gerar código padrão** recria o modelo a partir dos campos preenchidos.

## Saída dos scripts personalizados

O código deve terminar retornando um objeto JSON com estas chaves: `Sigla`, `Unidade`, `IP_NVR`, `Ping`, `Respostas` e `Porta_9090`. O modelo gerado já respeita esse formato.

**Segurança:** scripts personalizados são executados localmente com as permissões da conta Windows do operador. Revise o conteúdo antes de salvar/executar. A aplicação pede confirmação antes de executar unidades marcadas como código personalizado. Não cole senhas ou tokens no script.

## Comportamento do teste

- 3 tentativas ICMP, timeout de 1 segundo cada.
- Teste TCP na porta configurada (9090 por padrão), mesmo quando o ping não responde.
- Classificação do ping: ONLINE, INSTÁVEL, OFFLINE ou SEM IP.
- Porta TCP: ACESSÍVEL, INACESSÍVEL ou INACESSÍVEL (TIMEOUT).
- Exportação CSV da última execução.

## Dados locais

A base SQLite fica em `_runtime/data/`; não é enviada ao Git. A versão anterior permanece disponível por `Iniciar_Monitor_NOC_Anterior.bat`.
