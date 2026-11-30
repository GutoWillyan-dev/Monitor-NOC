# Monitor NOC — v0.2

Aplicação desktop Windows para inventário e diagnóstico de NVRs autorizados via VPN ou DDNS. Python 3.10+ / Tkinter / SQLite. Integrações experimentais Dahua, Intelbras (CGI compatível) e Hikvision (ISAPI).

## Iniciar com interface gráfica no Windows

Após clonar ou baixar o projeto, dê duplo clique em `Iniciar.bat`. O inicializador prepara o ambiente Python e abre a janela. Python 3.10+ precisa estar instalado. As verificações e relatórios são exibidos na própria aplicação. A descoberta de câmeras é individual; testes coletivos são de conectividade, sem autenticação em massa.

## Executar no VS Code (PowerShell)
```powershell
git clone https://github.com/GutoWillyan-dev/Monitor-NOC.git
cd Monitor-NOC
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

1. Importe o CSV local fornecido (sigla, unidade, ddns, lan, modelo) ou o Markdown original.
2. Selecione uma unidade, informe os endpoints exatos dos NVRs (IP privado e/ou DDNS, protocolo e porta). Uma faixa CIDR não identifica o IP de um NVR. Cadastre separadamente cada NVR; DDNS compartilhado exige portas/identidade distintas.
3. Faça o teste de conectividade, individual ou de todas as unidades. Para consultar inventário pela API, selecione um NVR e informe a credencial de consulta na janela local. Confirme o endpoint correto. HTTPS com certificado válido é o padrão; HTTP exige autorização explícita e deve ser usado apenas em rede confiável.
4. Consulte o inventário, teste o ping das câmeras da LAN cadastrada e exporte resultados TXT. O histórico e inventário permanecem no SQLite local.

## Segurança e limites
- Não inclui credenciais, DDNS reais ou dados de clientes no Git. Dados em data/ e reports/ ignorados.
- Senhas apenas em memória nesta versão, sem persistência. Não reutiliza automaticamente credenciais em vários equipamentos.
- Consultas GET somente leitura, sem streams ou alterações de configuração; sem redirecionamentos, proxies ambientais ou tentativas repetidas de senha. O HTTP Digest é suportado; não envia Basic por HTTP.
- Falha 401 após autenticação indica credencial rejeitada ou restrição de acesso; 403 indica acesso negado. APIs incompatíveis não são classificadas como senha incorreta.
- DNS, TCP e ICMP não provam que um túnel VPN está ativo. Diagnóstico é indício, não confirmação. DDNS pode apontar para roteador NAT; endereço público não identifica necessariamente um NVR.
- As câmeras PoE podem não ter rota direta. Ping sem resposta não comprova equipamento desligado. Não testa gravação ou vídeo.
- Integrações dependem de firmware. Não houve validação nos NVRs reais. Não expor novas portas à internet.

## Referências técnicas
- Hikvision ISAPI: https://github.com/aaron-lopes-eng/Hikvision-DVR-NVR-ISAPI
- Dahua CGI: https://github.com/dannielperez/pydahua

## Validação
A execução gráfica e os testes em equipamentos reais ainda precisam ser validados no ambiente Windows do operador.
