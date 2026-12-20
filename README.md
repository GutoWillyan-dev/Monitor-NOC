# Monitor NOC — v0.8.1 | Teste seletivo de NVR (ICMP + TCP)

Interface desktop para Windows, em Python + Tkinter + SQLite, para testar a comunicação com os NVRs das unidades e diagnosticar problemas de rota/VPN.

## Atualizar pelo Git

1. Faça `git pull` na branch `main`.
2. Execute `Iniciar.bat`.
3. O inicializador recria `releases/MonitorNOC_0.8.1_app.zip` a partir de `src/connectivity_gui.py`, extrai o pacote para `_runtime` e abre a interface. Assim, não reutiliza um ZIP antigo após uma atualização do código.

É necessário Python 3.10+ e Windows PowerShell. A interface usa somente bibliotecas padrão do Python. A base SQLite fica em `_runtime/data/` e permanece local no computador. Os cadastros da v0.7/v0.8 são preservados e a tabela de histórico recebe as novas colunas por migração automática.

## O que mudou na v0.8.1

- A importação não perde unidades com sigla vazia ou `-`: cria uma sigla interna estável derivada do nome. Isso evita que uma unidade sobrescreva outra no SQLite.
- Falha de ping não é mais apresentada como prova de que o NVR está offline. O estado passa a ser `SEM RESPOSTA` (ICMP).
- A situação geral considera o resultado TCP: uma porta acessível confirma comunicação mesmo que o ping esteja bloqueado.
- O programa registra o IP de origem que o Windows escolheu para a rota até o destino. Isso ajuda a identificar qual interface/VPN está sendo usada, mas não comprova por si só que o firewall permite o tráfego.
- Os testes selecionados são executados com até quatro processos simultâneos, mantendo gravações no histórico serializadas.
- A tabela e o CSV exibem a situação consolidada e o IP de origem.

## Fluxo de uso

1. Clique em **Importar arquivo PS1** e selecione o script que contém o bloco `$unidades = @(...)`. São lidos somente sigla, nome e IP; o conteúdo do PS1 não é executado.
2. Selecione uma ou mais unidades (Ctrl/Shift) ou use **Selecionar todas**.
3. Clique em **Testar selecionadas**. O programa realiza três pings e testa a porta cadastrada, mesmo se o ping não responder.
4. Se a porta cadastrada não responder, use **Diagnosticar portas** para verificar portas comuns de NVR pela rede/VPN.
5. Se o diagnóstico identificar outra porta aberta, selecione as unidades e use **Definir porta**.
6. Clique em **Exportar CSV** para salvar os resultados da última execução.

## Como interpretar os resultados

| Situação | Significado |
|---|---|
| `ONLINE — TCP ACESSÍVEL` | O NVR aceitou uma conexão TCP na porta cadastrada. |
| `HOST RESPONDE — TCP NÃO ACESSÍVEL` | O ping respondeu, mas a porta cadastrada não aceitou conexão. |
| `HOST ALCANÇÁVEL — PORTA RECUSADA` | O destino respondeu, mas recusou a porta testada. |
| `SEM RESPOSTA — VERIFICAR ROTA/VPN/FIREWALL` | Ping e TCP não deram confirmação. Não é prova de que o NVR esteja desligado. |
| `SEM ROTA — VERIFICAR VPN/ROTEAMENTO` | O Windows não conseguiu selecionar uma rota utilizável para o endereço. |

**Importante:** ping bloqueado (ICMP) não significa NVR offline. `SEM RESPOSTA` significa que o computador não obteve confirmação; verifique rota, interface FortiClient, firewall e retorno da rede remota.

## Portas de NVR

A porta **9090** pode ser um redirecionamento configurado para DDNS. Pela VPN, o NVR pode responder em uma porta nativa diferente. O diagnóstico verifica:

| Porta | Uso comum |
|------:|-----------|
| 80 / 443 | Interface web |
| 554 | RTSP |
| 8000 | Hikvision SDK |
| 8080 | HTTP alternativo |
| 9090 | Porta redirecionada / cadastrada |
| 34567 | XMEye / Xiongmai |
| 37777 | Intelbras / Dahua |

- **ABERTA:** conexão TCP aceita.
- **RECUSADA:** o destino respondeu, mas recusou aquela porta.
- **SEM RESPOSTA:** não houve confirmação dentro do timeout; pode ser rota, VPN, firewall ou equipamento.

Uma porta aberta comprova conectividade TCP, não autenticação nem funcionamento do vídeo/stream.

## Cadastrar e editar unidades

Clique em **Adicionar unidade**, preencha sigla, nome, IP/hostname e porta. O programa gera um código PowerShell individual, que pode ser editado e salvo.

Para editar, selecione uma unidade e clique em **Editar código** (ou dê duplo clique). **Gerar código padrão** recria o modelo com os dados preenchidos.

Scripts personalizados são executados localmente com as permissões da conta Windows. Revise o conteúdo antes de executar e não inclua senhas ou tokens no script. A aplicação pede confirmação antes de executar códigos personalizados.

## Desenvolvimento e testes

- Código-fonte da interface: `src/connectivity_gui.py`.
- Testes automáticos: `python -m unittest discover -s tests -v`.
- Gerar pacote manualmente: `python build_release.py`.
- O `Iniciar.bat` também gera o pacote automaticamente a cada inicialização, antes de extraí-lo para `_runtime`.
- `main.py`, `core.py` e `discovery.py` na raiz são os arquivos da interface 0.6/consulta DDNS e não são iniciados pela versão 0.8.1.
- `releases/MonitorNOC_0.7_app.zip` permanece como versão anterior.

## Dados locais

A base SQLite fica em `_runtime/data/` e não é enviada ao Git. Nenhum usuário, senha ou token é armazenado no repositório.