# Travel Guides — автономный сайт для GitHub Pages

Статический англоязычный (US) справочник маршрутов. GitHub Actions раз в сутки берёт до трёх тем из очереди, генерирует мини-гайды, вертикальные пины 1000×1500 и RSS 2.0 фиды для Pinterest, коммитит результат в `main` и деплоит `site/` на GitHub Pages.

```
config.json                  настройки сайта
data/topics.csv              очередь статей (queued / published)
data/published.json          даты публикации и описания (создаётся автоматически)
scripts/build_content.py     гайды, пины, главная страница
scripts/build_rss.py         RSS для каждого board_slug + all.xml
site/                        готовый сайт для GitHub Pages
.github/workflows/daily_publish.yml
```

## Первый запуск

1. Создайте репозиторий и включите Pages: **Settings → Pages → Build and deployment → Source: GitHub Actions**.
2. Разрешите Actions писать в репозиторий: **Settings → Actions → General → Workflow permissions → Read and write permissions**.
3. Проверьте `base_url` в `config.json`:
   - project page: `https://<user>.github.io/<repo>` (значение по умолчанию в этом репозитории);
   - user page (репозиторий `<user>.github.io`): `https://<user>.github.io`.
4. Запустите workflow вручную: **Actions → Daily publish → Run workflow**. Дальше он идёт по расписанию `06:17 UTC` каждый день.

Первый запуск опубликует 3 темы, следующие — ещё по 3, пока очередь не закончится.

## Секреты (все необязательные)

**Settings → Secrets and variables → Actions → New repository secret**

| Секрет | Назначение |
| --- | --- |
| `PEXELS_API_KEY` | Фото для пинов по `destination` (первый приоритет). |
| `UNSPLASH_ACCESS_KEY` | Запасной источник фото через Unsplash Search API. |
| `PIXABAY_API_KEY` | Второй запасной источник через Pixabay API. |
| `LLM_API_KEY` | Ключ OpenAI-совместимого API для текстов. Без него работает встроенный шаблон. |
| `LLM_BASE_URL` | Например `https://api.openai.com/v1`. |
| `LLM_MODEL` | Например `gpt-4o-mini`. |

LLM используется, только если заданы все три переменные `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`. При ошибке API сборка не падает: статья генерируется шаблоном.

Фото выбираются по цепочке **Pexels → Unsplash → Pixabay**. Достаточно любого одного ключа; если ключей нет или все запросы не удались, рисуется градиентный фон. В подписи пина и на странице указывается автор и источник фото.

## Очередь статей

`data/topics.csv`:

```
id,board_slug,destination,title,keywords,affiliate_url,cta_text,status
```

- `status` — `queued` или `published`. Скрипт сам меняет статус после публикации.
- `board_slug` — имя RSS-фида и Pinterest-доски: `italy`, `japan`, `europe`, `city-tours`, `travel-tips`.
- `affiliate_url` — замените заглушки `https://example.com/go/...` на реальные партнёрские ссылки. Кнопка получает `rel="sponsored nofollow noopener"`, рядом выводится disclosure.
- `daily_publish_limit` в `config.json` — сколько статей публиковать за запуск (по умолчанию 3).

Новый `board_slug` работает автоматически (название составляется из slug). Красивое имя и палитру пина можно добавить в `BOARD_NAMES` / `BOARD_PALETTES` в `scripts/build_content.py`.

## Pinterest: подтверждение домена

1. В Pinterest Business получите HTML-тег подтверждения.
2. Вставьте токен из `content="..."` в `config.json`:

```json
"pinterest_verify_meta": "0123456789abcdef"
```

Можно вставить и весь тег целиком — скрипт распознает оба варианта. После пересборки `<meta name="p:domain_verify" content="..."/>` появится в `<head>` главной и всех гайдов. Пустая строка отключает тег.

## Pinterest: RSS Auto-Publish

Фиды лежат по адресам (для project page добавьте `/<repo>` после домена, как в `base_url`):

- `https://<user>.github.io/rss/all.xml` — все статьи;
- `https://<user>.github.io/rss/italy.xml`, `.../japan.xml`, `.../europe.xml`, `.../city-tours.xml`, `.../travel-tips.xml` — по доскам.

В Pinterest Business: **Create → Publish → RSS Auto-Publish**, добавьте нужный URL фида и выберите доску. Один фид = одна доска, поэтому удобнее подключать `rss/{board_slug}.xml` по отдельности.

Фиды строго RSS 2.0 (не Atom). В каждом `<item>` есть `<title>`, `<description>` до 450 символов, `<link>`, `<guid>`, `<pubDate>`, `<enclosure type="image/jpeg">` и `<media:content medium="image">`. Картинки — JPEG 1000×1500 (2:3) без EXIF. Перед подключением убедитесь, что `base_url` верный, а в фиде есть хотя бы один `<item>`: пустые доски заполнятся после следующих запусков.

## Локальная проверка (по желанию)

```bash
python -m pip install -r requirements.txt
python scripts/build_content.py
python scripts/build_rss.py
python -m http.server 8000 --directory site
```

Откройте `http://localhost:8000`. Секреты можно не задавать — сборка полностью работает на шаблонах и градиентах.
