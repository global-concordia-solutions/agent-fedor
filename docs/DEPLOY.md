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

### Исходящий трафик (важно)

Офисный egress — российский IP, а **OpenRouter отвечает `403 Access denied by security policy`** на такие
адреса. Поэтому сервис ходит в провайдера через VPN-сервер:

- на `91.199.160.124` работает `connect-proxy.service` (`/usr/local/bin/connect-proxy.py`, HTTP CONNECT,
  слушает только `127.0.0.1:8888`);
- в LXC 209 — `fedor-proxy.service`: `ssh -N -L 127.0.0.1:8888:127.0.0.1:8888 root@91.199.160.124`
  (ключ ограничен `permitopen`), сервису заданы `HTTPS_PROXY`/`HTTP_PROXY`, `git config http(s).proxy`;
- модель Pi — `openrouter/~anthropic/claude-sonnet-latest` через враппер `/usr/local/bin/pi-review`
  (`AGENT_COMMAND=/usr/local/bin/pi-review`).

FRP для этого не подходит: он публикует порты офисной стороны на сервере (входящее направление),
а тут нужен forward-туннель наружу.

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

## OCR-режим (open-code-review рядом с Pi)

С 2026-11-27 в сервисе два бэкенда ревью, маршрутизация — по метке PR:

| Метка | Бэкенд | Поведение |
|---|---|---|
| `need_review` | Pi (`pi-review`) | как раньше: комментарии, реплаи, апрув |
| `need_review_ocr` | OCR (`ocr review`) | только комментарии к диффу + summary, **без апрува** |

Метка `need_review` и Pi-путь при этом не менялись. Если на PR висят обе метки —
побеждает `need_review_ocr` (явный признак «прогнать OCR»); после снятия метки PR
снова обслуживается Pi.

**Текущий режим (с 2026-11-27): OCR выключен** — `OCR_ENABLED=false` в
`/etc/agent-fedor/env.conf`, метка `need_review_ocr` игнорируется, все PR идут в Pi.
Код бэкенда и метка сохранены как запасной путь; включается строкой `OCR_ENABLED=1`
(см. «OCR-режим» ниже). Промпт Pi — `src/github/prompt.py`, разбор и сухой прогон —
`docs/PROMPT.md`.

### Как это работает

1. Webhook (тот же App, тот же `/webhook`) видит `opened`/`synchronize`/`labeled`
   и вызывает `_resolve_backend()` (`src/github/main.py`).
2. Для `ocr` код клонирует PR (как для Pi) и запускает
   `ocr review --repo <clone> --from <base.sha> --to <head.sha> --format json
   --audience agent --output <clone>/.ocr-report.json` (`src/github/reviewers/ocr.py`).
3. JSON-отчёт маппится в один review с inline-комментариями (`event=COMMENT`).
   Находки без строки, а также всё сверх `OCR_MAX_COMMENTS`, уходят в тело review.
   Если GitHub отклоняет batch (422 — строка вне диффа), комментарии постятся
   по одному, а невлезшие перечисляются отдельным issue-комментарием.
   Пустой результат → один issue-комментарий «проблем не найдено».
4. Апрува нет никогда: `need_review_ocr` — только комментарии, чтобы сравнение с Pi
   было безопасным.

OCR не участвует в диалоге: комментарии разработчиков, ревью-треды и issue-комментарии
по-прежнему обрабатывает только Pi (и только если есть `need_review`).

### Установка на LXC 209 (факт 2026-11-27)

`npm` внутри контейнера сломан (пакет `minipass-flush` падает на
`Class extends value undefined`), поэтому ставили статический бинарь install-скриптом,
а не `npm i -g`:

```sh
curl -fsSL https://open-code-review.ai/install.sh -o /tmp/ocr-install.sh   # фактически open-codereview.ai
sh /tmp/ocr-install.sh          # → /usr/local/bin/ocr
ocr version                     # open-code-review v1.14.4 (linux/amd64)
```

`git` в контейнере 2.39.5 (OCR в документации просит ≥ 2.41) — на v1.14.4 range-review
отработал нормально, апгрейд git не потребовался.

Бинарь ставится в `/usr/local/bin/ocr`; в юните `agent-fedor.service` PATH уже включает
`/usr/local/bin`, но `OCR_BIN` всё равно задан абсолютным путём (pct exec даёт урезанный PATH).

### Переменные окружения (`/etc/agent-fedor/env.conf`)

```dotenv
OCR_ENABLED=1
OCR_BIN=/usr/local/bin/ocr
OCR_LABEL=need_review_ocr
OCR_LLM_URL=https://openrouter.ai/api/v1
OCR_LLM_MODEL=anthropic/claude-sonnet-4.5
OCR_LLM_TOKEN=<тот же ключ OpenRouter, что и у Pi>
OCR_LLM_PROTOCOL=openai
OCR_LLM_TIMEOUT=300
OCR_HTTPS_PROXY=http://127.0.0.1:8888
OCR_REVIEW_TIMEOUT=1200
OCR_CONCURRENCY=8
OCR_MAX_COMMENTS=40
OCR_LOG_DIR=/var/log/agent-fedor
```

- `OCR_LLM_TOKEN` — значение `OPENROUTER_API_KEY` из того же `env.conf`; ключ не
  копируется между машинами и не печатается в логах.
- `OCR_HTTPS_PROXY` обязателен: офисный IP получает от OpenRouter `403`, прокси
  `fedor-proxy.service` (`127.0.0.1:8888`) решает это (проверено: direct → 403, proxy → 200).
  Код подставляет его в `HTTPS_PROXY`/`HTTP_PROXY` только процессу `ocr`.
- Дешёвая альтернатива модели, если нужен минимальный расход:
  `OCR_LLM_MODEL=google/gemini-2.5-flash` (модель обязана уметь tool calling).

### Логи и разбор провалов

- journald: `journalctl -u agent-fedor -f` — строки `ocr review finished in ...`,
  `OCR report for ... status=... comments=...`, `OCR review posted ...`.
- `OCR_LOG_DIR` (по умолчанию `/var/log/agent-fedor` при заданном значении):
  на каждый прогон `<timestamp>-<sha12>.json` (сырой отчёт) и `.stderr.log`.

### Отключение

```sh
# убрать/обнулить OCR_ENABLED в /etc/agent-fedor/env.conf
systemctl restart agent-fedor
```

После `OCR_ENABLED=0` метка `need_review_ocr` игнорируется (в логах `Ignored PR #N:
no review label`), Pi-путь не затронут.

### Проверка на живом PR

```sh
# 1. поставить метку need_review_ocr на PR (Pi-метку не снимать)
# 2. в журнале: "Handling label added ... via ocr" → "OCR review posted on ..."
journalctl -u agent-fedor -n 50 --no-pager
# 3. снять метку need_review_ocr, чтобы PR вернулся к Pi
```

Сравнение OCR и Pi на одном PR: `docs/OCR-VS-PI.md`.
