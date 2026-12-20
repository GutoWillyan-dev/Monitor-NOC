# Monitor NOC — v0.9.3 | Teste seletivo de NVR (ICMP + TCP + verificação do NVR)

Interface desktop para Windows, em Python + Tkinter + SQLite, para testar a comunicação com os NVRs das unidades e diagnosticar problemas de rota/VPN.

## Atualizar pelo Git

1. Faça `git pull` na branch `main`.
2. Execute `Iniciar.bat`.
3. O inicializador recria `releases/MonitorNOC_0.9.3_app.zip` a partir de `src/connectivity_gui.py`, extrai o pacote para `_runtime` e abre a interface. Assim, não reutiliza um ZIP antigo após uma atualização do código.

É necessário Python 3.10+ e Windows PowerShell. A interface usa somente bibliotecas padrão do Python. A base SQLite fica em `_runtime/data/` e permanece local no computador. Os cadastros da v0.7/v0.8/v0.8.1 são preservados e a tabela de histórico recebe as novas colunas por migração automática.

## O que mudou na v0.9.3

- **Porta 9090 prioritária:** a verificação HTTP começa pela porta 9090, usada neste ambiente para abrir a interface web Dahua e pelo cliente de monitoramento.
- **Testes independentes:** a aplicação tenta HTTP em 9090 mesmo quando a sondagem TCP isolada retorna timeout/sem resposta. Isso evita descartar uma interface web que abre no navegador.
- **Login na porta correta:** quando o NVR é identificado em 9090, a validação Digest usa essa mesma porta, sem trocar automaticamente para 80/443.
- **Portas 80/443 complementares:** continuam sendo examinadas para diagnóstico, mas uma resposta nelas não substitui a confirmação na porta 9090.
- **Teste de regressão:** incluído cenário em que TCP informa timeout, mas a resposta HTTP em 9090 identifica o Dahua.
- **Validação antes do pacote:** `build_release.py` compila o código antes de gerar o ZIP e informa arquivo/linha quando encontra sintaxe inválida.
- **Validação após extração:** `Iniciar.bat` compila o arquivo extraído antes de abrir a interface, evitando falha silenciosa por pacote inválido.

## Recursos de diagnóstico da v0.9

- **Verificar NVR:** em vez de só ver se a porta abre, pergunta ao equipamento quem ele é. Sem login, um NVR Dahua/Intelbras responde com `Digest realm="Login to <serial>"` e um Hikvision com o servidor/realm próprio. Assim o programa diferencia **o NVR** de **um firewall, proxy ou roteador** que esteja atendendo a porta no lugar dele.
- **Vídeo (RTSP 554):** envia um `OPTIONS` RTSP sem login. Se o NVR responder, o serviço RTSP respondeu ao OPTIONS a partir deste computador; isso não confirma autenticação, abertura de stream nem chegada de quadros de vídeo.
- **Porta do monitoramento (9090):** é sempre testada e destacada, porque é a porta que o sistema de monitoramento usa. Mesmo que a unidade esteja cadastrada com outra porta.
- **Detecção de interceptação:** testa as portas num IP que não existe (`203.0.113.1`, reservado para documentação). Se a rede "abrir" a conexão, aquela porta é atendida por um equipamento no caminho. Nesse caso o **Testar selecionadas** deixa de mostrar `ONLINE` e o **Diagnosticar portas** marca a porta como interceptada.
- **Login opcional:** o operador pode informar usuário e senha do NVR para confirmar que o login Digest funciona; autenticação Basic não é enviada por HTTP e ler o modelo do equipamento. Os dados ficam só na memória durante a verificação e **não são gravados**.
- Nova coluna **Verificação do NVR** na tabela, histórico próprio no SQLite (`nvr_checks`) e colunas extras no CSV.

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

## Verificar NVR (recomendado)

Selecione as unidades e clique em **Verificar NVR**. Para cada uma, o painel mostra as portas 9090 (monitoramento), a cadastrada, 80, 443, 37777, 8000 e o vídeo RTSP 554, e termina com uma **CONCLUSÃO** e um **O QUE FAZER**:

| Conclusão | Significado |
|---|---|
| `NVR CONFIRMADO NA PORTA DO MONITORAMENTO (9090)` | O próprio NVR respondeu na porta usada pelo monitoramento. |
| `NVR RESPONDE NA 80, MAS NÃO NA 9090` | O equipamento está lá, mas a porta do monitoramento não chega até ele (firewall/VPN/NAT) ou o monitoramento está com a porta errada. |
| `SEM COMUNICAÇÃO COM O NVR (PORTAS ATENDIDAS PELA REDE LOCAL)` | As portas "abertas" são atendidas pela rede deste computador, não pela unidade. O NVR não respondeu. |
| `QUEM RESPONDE É UM PROXY/FIREWALL/ROTEADOR, NÃO O NVR` | Há resposta HTTP, mas ela não é de um NVR. |
| `SEM COMUNICAÇÃO COM O NVR` | Nada respondeu. Verifique VPN, rota e energia/link da unidade. |

Além disso: `VÍDEO (RTSP) RESPONDE` indica que o serviço de vídeo é alcançável. `LOGIN OK` (se informado) confirma usuário e senha.

> Nunca registre senhas em campos de observação ou em scripts. O Monitor NOC não armazena credenciais.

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

Uma porta aberta comprova conectividade TCP, não autenticação nem funcionamento do vídeo/stream. Para isso, use **Verificar NVR**.

## Cadastrar e editar unidades

Clique em **Adicionar unidade**, preencha sigla, nome, IP/hostname e porta. O programa gera um código PowerShell individual, que pode ser editado e salvo.

Para editar, selecione uma unidade e clique em **Editar código** (ou dê duplo clique). **Gerar código padrão** recria o modelo com os dados preenchidos.

Scripts personalizados são executados localmente com as permissões da conta Windows. Revise o conteúdo antes de executar e não inclua senhas ou tokens no script. A aplicação pede confirmação antes de executar códigos personalizados.

## Desenvolvimento e testes

- Código-fonte da interface: `src/connectivity_gui.py`.
- Testes automáticos: `python -m unittest discover -s tests -v`.
- Gerar pacote manualmente: `python build_release.py`.
- O `Iniciar.bat` também gera o pacote automaticamente a cada inicialização, antes de extraí-lo para `_runtime`.
- `main.py`, `core.py` e `discovery.py` na raiz são os arquivos da interface 0.6/consulta DDNS e não são iniciados pela versão 0.9.
- `releases/MonitorNOC_0.7_app.zip` permanece como versão anterior.

## Dados locais

A base SQLite fica em `_runtime/data/` e não é enviada ao Git. Nenhum usuário, senha ou token é armazenado no repositório.

## Desenvolvimento e testes

- Código-fonte da interface: `src/connectivity_gui.py`.
- Testes automatizados: `python -m unittest discover -s tests -v`.
- Gerar pacote manualmente: `python build_release.py`.
- O `Iniciar.bat` valida a sintaxe, gera o pacote, extrai em `_runtime` e valida novamente antes de abrir a interface.
- A aplicação ainda não executa testes dentro do servidor central de monitoramento nem confirma a recepção de quadros de vídeo por RTSP.