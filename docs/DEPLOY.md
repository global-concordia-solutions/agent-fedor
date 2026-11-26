# Развёртывание Agent Fedor

## Основной вариант: LXC 209 + uv + systemd

LXC создаёт и настраивает пользователь на pve: **unprivileged LXC 209, `192.168.0.209`**. Никакие действия на pve из этого документа/репозитория автоматически не выполняются. Сервис работает напрямую в LXC, без Docker.

### Подготовить LXC

В контейнере установите Python 3.12+, Node.js 22.19+ (требование Pi), `git`, GitHub CLI (`gh`), `just` и `uv`. Создайте непривилегированного системного пользователя `fedor`, затем поместите checkout репозитория в `/opt/agent-fedor` и передайте его пользователю `fedor`.

Установите Pi CLI от имени `fedor`:

```sh
npm install --global @earendil-works/pi-coding-agent
pi --version
```

Создайте каталоги для репозиториев и состояния Pi:

```sh
install -d -o fedor -g fedor /var/lib/agent-fedor/repos /var/lib/agent-fedor/pi
```

Создайте `/opt/agent-fedor/.env` с настройками из `.env.example`. Внесите реальные значения вручную внутри LXC; не копируйте секреты из этой инструкции или Git. Задайте как минимум `GITHUB_WEBHOOK_SECRET`, `GITHUB_PRIVATE_KEY_PATH`, ключ провайдера Pi, а также:

```dotenv
AGENT_COMMAND=pi
AGENT_TIMEOUT=600
CLONE_DIR=/var/lib/agent-fedor/repos
GITHUB_PR_LABEL=Need review
PI_CODING_AGENT_DIR=/var/lib/agent-fedor/pi/agent
```

Файл приватного ключа GitHub App положите в LXC отдельно от репозитория и ограничьте права чтения пользователем сервиса (например, `root:fedor`, mode `0640`). Укажите его путь в `GITHUB_PRIVATE_KEY_PATH`. Секрет webhook и ключ провайдера храните только в `.env` с правами `0600`; `.env` не коммитить.

Установите зависимости проекта:

```sh
cd /opt/agent-fedor
sudo -u fedor uv sync --no-dev
```

### systemd

Создайте `/etc/systemd/system/agent-fedor.service`:

```ini
[Unit]
Description=Agent Fedor GitHub PR reviewer
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=fedor
Group=fedor
WorkingDirectory=/opt/agent-fedor
EnvironmentFile=/opt/agent-fedor/.env
ExecStart=/usr/local/bin/uv run --no-sync uvicorn src.github.main:app --host 0.0.0.0 --port 8000
Restart=unless-stopped
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Проверьте путь к `uv` (`command -v uv`) и скорректируйте `ExecStart`, если он отличается. Затем включите сервис:

```sh
systemctl daemon-reload
systemctl enable --now agent-fedor
systemctl status agent-fedor
curl --fail http://127.0.0.1:8000/health
journalctl -u agent-fedor -f
```

### Внешний доступ и GitHub

Сервис слушает порт `8000` в LXC. Для внешнего доступа сначала отдельно настройте сетевую публикацию через Caddy + FRP. Целевой FRP HTTP-порт: `43012` на `109.172.8.100`, далее поддомен вида `fedor.g-concordia.com` через Caddy с проксированием на `192.168.0.209:8000`. Настройка DNS, FRP, Caddy и firewall выполняется отдельно администратором; этот репозиторий их не меняет.

В настройках существующего GitHub App `gcs-fedor` (ID `2822626`) укажите webhook URL `https://<поддомен>/webhook`, выберите события `Pull requests`, `Issue comments`, `Pull request review comments` и `Pull request reviews`. Сгенерируйте webhook secret и настройте его в LXC вручную через `sshare`/принятый внутренний процесс управления секретами; приватный ключ App также берётся из существующей защищённой копии. После изменения `.env` перезапустите сервис и проверьте доставку webhook в GitHub.

Триггер для запуска — добавление метки `Need review` к PR. События `opened` и `synchronize` запускают ревью только если метка уже назначена; добавление другой метки не запускает ревью. Имя метки можно переопределить через `GITHUB_PR_LABEL`.

## Альтернатива: Docker Compose

`Dockerfile` и `docker-compose.yml` оставлены для окружений, где нужен Docker. Compose публикует порт только на loopback; внешний proxy должен обращаться к localhost на Docker-хосте.

```sh
cp .env.example .env
# Заполнить .env и положить приватный ключ в путь, заданный GITHUB_PRIVATE_KEY_PATH.
docker compose up -d --build
docker compose ps
curl --fail http://127.0.0.1:8000/health
```

Имена npm-пакета и Node.js runtime: `@earendil-works/pi-coding-agent`, Node.js 22.19+. Для Pi сохраняется каталог `/var/lib/agent-fedor/pi`; клонированные PR — в отдельном volume. Не помещайте `.env` или приватный ключ в образ.
