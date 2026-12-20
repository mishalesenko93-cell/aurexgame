# MATRESHKA VIRTIKI Telegram bot

Модульный магазинный Telegram-бот для заявок на покупку/продажу игровой валюты Matreshka RP. Пользовательские заявки не являются подтверждёнными сделками: заказ создаёт администратор или он подтверждает детали с клиентом. В проекте нет автоматического приёма платежей или автоматического перемещения игровой валюты.

## Запуск локально

Требуется Python 3.11+ и токен существующего бота из BotFather. Не отправляйте токен в чат и не добавляйте `.env` в Git.

```powershell
cd matreshka
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Заполните `.env`:

```dotenv
BOT_TOKEN=токен_существующего_бота
OWNER_ID=ваш_числовой_Telegram_ID
CHANNEL_URL=https://t.me/ваш_канал
ADMIN_IDS=
ADMIN_USERNAME=anklesy
DATABASE_URL=sqlite+aiosqlite:///./data/matreshka.sqlite3
REQUIRE_PROOF_DEFAULT=true
LOG_LEVEL=INFO
GIST_ID=
GITHUB_GIST_TOKEN=
BACKUP_ENCRYPTION_KEY=
```

`OWNER_ID` обязателен и является единственным неизменяемым владельцем. `ADMIN_IDS` — необязательный список начальных администраторов через запятую. После первого запуска права сохраняются в SQLite и управляются владельцем через панель. При изменении/удалении администратора используйте панель владельца; начальный список из `.env` загружается один раз.

Запуск:

```powershell
python main.py
```

База автоматически создаётся в `data/matreshka.sqlite3`. Файл `.env`, база и данные исключены из Git. Для локального запуска без `RENDER_EXTERNAL_URL` бот использует polling; настройки Gist нужны только для внешней резервной копии.

## Развёртывание на Render Free

Текущий polling-бот нельзя запустить как Background Worker на бесплатном тарифе Render. Для Free используйте **Web Service** и webhook-режим. Render задаёт `RENDER_EXTERNAL_URL` и `PORT`; публичный адрес не нужно вписывать вручную. Создайте новый сервис, не изменяя `aurex-orderflow` — это отдельный проект.

Настройки Render:

- Repository: `mishalesenko93-cell/aurexgame`; Branch: `mishalesenko93-cell-aurex-coop-bot`; Root Directory: `matreshka`.
- Build Command: `pip install -r requirements.txt`; Start Command: `python main.py`; Instance Type: `Free`.
- Переменные: `BOT_TOKEN` (Secret), `OWNER_ID`, `ADMIN_USERNAME=anklesy`, `DATABASE_URL=sqlite+aiosqlite:///./data/matreshka.sqlite3`, `GIST_ID`, `GITHUB_GIST_TOKEN` (Secret), `BACKUP_ENCRYPTION_KEY` (Secret).

### Внешняя JSON-копия

Render Free не сохраняет локальные файлы между перезапусками. Поэтому бот перед стартом восстанавливает SQLite из зашифрованного JSON-файла `matreshka-backup.json` в GitHub Gist, сохраняет снимок после каждого webhook update, затем каждые пять минут и при штатном завершении. Данные в Gist зашифрованы Fernet; потеря ключа означает, что снимки нельзя будет расшифровать.

Создайте новый GitHub Personal Access Token с минимальным доступом `gist` и задайте его как `GITHUB_GIST_TOKEN` в Render Secrets. Не используйте токен, ранее отправленный в чат; отзовите его. Создайте Fernet key локально командой:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Скопируйте результат напрямую в Render как `BACKUP_ENCRYPTION_KEY` Secret; не отправляйте его в чат и не сохраняйте в Git. Укажите Gist ID в `GIST_ID`. Сохраните резервную копию ключа в надёжном месте — без него восстановить данные нельзя.

**Ограничение бесплатного тарифа:** Render Free может останавливать Web Service после 15 минут без входящих запросов и ограничивает бесплатные часы в месяц. Вебхук обычно разбудит сервис при сообщении, но ответ может задержаться; непрерывную доступность 24/7 Free не гарантирует. Не запускайте одновременно локальный polling с тем же `BOT_TOKEN`.

Если запускаете в Docker, Dockerfile находится в этой папке. Передайте переменные среды через секреты хостинга, не запекайте `.env` в образ.

## Функции

- Главное меню: купить, продать, прайс-лист, мои заказы, связаться с администрацией, канал.
- Покупка/скупка создаёт заявку в SQLite и уведомляет администрацию; номера серверов принимаются только от 1 до 34.
- Количество можно вводить слитно (`250000`) или с разделителями тысяч (`2.500.000`, `2 500 000`).
- Admin panel: просмотр заказов с пагинацией, принятие и отклонение с обязательной причиной, создание заказа клиенту, фото-подтверждение и статистика.
- Только `OWNER_ID` управляет администраторами, рассылкой и настройкой обязательного скриншота.
- Заказы имеют уникальный внешний номер `MV-YYYYMMDD-XXXXXX` и полную историю смены статусов.
- Фотография подтверждения хранится как Telegram `file_id`; файл не скачивается на сервер.
- SQLite — единое постоянное хранилище пользователей, заявок, заказов, ролей, настроек и истории.

Pillow не подключён: бот использует Telegram `file_id` для фото-подтверждений и не изменяет изображения, поэтому обработка изображений не требуется.

## Проверки

```powershell
python -m unittest discover -s tests -v
python -m compileall -q .
```
