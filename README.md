# Monitor NOC — importação de inventário

Aplicativo desktop Windows em Python/Tkinter para manter o inventário local de unidades, NVRs e câmeras e executar consultas de status em NVRs autorizados por IP ou DDNS.

## Iniciar
1. Instale Python 3.10 ou superior.
2. Execute `Iniciar.bat`.
3. Clique em **Importar planilhas** e selecione um ou vários arquivos Excel (.xlsx), CSV ou Markdown (.md).
4. Selecione a unidade e clique em **Testar unidade**.

O inicializador instala as dependências em um ambiente virtual local.

## Formato da planilha de equipamentos
O importador reconhece colunas equivalentes a:
- Nome / Equipamento
- URL de comunicação / IP
- URL de transmissão / RTSP
- Usuário
- Senha
- Protocolo
- Modelo (opcional)
- Unidade / Sigla / DDNS (opcionais)

Cada linha deve identificar o equipamento no campo Nome. Exemplos reconhecidos: `UFV V20 - ... - CAM01`, `... - CAM02` e `... - NVR`. O nome anterior ao sufixo CAM/NVR é usado como nome da unidade se não houver uma coluna Unidade. O código da unidade é inferido do nome se não houver Sigla.

O NVR é associado às câmeras identificadas no mesmo arquivo/unidade. A porta padrão do acesso web do NVR é 9090 quando a planilha traz apenas o host/IP; a porta RTSP padrão é 554. Se a porta real for diferente, informe-a na própria célula de endereço (host:porta). Endereços IP privados são guardados como acesso privado; nomes DDNS e endereços públicos como acesso público.

## Persistência e atualização
- Unidades, endereços, equipamentos, canais e histórico ficam no SQLite local em `data/monitor.sqlite3`.
- Reimportar uma unidade atualiza os registros correspondentes sem duplicar câmeras/NVRs.
- Senhas são guardadas no Gerenciador de Credenciais do Windows via keyring; não são gravadas em texto puro no SQLite ou no repositório.
- A base local `data/`, as planilhas e relatórios são ignorados pelo Git.

## Teste
O botão Testar unidade testa a porta do endpoint cadastrado. Se o NVR responder e houver credenciais guardadas, o aplicativo tenta consultar os estados de canais pelas rotas CGI/ISAPI atualmente implementadas. O resultado distingue ONLINE, OFFLINE e INDETERMINADO; ausência de resposta reconhecida não deve ser interpretada como câmera offline.

## Limitações importantes
- A leitura dos estados depende do modelo e firmware do NVR e dos endpoints CGI/ISAPI suportados. A implementação é experimental e precisa ser validada em cada família/modelo; um NVR acessível pela web pode responder 404/501 às rotas de API, sem que isso signifique indisponibilidade.
- Se o arquivo não contiver o NVR, o importador ainda cadastra a unidade/câmeras, mas não pode inventar o endereço do gravador.
- O importador associa as câmeras ao primeiro NVR encontrado na unidade; planilhas com múltiplos NVRs precisam de coluna/identificação de associação explícita em uma evolução futura.
- Senhas em planilhas devem ser tratadas como informação sensível. Restrinja o acesso aos arquivos originais e proteja a conta do Windows.
- HTTP transmite dados sem criptografia. Utilize apenas em rede confiável e quando o equipamento não oferecer HTTPS.
- Não houve validação de acesso nos NVRs reais nesta alteração.

## Desenvolvimento
```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```
