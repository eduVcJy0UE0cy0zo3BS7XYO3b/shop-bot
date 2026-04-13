# telegram-buffer

Почтовый ящик для Telegram-бота, который не теряет сообщения пока ты оффлайн.

## Зачем

Не у каждого бизнеса есть сервер, работающий 24/7. Есть мастерские, фрилансеры,
репетиторы, небольшие магазины — люди, у которых «сервер» это ноутбук на кухонном
столе. Бизнес начинается, когда открываешь крышку, и заканчивается, когда
закрываешь.

Telegram-бот для такого бизнеса — удобный канал связи с клиентами, но у него есть
проблема: если бэкенд бота выключен, Telegram через несколько часов перестаёт
доставлять вебхуки и сообщения теряются.

**telegram-buffer** решает это: облачный буфер принимает сообщения круглосуточно,
а локальный клиент забирает их когда ты вернулся к ноутбуку. Ни одно сообщение
не теряется, даже если ноутбук был выключен неделю.

Стоимость — $0 (Cloudflare Free Plan: 100k запросов в день, 1000 сообщений в день).

## Как это работает

Telegram шлёт вебхуки на Worker, который сохраняет каждый апдейт в Cloudflare KV.
Worker — тупая труба: без доменной логики, без обработки сообщений. Когда ты
запускаешь клиент (вручную или по крону), он забирает все накопленные апдейты,
обрабатывает, отвечает пользователям через Telegram Bot API, и подтверждает
обработку буферу. Подтверждённые апдейты удаляются из KV.

Дедупликация на стороне клиента через SQLite — если апдейт уже был обработан,
он просто подтверждается без повторной обработки (at-least-once delivery).

> KV в Cloudflare eventually consistent — при высокой нагрузке апдейт может
> появиться в list() с небольшой задержкой. Для этого сценария это не проблема.

## Предварительные требования

- Node.js 18+ и npm
- Python 3.11+
- Аккаунт [Cloudflare](https://dash.cloudflare.com/sign-up)
- Бот в Telegram (создай через [@BotFather](https://t.me/BotFather), команда `/newbot`)

## 1. Настройка Worker'а

```bash
cd worker
npm install
npx wrangler login
```

Создай KV namespace:

```bash
npx wrangler kv namespace create UPDATES
```

Команда выведет id — вставь его в `wrangler.toml` вместо `<PASTE_KV_ID_HERE>`.

Задай секреты:

```bash
# Токен для проверки вебхуков от Telegram (придумай сам)
npx wrangler secret put TELEGRAM_WEBHOOK_SECRET

# Токен для авторизации клиента (тот же что в .env клиента)
npx wrangler secret put PICKUP_TOKEN
```

Деплой:

```bash
npx wrangler deploy
```

Запомни URL из вывода — это твой `BUFFER_URL`.

## 2. Регистрация вебхука в Telegram

```bash
curl -X POST "https://api.telegram.org/bot<YOUR_BOT_TOKEN>/setWebhook" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "<YOUR_WORKER_URL>/webhook",
    "secret_token": "<YOUR_TELEGRAM_WEBHOOK_SECRET>"
  }'
```

`secret_token` — тот же что задал через `wrangler secret put TELEGRAM_WEBHOOK_SECRET`.

## 3. Настройка клиента

```bash
cd client
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Скопируй и заполни `.env`:

```bash
cp .env.example .env
# Отредактируй .env — подставь свои значения
```

Запуск:

```bash
source .env
python shop.py
```

## 4. Утилиты

**Просмотр базы клиентов и обработанных апдейтов:**

```bash
python db_view.py
```

**Проверка потребления ресурсов Cloudflare (Free Plan):**

```bash
python cf_usage.py
```

Требует две дополнительные переменные в `.env`:
- `CLOUDFLARE_ACCOUNT_ID` — из URL дашборда (`dash.cloudflare.com/<account_id>`)
- `CLOUDFLARE_API_TOKEN` — создать на [dash.cloudflare.com/profile/api-tokens](https://dash.cloudflare.com/profile/api-tokens) (шаблон "Read All Resources")

Показывает Workers-запросы (точные) и KV-операции (оценка) относительно дневных лимитов Free-плана. Ботлнек — 1000 KV writes в день (= 1000 входящих сообщений).

## 5. Автозапуск по расписанию (опционально)

### cron (каждые 5 минут)

```bash
crontab -e
```

Добавь строку:

```
*/5 * * * * cd /path/to/telegram-buffer/client && source .venv/bin/activate && source .env && python shop.py >> /tmp/telegram-buffer.log 2>&1
```

### systemd timer

Создай `/etc/systemd/user/telegram-buffer.service`:

```ini
[Unit]
Description=Telegram Buffer Client

[Service]
Type=oneshot
WorkingDirectory=/path/to/telegram-buffer/client
EnvironmentFile=/path/to/telegram-buffer/client/.env
ExecStart=/path/to/telegram-buffer/client/.venv/bin/python shop.py
```

И `/etc/systemd/user/telegram-buffer.timer`:

```ini
[Unit]
Description=Run Telegram Buffer Client every 5 minutes

[Timer]
OnCalendar=*:0/5
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
systemctl --user enable --now telegram-buffer.timer
```
