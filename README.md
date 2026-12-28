# MediaGrab — Telegram-бот для видео и музыки

Пришлите боту в личный чат публичную ссылку. Он сразу начнёт искать видео
в лучшем качестве, которое можно отправить одним файлом. Перекодирования
видео нет. Для ручного выбора отправьте `/choose ссылка`.

Бот принимает ссылки HTTP и HTTPS с любых публичных доменов. Поиск ведёт
[yt-dlp](https://github.com/yt-dlp/yt-dlp), включая разбор страниц HTML5,
прямые ссылки на видео, потоки HLS и DASH. Возможность скачивания зависит
от сайта, доступа к ролику и наличия открытого потока.

| Площадка | Видео | MP3 | Примечание |
|---|---|---|---|
| ▶️ YouTube | ✅ | ✅ | нужен Node.js или Deno для полного набора форматов; при «подтвердите, что вы не робот» — cookies |
| 📸 Instagram | ✅ | ✅ | Reels/посты; чаще всего нужны cookies |
| 🎵 TikTok | ✅ | ✅ | обычно работает без cookies |
| 🧵 Threads | ✅ | ✅ | собственный парсер `video_versions` + fallback на yt-dlp |
| ✖️ X (Twitter) | ✅ | ✅ | видео из постов; NSFW-аккаунтам нужны cookies |
| 🎥 Rutube | ✅ | ✅ | без cookies |
| 🅥 VK Video | ✅ | ✅ | `vk.com/video...`, `vkvideo.ru`, `video_ext.php` |
| Другие сайты | По доступности | По доступности | Страница с плеером или прямая веб-ссылка |

Для быстрой реакции держите **один** экземпляр на постоянно включённом ПК
или сервере. Сон Windows останавливает обработку. GitHub Actions может
запускаться с задержками и подходит только для ограниченных по времени запусков.

---

## Быстрый старт

### Windows

```powershell
cd mediagrab
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy .env.example .env
notepad .env          # вставьте BOT_TOKEN от @BotFather

python -m mediagrab --check   # проверка окружения
python -m mediagrab
```

При первом запуске можно использовать `.\run.ps1`. После настройки
**Start-MediaGrab.cmd** запускает бота в фоне, **Stop-MediaGrab.cmd** его
останавливает. Для входа в Windows можно поместить ярлык запуска в
`shell:startup` и убрать его оттуда, когда автозапуск больше не нужен.
Состояние связи видно по строке `Telegram polling OK` в `data/bot.log`.
Два конфликта опроса подряд останавливают новую копию. Проверьте другие
программы, использующие того же бота, и историю Actions перед перезапуском.

### Если этот же бот уже подключён к Hermes

Одновременно получать обновления через `getUpdates` может только один процесс.
Если токен используется действующим локальным шлюзом Hermes, проверка
`--check` предупреждает об этом до обращения к Telegram.

Можно выделить боту отдельный токен или подключить дополнительный модуль
из `integrations/hermes/mediagrab_links`. Во втором случае Telegram опрашивает
только Hermes. Модуль подключается через `post_gateway_admission` после
проверки доступа и принимает только отдельную ссылку в личном чате без тем.
Обычный текст и сообщения групп остаются в Hermes. Для настройки поместите
каталог `mediagrab_links` в папку пользовательских плагинов Hermes.
Рядом с `plugin.yaml` создайте локальный файл `project.txt` с абсолютным путём
к корню MediaGrab. В нём должны находиться настроенные `.venv` и `.env`.
Включите модуль в Hermes, когда шлюз можно будет перезапустить.
Для отключения выключите модуль и перезапустите шлюз. Отдельно запускать
`python -m mediagrab` в этом режиме нельзя.

| Личное сообщение для Hermes | Результат |
|---|---|
| `https://example.org/video.mp4` | Автоматический подбор |
| `максимум https://example.org/video.mp4` | Только максимальное качество |
| `mp3 https://example.org/video.mp4` | Аудио |

В этом режиме кнопки и команды MediaGrab не используются. Модуль запускает
отдельный процесс из окружения проекта по первому запросу и передаёт ему
только ссылку, режим и идентификаторы маршрутизации. Возврат файла выполняет
MediaGrab через того же бота. Не подключайте модуль к чужому токену.

### Linux / macOS

```bash
cd mediagrab
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
nano .env             # BOT_TOKEN

python -m mediagrab --check
python -m mediagrab
```

Либо: `bash run.sh`.

### Что должно быть установлено

1. **Python 3.10+**.
2. **ffmpeg** — для MP3, склейки видео и превью.
   - Windows: `winget install Gyan.FFmpeg` (перезапустите терминал).
   - Debian/Ubuntu: `sudo apt install ffmpeg`.
   - macOS: `brew install ffmpeg`.
3. **Node.js 20+** или **Deno** — yt-dlp использует JS-рантайм для YouTube.
   - Windows: `winget install OpenJS.NodeJS.LTS`.
   - Проверка: `node --version`. Если рантайма нет, видео скачивается,
     но YouTube может отдавать не все форматы.

Проверить всё сразу:

```bash
python -m mediagrab --check
```

---

## Токен бота

1. Откройте [@BotFather](https://t.me/BotFather) → `/newbot`.
2. Придумайте имя и username.
3. Скопируйте токен вида `123456789:AAH...` в `.env`:

```dotenv
BOT_TOKEN=123456789:AAH...
```

4. (Необязательно) `/setcommands` в BotFather:

```
start - Начать
settings - Качество по умолчанию
cancel - Отменить загрузку
help - Помощь
```

---

## Настройки `.env`

| Переменная | По умолчанию | Что делает |
|---|---|---|
| `BOT_TOKEN` | — | токен бота, обязателен |
| `MAX_UPLOAD_MB` | `50` | лимит отправки; с локальным API можно `2000` |
| `MAX_CONCURRENT_DOWNLOADS` | `2` | одновременных загрузок |
| `RATE_LIMIT_SECONDS` | `0` | минимальный интервал между заявками в секундах |
| `DEFAULT_VIDEO_HEIGHT` | `0` | 0 для автоматического подбора или верхняя граница 2160/1440/1080/720/480/360 |
| `REQUEST_TIMEOUT` | `15` | тайм-аут одного сетевого запроса загрузчика в секундах |
| `ALLOW_FAKE_IP_DNS` | `false` | только при использовании доверенного VPN с DNS Fake-IP из 198.18.0.0/15 |
| `DEFAULT_AUDIO_KBPS` | `192` | битрейт MP3 по умолчанию |
| `PROXY_URL` | — | прокси для yt-dlp: `http://user:pass@host:port` |
| `TELEGRAM_LOCAL_API_URL` | — | локальный Bot API, поднимает лимит до 2 ГБ |
| `ALLOWED_USER_IDS` | — | белый список Telegram ID через запятую |
| `ADMIN_IDS` | — | кому доступна `/stats` |
| `COOKIES_DIR` | `cookies` | папка с cookie-файлами |
| `YTDLP_JS_RUNTIME` | `auto` | `node`, `deno`, `bun` или `none` |
| `FFMPEG_PATH` | — | путь к `ffmpeg.exe` или его папке |
| `LOG_LEVEL` | `INFO` | `DEBUG` для диагностики |
| `KEEP_FILES` | `false` | не удалять скачанное (отладка) |
| `DROP_PENDING_UPDATES` | `false` | при включении сбрасывает ожидающие сообщения при старте |

Свой Telegram ID можно узнать командой `/id` в боте. Для персонального запуска
укажите свой ID в `ALLOWED_USER_IDS`, особенно если используются cookies.
При пустом списке принимать ссылки можно от всех пользователей.

---

## Cookies: когда и зачем

Площадки всё чаще требуют авторизацию. Бот ищет файлы в папке `cookies/`:

```
cookies/
├── youtube.txt
├── instagram.txt
├── tiktok.txt
├── x.txt
├── threads.txt
├── rutube.txt
└── vk.txt
```

Формат — **Netscape**, как у расширения
«Get cookies.txt LOCALLY» (Chrome/Firefox). Порядок:

1. Войдите в аккаунт в браузере.
2. Экспортируйте cookies для домена (например, `youtube.com`).
3. Сохраните файл как `cookies/youtube.txt`.
4. При следующей загрузке бот прочитает файл заново.

Важно:

- Используйте отдельный аккаунт: массовые загрузки могут привести к блокировке.
- Cookies — это пароли от аккаунта. Не коммитьте папку `cookies/` (она в `.gitignore`).
- Если файла нет, бот работает анонимно и сообщает, что нужен вход.
- Для прочих сайтов бот не подставляет сохранённые cookies и прокси известных площадок.
  Обращения к локальным адресам блокируются и после переходов по ссылкам.

### YouTube: «Sign in to confirm you're not a bot»

1. Экспортируйте cookies с `youtube.com` → `cookies/youtube.txt`.
2. Убедитесь, что установлен Node.js 20+ (или Deno).
3. Перезапустите бота.

Для «возрастных» видео нужны cookies аккаунта 18+.

---

## Файлы больше 50 МБ

Обычный Telegram Bot API разрешает ботам отправлять файлы до **50 МБ**.
Если нужен именно оригинал больше 50 МБ, потребуется локальный сервер
[Telegram Bot API](https://core.telegram.org/bots/api#using-a-local-bot-api-server).
Изменение одной переменной размера не увеличивает лимит облачного сервера.

1. Получите `api_id` и `api_hash` на [my.telegram.org](https://my.telegram.org).
2. Соберите и запустите [telegram-bot-api](https://github.com/tdlib/telegram-bot-api):

```bash
telegram-bot-api --api-id=12345 --api-hash=abcdef... --local
```

3. Пропишите в `.env`:

```dotenv
TELEGRAM_LOCAL_API_URL=http://127.0.0.1:8081
MAX_UPLOAD_MB=2000
```

Локальный сервер должен работать на той же машине, что и бот
(или быть доступен по сети), и с тем же токеном.

### Готовый Docker-запуск до 2 ГБ

1. Остановите прежний экземпляр бота. Если он работает в Actions, отключите
   workflow `MediaGrab bot` и отмените текущий запуск.
2. В `.env` задайте `BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`
   (два последних получите на [my.telegram.org/apps](https://my.telegram.org/apps))
   и `MAX_UPLOAD_MB=2000`.
3. При первом переходе с облачного API вызовите его метод `logOut`.
   Следующий Python-код запускается из каталога проекта с установленными зависимостями:

   ```python
   import asyncio
   from pathlib import Path
   from aiogram import Bot
   from mediagrab.config import Settings, load_dotenv

   async def logout():
       load_dotenv(Path(".env"))
       async with Bot(Settings.from_env().bot_token) as bot:
           await bot.log_out()

   asyncio.run(logout())
   ```

4. Запустите:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.large.yml up -d --build
   docker compose -f docker-compose.yml -f docker-compose.large.yml logs -f bot
   ```

Файл `docker-compose.large.yml` поднимает локальный Bot API и подключает к нему
бота внутри Docker-сети. Порт API не публикуется наружу, данные API сохраняются
в Docker volume. Используется образ проекта `aiogram/telegram-bot-api`.
Нужны свободное место для исходных файлов и результатов обработки и достаточная
скорость сети. Запуск на 2 ГБ требует именно локального Bot API; одна переменная
`MAX_UPLOAD_MB` не повышает лимит облачного Telegram.

При переходе обратно на облачный API учитывайте ограничение Telegram: после
успешного `logOut` вход в облако недоступен 10 минут.

---

## Docker

```bash
cp .env.example .env
# впишите BOT_TOKEN

docker compose up -d --build
docker compose logs -f
```

`docker-compose.yml` монтирует `data/` (настройки и логи), `cookies/` и `downloads/`.
В образ уже включены ffmpeg и Node.js.

---

## GitHub Actions

Запуск ограничен 5 часами 45 минутами. Даже при включённом расписании
между запусками возможны длительные перерывы. Храните токен в Secrets.
Для постоянной работы используйте компьютер или сервер, доступный круглосуточно.

### 1. Создайте репозиторий

На github.com → **New repository** → имя `mediagrab` → **Public** (для бесплатных
минут Actions) → **без** README и .gitignore → **Create repository**.

### 2. Загрузите код

Из папки проекта:

```bash
git init
git add .
git commit -m "MediaGrab bot"
git branch -M main
git remote add origin https://github.com/ВАШ_ЛОГИН/mediagrab.git
git push -u origin main
```

`.env`, cookies и скачанные файлы в репозиторий не попадают — они в `.gitignore`.

### 3. Добавьте токен

В репозитории: **Settings → Secrets and variables → Actions → New repository secret**:

- **Name:** `BOT_TOKEN`
- **Secret:** токен от [@BotFather](https://t.me/BotFather)

### 4. Запустите

Перед запуском остановите локального бота. Для одного запуска выберите
**Actions → MediaGrab bot → Run workflow**. Для запуска по расписанию
нужно явно задать переменную репозитория `ENABLE_SCHEDULED_POLLING=true`.
При переходе на ПК отключите эту переменную и дождитесь окончания текущего запуска.

Проверка: в Telegram отправьте боту `/start`.

### Cookies в GitHub Actions

Cookies не коммитятся. Их можно положить в Secrets в base64:

```bash
# Linux / macOS
base64 -w0 cookies/youtube.txt
```

```powershell
# Windows PowerShell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("cookies\youtube.txt"))
```

Создайте секреты `YOUTUBE_COOKIES_B64`, `INSTAGRAM_COOKIES_B64`,
`TIKTOK_COOKIES_B64`, `RUTUBE_COOKIES_B64` — workflow сам разложит их в `cookies/`.

### Ошибки Rutube, TikTok и YouTube

- **Rutube:** для видео с доступом по ссылке сохраняйте `?p=...`.
  Бот сохраняет этот параметр при очистке ссылок и распознаёт мобильные ссылки
  и `/shorts/`. Cookies при необходимости передаются через `RUTUBE_COOKIES_B64`.
- **TikTok:** бот сохраняет обязательный домен `www.tiktok.com` для полных ссылок.
  Используются проверяемые HTTP-клиенты Python. Если площадка требует
  специальный браузерный сеанс, загрузка может быть недоступна.
- **YouTube:** зависимости включают `yt-dlp-ejs`, а Actions и Docker — Node.js 22.
  Эти компоненты решают JS-челленджи, но не устраняют блокировку IP или требование
  входа. Экспортируйте свежие cookies в Netscape-формате по
  [инструкции yt-dlp](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies)
  и обновите секрет `YOUTUBE_COOKIES_B64`. Не публикуйте cookies в репозитории.

Если YouTube возвращает `429` / `Sign in to confirm you're not a bot`,
TikTok — блокировку IP, а Rutube недоступен из региона сервера,
задайте секрет **`PROXY_URL`** для Actions (или переменную в `.env`),
либо перенесите бота на компьютер/сервер, откуда видео доступны.
Прокси применяется к скачиванию медиа. Результат зависит от площадки и адреса сервера.
Для диагностики окружения: `python -m mediagrab --check`.

### Большие файлы в Actions

Для подключения **уже работающего** локального Bot API задайте секрет
`TELEGRAM_LOCAL_API_URL` и переменную Actions `MAX_UPLOAD_MB` (например `500`
или `2000`). API должен быть доступен runner по защищённой сети; внутренний
Docker-адрес `http://telegram-api:8081` для GitHub runner не подойдёт.
Без отдельного API остаётся лимит 50 МБ. На своём сервере проще использовать
Docker-запуск до 2 ГБ из раздела выше.

### Ограничения GitHub Actions

- **6 часов** на job: окна по 5 ч 45 мин и паузы между ними.
- **Публичный репозиторий** — минуты бесплатны. Приватный — 2000 мин/месяц
  (~33 часа), для 24/7 не хватит.
- Настройки пользователей (`data/users.json`) не сохраняются между запусками;
  cookies передаются только через Secrets.
- GitHub отключает scheduled workflows после 60 дней без активности в публичном
  репозитории — включите вручную или сделайте коммит.
- Использование Actions как хостинга бота может нарушать ToS GitHub.
- IP-адреса GitHub (дата-центры) чаще блокируются YouTube/Instagram — cookies
  могут понадобиться сильнее, чем дома.

Если нужен настоящий 24/7 — разверните этот же репозиторий на VPS
(systemd ниже) или Railway/Fly.io; GitHub останется хранилищем кода.

---

## systemd (Linux)

`/etc/systemd/system/mediagrab.service`:

```ini
[Unit]
Description=MediaGrab Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=mediagrab
WorkingDirectory=/opt/mediagrab
ExecStart=/opt/mediagrab/.venv/bin/python -m mediagrab
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now mediagrab
journalctl -u mediagrab -f
```

---

## Как пользоваться

1. В личном чате отправьте одну ссылку в тексте или подписи. Скрытые ссылки
   тоже распознаются. Если ссылок несколько, будет обработана первая.
2. Бот сразу отвечает статусом. При свободном месте загрузка стартует
   автоматически. В группе сначала появляется меню.
3. Готовое видео приходит одним файлом. В подписи есть разрешение, размер
   и длительность, если удалось определить их. Временные файлы удаляются
   после отправки, если выключен режим отладки.

| Что отправить | Результат |
|---|---|
| Ссылка | Лучший вариант, помещающийся в лимит, либо качество из настроек |
| `/best ссылка` | Максимум без снижения разрешения, даже если по размеру придётся отказать |
| `/choose ссылка` | Меню разрешений и битрейтов MP3 |
| `/audio ссылка` | MP3 с заданным битрейтом |
| `/settings` | Разрешение по умолчанию, битрейт и отправка документом |
| `/cancel` | Отмена своих загрузок, которые ещё не передаются в Telegram |
| `/start`, `/help`, `/id`, `/stats` | Начало работы, справка, ваш ID и статистика для администраторов |

В автоматическом режиме бот учитывает совокупный размер дорожек. Если сайт
публикует только битрейт, размер может быть приблизительным. При превышении
лимита во время загрузки видео выше 720p возможна одна повторная попытка
до 720p. При явном выборе разрешения бот не повторяет загрузку на более
низкой ступени. Кнопки выбора доступны прямо под сообщением о превышении лимита.

Разрешение в меню задаёт верхнюю границу. Для максимума ограничений по
высоте нет. Раздельные дорожки объединяются через FFmpeg без перекодирования
видеопотока. Максимальное качество, 1440p и выше отправляются как документ.
Поддержка зависит от доступных кодеков на устройстве.

На пользователя приходится до четырёх активных заявок. Повтор одной и той же
загрузки в том же чате может использовать уже отправленный файл Telegram
в течение десяти минут. Идентификаторы хранятся только в памяти процесса.
Простой загрузчика ограничен 45 секундами при стандартной настройке сети,
для обработки файла предусмотрено больше времени. Плейлисты целиком,
прямые трансляции, DRM и закрытые страницы без доступа не поддерживаются.

---

## Структура проекта

```
mediagrab/
├── mediagrab/
│   ├── __main__.py      # запуск, логирование, --check
│   ├── config.py        # .env и настройки
│   ├── links.py         # нормализация ссылок, определение площадки
│   ├── downloader.py    # yt-dlp: форматы, прогресс, лимиты, отмена
│   ├── quality.py       # подбор варианта по размеру видео и звука
│   ├── worker.py        # отдельный процесс с контролем простоя
│   ├── network.py       # проверка сетевых адресов
│   ├── runtime.py       # защита от повторного запуска
│   ├── threads.py       # парсер Threads (video_versions / og:video)
│   ├── runner.py        # очередь, прогресс, отправка в Telegram
│   ├── handlers.py      # команды, кнопки, настройки
│   ├── keyboards.py     # inline-клавиатуры
│   ├── storage.py       # настройки пользователей (JSON)
│   ├── middleware.py    # белый список пользователей
│   ├── texts.py         # тексты и подписи
│   ├── formatting.py    # прогресс-бар
│   ├── errors.py        # пользовательские ошибки
│   └── utils.py         # размеры, длительности, имена файлов
├── .github/workflows/   # bot.yml (GitHub Actions) и tests.yml (CI)
├── tests/               # юнит- и интеграционные тесты
├── requirements.txt
├── .env.example
├── Dockerfile
└── docker-compose.yml
```

---

## Тесты

```bash
pip install -r requirements-dev.txt
pytest
```

Покрыты: нормализация ссылок и определение площадок, парсер Threads,
лестница качеств, выбор формата yt-dlp, лимиты размера, настройки пользователей,
callback-данные и форматирование прогресса. Интеграционный тест поднимает
локальный HTTP-сервер, генерирует видео через ffmpeg и проходит полный путь
скачивания и извлечения MP3.

Если интеграционный тест нужно пропустить (нет ffmpeg):

```bash
pytest -m "not integration"
```

---

## Частые ошибки

| Сообщение | Причина | Решение |
|---|---|---|
| «YouTube просит подтвердить, что вы не робот» | IP/анонимный доступ | cookies `youtube.txt`, Node.js 20+ |
| «Instagram требует вход» | закрытый/ограниченный контент | cookies `instagram.txt` |
| «Не удалось подобрать формат» | в посте только фото или площадка изменилась | обновить `pip install -U yt-dlp` |
| «Файл весит … а лимит …» | > 50 МБ | качество ниже или локальный Bot API |
| `ffmpeg не найден` | нет в PATH | установить ffmpeg / `FFMPEG_PATH` |
| `409 Conflict` при старте | запущено два экземпляра | остановить лишний |
| `Unauthorized` | неверный `BOT_TOKEN` | проверить токен |

Обновление после изменений площадок:

```bash
pip install -U yt-dlp
```

---

## Правовая оговорка

Бот — инструмент для личного использования. Скачивайте только тот контент,
на который у вас есть права, и соблюдайте правила площадок и законодательство
вашей страны. Автор не несёт ответственности за использование бота третьими лицами.
