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
GITHUB_PR_LABEL=need_review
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

Триггер для запуска — добавление метки `need_review` к PR. События `opened` и `synchronize` запускают ревью только если метка уже назначена; добавление другой метки не запускает ревью. Имя метки можно переопределить через `GITHUB_PR_LABEL`.

Если ревью **не удалось** (баланс провайдера, таймаут, сбой клонирования), Фёдор ставит метку `review_failed` и оставляет один нейтральный комментарий с инструкцией (без текста ошибки, без дополнительного вызова модели; повторные webhook комментарий не дублируют). Повтор: удалить `review_failed` и заново поставить `need_review`. Метка `review_failed` сама ревью не запускает. Имя настраивается `REVIEW_FAILED_LABEL`.

После того как ревью опубликовано, Фёдор **снимает метку** `need_review` с PR (best-effort, без падения ревью при ошибке GitHub API) — так метка значит «ждёт ревью», а не «было когда-то». Отключается через `REVIEW_REMOVE_LABEL=0`. Следствие: последующий push новые коммиты сам не перепроверит, метку нужно поставить заново. При ошибке ревью метка остаётся на месте.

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

## Как развёрнуто сейчас (2026-11-26, факт)

Развёрнуто на pve (2026-11-26) по варианту «LXC без Docker» (инфраструктурные правки — в
репозитории `office-infrastructure`):

| Что | Значение |
|---|---|
| Контейнер | unprivileged LXC **209** `agent-fedor`, `192.168.0.209/24`, gw `192.168.0.1`, 2 ядра / 2 ГБ / 16 ГБ, `nesting=1`, autostart |
| Код | `/opt/agent-fedor` (распакован из `git archive` коммита `63df8c7`, не git-checkout) |
| Python | `uv` в `/root/.local/bin`, привязанный CPython 3.12.16, `.venv` в `/opt/agent-fedor/.venv` |
| Node | 24.22.3 в `/usr/local` (**не 22.19+**: на Node 22 npm-пакет pi 1.6.1 падает с `ERR_REQUIRE_ESM`, нужен Node ≥ 22.12/24) |
| Pi | `npm i -g @earendil-works/pi-coding-agent@1.6.1`, бинарь `/usr/local/bin/pi` |
| `just` | 1.38.0 в `/usr/local/bin` (в bookworm пакета нет) |
| Окружение | `/etc/agent-fedor/env.conf` (0600) — **не** `.env`; systemd читает его через `EnvironmentFile` |
| Приватный ключ App | ожидается в `/etc/agent-fedor/github-app.pem` (0600) |
| Клоны PR | `/var/lib/agent-fedor/repos` |
| Юниты | `agent-fedor.service` (uvicorn `127.0.0.1:8000`), `frpc-awg.service` |
| Внешний вход | frpc → frps `109.172.8.100:7000` (kcp) → `43012` → Caddy vhost `fedor.demo.g-concordia.com` |
| Проверка | `https://fedor.demo.g-concordia.com/health` → `{"status":"ok"}` |

Сервис работает под `root` внутри LXC (контейнер однораздельный, это его единственная роль).

### Что осталось вручную (владелец)

1. Приватный ключ GitHub App `gcs-fedor` положить в LXC в `/etc/agent-fedor/github-app.pem`
   (`chmod 600`). Ключ не копируется автоматически: его вводят на самом контейнере.
2. В `/etc/agent-fedor/env.conf`: заменить `GITHUB_WEBHOOK_SECRET=CHANGE_ME` на секрет из GitHub App
   и добавить ключ провайдера для Pi (например `ANTHROPIC_API_KEY=...`) либо авторизовать Pi через
   `pi auth login`.
3. В настройках GitHub App: webhook URL `https://fedor.demo.g-concordia.com/webhook`, события
   `Pull requests`, `Issue comments`, `Pull request review comments`, `Pull request reviews`.
4. `systemctl restart agent-fedor` после правки env.
5. По желанию: завести в DNS `fedor.g-concordia.com` (CNAME → `web.g-concordia.com`) и добавить
   второй vhost в Caddy — сейчас используется имя под wildcard `*.demo.g-concordia.com`.

### Проверки после настройки

```sh
systemctl is-active agent-fedor frpc-awg
curl -sS http://127.0.0.1:8000/health
journalctl -u agent-fedor -n 50 --no-pager
# контрольный прогон агента от имени сервиса:
cd /opt/agent-fedor && pi -p "say hi" --mode text --no-session
```

На живом PR: добавить метку `need_review` → в логах `Handling label added`, затем `Agent completed`.

### Провайдер и исходящий трафик

Провайдер — **RouterAI** (`https://routerai.ru/api/v1`), модель `~deepseek/deepseek-v4-flash-latest`.
RouterAI доступен с российских адресов напрямую, поэтому egress-прокси (`fedor-proxy.service`,
`connect-proxy.service` на VPN-сервере) больше не нужен и в `env.conf` не задаётся: `HTTPS_PROXY`
/ `HTTP_PROXY` убраны. Юнит `fedor-proxy.service` можно оставить выключенным.

Настройка в контейнере:

1. `models.json` у сервиса (`/root/.pi/agent/models.json`, режим 0600) объявляет провайдера и модель:

   ```json
   {
     "providers": {
       "routerai": {
         "name": "RouterAI (GCS)",
         "baseUrl": "https://routerai.ru/api/v1",
         "api": "openai-completions",
         "apiKey": "$ROUTERAI_API_TOKEN",
         "authHeader": true,
         "models": [
           {
             "id": "~deepseek/deepseek-v4-flash-latest",
             "name": "DeepSeek V4 Flash Latest",
             "reasoning": true,
             "input": ["text"],
             "contextWindow": 1048576,
             "maxTokens": 32000
           }
         ]
       }
     }
   }
   ```

   Ключ не хранится в файле: `$ROUTERAI_API_TOKEN` подставляется из окружения сервиса
   (`/etc/agent-fedor/env.conf`, `EnvironmentFile` в юните).

2. `ROUTERAI_API_TOKEN=<ключ RouterAI>` — единственная строка, которую владелец вписывает вручную
   прямо в контейнере. Ключ не копируется между машинами и не печатается в логах.

3. Враппер `/usr/local/bin/pi-review` фиксирует провайдера и модель (на него смотрит
   `AGENT_COMMAND=/usr/local/bin/pi-review`):

   ```sh
   #!/bin/sh
   exec /usr/local/bin/pi --model 'routerai/~deepseek/deepseek-v4-flash-latest' "$@"
   ```

Проверка:

```sh
set -a; . /etc/agent-fedor/env.conf; set +a
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $ROUTERAI_API_TOKEN" \
  https://routerai.ru/api/v1/credits      # 200 = ключ живой
cd /tmp && /usr/local/bin/pi-review -p "say ok" --mode text --no-session   # печатает ok
```

### Промпт и workflow меток (034)

Промпт ревьюера — файл `prompts/review.md` в репозитории (правится как markdown,
без Python), методология — скилл `.pi/skills/code-review/SKILL.md`. Всё это
распаковывается в `/opt/agent-fedor` вместе с кодом; отдельных шагов установки нет.
Посмотреть готовый текст промпта, ничего не публикуя: `just prompt owner/repo N`.
Подробности — `docs/PROMPT.md`.

Метки рабочего процесса создаются автоматически при первом запуске:

| Метка | Кто ставит | Смысл |
|---|---|---|
| `need_review` | человек | запрос ревью, триггер |
| `in_review` | сервис | ревью идёт прямо сейчас |
| `need_fix` | агент | нужны правки, апрува нет |
| `ready_to_merge` | агент | проверено и одобрено |
| `review_failed` | сервис | ревью не выполнилось |

Имена переопределяются в `env.conf`: `REVIEW_IN_PROGRESS_LABEL`,
`REVIEW_NEED_FIX_LABEL`, `REVIEW_READY_LABEL`, `REVIEW_FAILED_LABEL`.

**Очередь.** `REVIEW_MAX_CONCURRENT` (по умолчанию 2) ограничивает число
одновременных ревью: метки на нескольких PR сразу не запускают все агенты, лишние
PR ждут в очереди и стартуют по мере освобождения слотов. PR, который уже в очереди
или в работе, второй раз не запускается (иначе два прогона снесли бы общий каталог
клона `<CLONE_DIR>/<head_sha>`). В журнале состояние видно по строкам
`Queued … N running, M waiting`, `Skip … a review is already running`,
`Already queued: …`.

### Ключ GitHub App и настройка webhook

Приватный ключ App кладётся в `/etc/agent-fedor/github-app.pem` вручную (не копируется автоматически).
После этого URL и секрет webhook прописываются по API скриптом в репозитории:

```sh
cd /opt/agent-fedor
set -a; . /etc/agent-fedor/env.conf; set +a
WEBHOOK_URL=https://fedor.demo.g-concordia.com/webhook \
  uv run --with pyjwt --with cryptography python scripts/setup-github-webhook.py
```

Скрипт печатает текущие и новые `url`/`content_type` (сам секрет не выводит) и список событий App —
события `Pull requests`, `Issue comments`, `Pull request review comments`, `Pull request reviews`
задаются в настройках App (API их менять не умеет).
