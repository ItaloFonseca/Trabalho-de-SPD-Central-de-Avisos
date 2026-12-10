# Central de Avisos Acadêmicos

Protótipo acadêmico desenvolvido para a disciplina de Sistemas Paralelos e Distribuídos. A aplicação usa FastAPI e SQLite. Os processos de notificações, IA e publicação em redes sociais são opcionais e executados separadamente.

## Requisitos

- Python 3.11 ou superior
- Windows, macOS ou Linux

## Instalação e execução local

Na pasta do projeto, crie e ative um ambiente virtual e instale as dependências:

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

macOS/Linux:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Abra http://localhost:8000. O banco `spd.db` é criado localmente na primeira execução e não deve ser versionado.

## Acesso de demonstração

A aplicação cria contas fictícias na primeira execução. A senha de demonstração é `SPD2026!`:

| Perfil | E-mail |
|---|---|
| Secretaria | `secretaria@example.com` |
| Professora | `professora@example.com` |
| Aluna | `aluna@example.com` |

Essas contas servem somente para demonstração local. Troque os dados antes de qualquer implantação pública.

## Processos opcionais

Com o ambiente virtual ativado, execute cada worker em um terminal separado:

```bash
python worker.py
python worker_ia.py
python worker_imagem.py
python worker_telegram.py
python worker_facebook.py
python worker_instagram.py
```

Os workers externos precisam de credenciais fornecidas por variáveis de ambiente. Configure apenas os serviços que pretende usar: `GEMINI_API_KEY`, `CLOUDFLARE_ACCOUNT_ID` e `CLOUDFLARE_API_TOKEN`, `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID`, `FACEBOOK_PAGE_ID` e `FACEBOOK_PAGE_ACCESS_TOKEN`, ou as variáveis `INSTAGRAM_*`. Para envio real de e-mail, configure `SMTP_HOST` e as credenciais SMTP. Sem credenciais, os serviços externos não poderão realizar operações reais. Nunca inclua chaves ou tokens no Git.

O servidor de imagens públicas opcional pode ser executado com `python public_image_server.py`.

## Estrutura

- `app/`: aplicação web, modelos, templates e estilos.
- `prompts/`: prompt usado pelo worker de IA.
- `worker*.py`: processos em segundo plano opcionais.
- `uploads/`: destino local para imagens; os arquivos gerados são ignorados pelo Git.

Todas as publicações em redes sociais devem ser revisadas e iniciadas manualmente pela interface.
