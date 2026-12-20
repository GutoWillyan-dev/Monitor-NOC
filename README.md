# Monitor NOC — v0.9.1 | Diagnóstico de conectividade e identificação de NVR

Aplicação desktop para Windows, em Python + Tkinter + SQLite, para testar a comunicação com os NVRs das unidades e ajudar a separar problemas de rota/VPN, portas, serviços HTTP e RTSP.

## Atualizar pelo Git

1. Abra a pasta do projeto no VS Code.
2. Execute `git pull origin main`.
3. Execute `Iniciar.bat`.

O inicializador recria `releases/MonitorNOC_0.9.1_app.zip` a partir de `src/connectivity_gui.py`, extrai o pacote para `_runtime` e abre a interface. Isso evita iniciar um ZIP antigo após atualizar o código.

Requisitos: Windows 10/11, Python 3.10+ com Tkinter e Windows PowerShell. A interface v0.9.1 usa apenas bibliotecas padrão do Python. A base SQLite fica em `_runtime/data/` e permanece local no computador.

## O que mudou na v0.9.1

- **RTSP descrito corretamente:** uma resposta ao método `OPTIONS` agora aparece como `RTSP RESPONDE — STREAM NÃO VALIDADO`. Isso confirma que o serviço RTSP respondeu, mas não afirma que o NVR abriu um stream ou entregou quadros de vídeo.
- **Segurança de credenciais:** o teste de login não envia autenticação HTTP Basic, pois Base64 não protege a senha. O login Digest continua disponível. Quando a porta é HTTPS, o certificado é validado antes de enviar credenciais; certificados inválidos não são aceitos no teste de login.
- **Interceptação tratada como suspeita:** a verificação contra um IP reservado passou a ser apresentada como indício de proxy/NAT/interceptação, e não como prova definitiva.
- **Diagnóstico mais rápido:** o teste de portas de várias unidades selecionadas agora usa até quatro unidades em paralelo.
- **Mensagens mais precisas:** porta TCP aberta não é descrita como prova de que o NVR respondeu. A identidade do equipamento é verificada separadamente por respostas HTTP características.
- **Cache de interceptação protegido contra consultas simultâneas.**

## O que mudou na v0.9

- **Identificação do NVR:** examina respostas HTTP para distinguir Dahua/Intelbras, Hikvision, proxy/firewall, roteador e serviço HTTP não identificado.
- **Porta do monitoramento:** testa sempre a porta 9090, além da porta cadastrada para a unidade e das portas HTTP 80/443.
- **Serviço RTSP:** envia `OPTIONS` para a porta 554 sem credenciais e registra se o serviço respondeu.
- **Login opcional:** o operador pode informar usuário e senha do NVR para validar autenticação Digest. As credenciais ficam somente em memória durante a verificação e não são gravadas no SQLite, CSV ou código.
- **Detecção de possível interceptação:** compara as portas com um IP reservado para documentação, para procurar indícios de que um equipamento no caminho esteja atendendo a conexão.
- Nova coluna **Verificação do NVR**, histórico próprio no SQLite (`nvr_checks`) e campos adicionais no CSV.

## O que foi preservado da v0.8.1

- Importação do bloco `$unidades = @(...)` sem executar o arquivo PS1.
- Siglas internas estáveis para unidades sem sigla, evitando que uma unidade substitua outra no SQLite.
- Ping sem resposta não é tratado como prova de que o NVR está desligado.
- Teste TCP independente do ping.
- Registro do IP de origem escolhido pelo Windows para a rota até o destino.
- Testes selecionados com até quatro unidades em paralelo.
- Preservação dos scripts personalizados durante a importação.

## Fluxo de uso

1. Clique em **Importar arquivo PS1** e selecione o script que contém `$unidades = @(...)`. O Monitor NOC lê apenas sigla, nome e IP; não executa o conteúdo do PS1 importado.
2. Selecione uma ou mais unidades (Ctrl/Shift) ou use **Selecionar todas**.
3. Clique em **Testar selecionadas** para executar ICMP e TCP na porta cadastrada.
4. Use **Diagnosticar portas** para procurar portas comuns e identificar possíveis interceptações.
5. Use **Verificar NVR** para identificar o serviço HTTP do equipamento, testar a porta 9090, verificar a porta cadastrada e consultar se o serviço RTSP responde.
6. Informe as credenciais somente se desejar validar o login Digest. O teste não envia autenticação Basic.
7. Clique em **Exportar CSV** para salvar os resultados.

## Como interpretar os resultados

| Resultado | Significado |
|---|---|
| `ONLINE — TCP ACESSÍVEL` | O destino aceitou TCP na porta cadastrada. Ainda não confirma, sozinho, que seja o NVR. |
| `NVR CONFIRMADO NA PORTA DO MONITORAMENTO (9090)` | A porta 9090 respondeu com uma assinatura HTTP identificada como Dahua/Intelbras ou Hikvision. |
| `NVR RESPONDE NA 80, MAS NÃO NA 9090` | O NVR foi identificado na porta 80, mas não na porta 9090 que o cliente de monitoramento usa para esse cadastro. |
| `RTSP RESPONDE — STREAM NÃO VALIDADO` | O serviço RTSP respondeu ao `OPTIONS`. Não confirma autenticação RTSP, abertura de stream, transporte RTP nem chegada de quadros. |
| `PORTAS POSSIVELMENTE INTERCEPTADAS` | O teste encontrou indício de que a rede pode estar respondendo por um IP reservado. É necessário confirmar por outro caminho. |
| `SEM RESPOSTA — VERIFICAR ROTA/VPN/FIREWALL` | Não houve confirmação por ICMP/TCP. Não é prova de que o NVR esteja desligado. |

## Portas verificadas

| Porta | Uso comum |
|---:|---|
| 80 / 443 | Interface web / HTTP e HTTPS |
| 554 | Serviço RTSP |
| 8000 | Hikvision SDK |
| 8080 | HTTP alternativo |
| 9090 | Porta cadastrada no cliente de monitoramento / possível redirecionamento |
| 34567 | XMEye / Xiongmai |
| 37777 | Intelbras / Dahua SDK |

As portas são referências comuns e podem ser alteradas na configuração do equipamento. Não altere a porta de cadastro apenas porque uma porta diferente aceitou TCP; primeiro confirme a identidade do serviço e a configuração esperada pelo sistema de monitoramento.

## Escopo e limitações importantes

- Os testes são executados **a partir do computador onde o Monitor NOC está aberto**. O campo `ROTA/ORIGEM` mostra a interface/IP de origem escolhido pelo Windows.
- A aplicação ainda **não executa testes dentro do servidor central de monitoramento** e não consulta uma API da plataforma. Portanto, um resultado positivo local não prova que o servidor central consiga alcançar o NVR ou receber o stream.
- O teste RTSP atual envia `OPTIONS` e verifica a resposta do serviço. Ele ainda não executa `DESCRIBE/SETUP/PLAY` nem confirma pacotes RTP ou quadros de vídeo.
- Para uma validação ponta a ponta, será necessário implementar um teste de stream com canal e caminho RTSP confirmados, além de um teste a partir do servidor central ou de um agente autorizado nesse servidor.
- A porta 9090 é tratada como porta do NVR cadastrada no cliente de monitoramento; não é a porta de acesso ao servidor central.

## Cadastro e scripts personalizados

Clique em **Adicionar unidade** para cadastrar sigla, nome, IP/hostname e porta. O programa gera um código PowerShell individual que pode ser editado e salvo.

Scripts personalizados são executados localmente com as permissões da conta Windows. Revise o conteúdo antes de executar e não inclua senhas ou tokens no script. A aplicação pede confirmação antes de executar códigos personalizados.

## Desenvolvimento e testes

- Código-fonte da interface: `src/connectivity_gui.py`.
- Testes automatizados: `python -m unittest discover -s tests -v`.
- Gerar pacote manualmente: `python build_release.py`.
- O `Iniciar.bat` também gera o pacote automaticamente antes de extrair para `_runtime`.
- `main.py`, `core.py` e `discovery.py` na raiz são arquivos legados da interface 0.6; não são iniciados pelo `Iniciar.bat` da v0.9.1.

## Dados locais

A base SQLite fica em `_runtime/data/` e não é enviada ao Git. Nenhum usuário, senha ou token é armazenado no repositório.