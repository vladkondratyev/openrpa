<div align="center">

<img src="docs/img/logo.svg" width="112" alt="Гэби — маскот GebRPA">

# GebRPA

**Открытая RPA-платформа с ИИ: роботы для банков и бэк-офиса — от описания задачи до работающего процесса.**

Визуальный дизайнер · 122 готовых блока · 17 шаблонов для банка · свой OCR с шаблонами документов ·
YandexGPT, GigaChat, Claude и локальные модели · Citrix и десктоп · очереди · аналитика ROI · бесплатно, MIT

[Сайт](https://rpa.qso-log.ru) · [Скачать 0.2.0](https://github.com/vladkondratyev/gebrpa/releases/latest) · [Установка](#-установка) · [Шаблоны для банка](#-шаблоны-для-банка) · [Возможности](#-возможности)

![Python](https://img.shields.io/badge/Python-3.9+-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-2EAD33?logo=playwright&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

![Аналитика: сэкономленные часы и ROI](docs/img/analytics.webp)

</div>

## Зачем

Операционисты, бухгалтеры и комплаенс-офицеры тратят часы на одно и то же: выгрузить выписку, сверить реестр,
перепечатать платёжку в АБС, проверить контрагента в ЕГРЮЛ, распознать паспорт, разобрать письма ФНС. Если работу
можно описать инструкцией, её может делать робот — через те же интерфейсы, что и человек, без доработки ваших систем.

**GebRPA** — это коммерческий уровень RPA без коммерческих лицензий:

- ✨ **Автоматизация по описанию.** Опишите задачу словами — модель ИИ соберёт процесс из блоков, вы проверите и запустите.
- 🏦 **Банк из коробки.** 15 готовых банковских роботов: ЦБ РФ, 1С ↔ Клиент-банк, ЕГРЮЛ, 115-ФЗ, ФНС, Citrix-АБС, OCR паспортов.
- 🔎 **Свой OCR.** Шаблоны документов — паспорт РФ (с проверкой MRZ), СНИЛС, ВУ, платёжка, счёт, выписка ЕГРЮЛ — и свои, с зонами, нарисованными мышью.
- 🇷🇺 **Яндекс и российские модели.** YandexGPT, Yandex Vision, SpeechKit, Object Storage, Диск, Трекер, Мессенджер; GigaChat; локальные Qwen/Llama через Ollama и vLLM.
- 🖥 **Любой интерфейс.** Web (Playwright), окна Windows (UI Automation) и macOS (Accessibility) по селекторам, Citrix/RDP — по картинкам и тексту на экране.
- 🔐 **Готово к промышленной эксплуатации.** Роли, LDAP/AD, зашифрованное хранилище секретов, аудит, очереди с SLA, аналитика, Docker.
- 🏠 **Всё в вашем контуре.** Без облака посередине, без лицензий на робота: ставьте сколько угодно.

## ✨ Возможности

| | |
|---|---|
| 🧩 **Дизайнер** | Drag-and-drop граф: условия, циклы, ветки ошибок, переменные, выражения `{{ row['Сумма'] * 1.2 }}`, проверка до запуска, **история версий с откатом**, экспорт/импорт JSON, выгрузка в Git |
| ✨ **Процесс по описанию** | «Каждое утро загружай курсы ЦБ и отправляй в Telegram» → готовая схема в дизайнере. Модель знает весь каталог блоков, ответ проходит валидацию и автоисправление |
| 🎥 **Рекордер** | `python -m rpa_robot record https://portal` — пройдите сценарий в браузере, клики и ввод станут блоками; пароли автоматически заменяются ссылками на секреты |
| 🏦 **Банк** | Курсы и ключевая ставка ЦБ РФ, формат 1CClientBankExchange (чтение выписок и формирование платёжек), контрольные суммы ИНН/СНИЛС/ОГРН и ключ счёта по БИК, сумма прописью, ЕГРЮЛ/ЕГРИП, скрининг по перечням 115-ФЗ |
| 🔎 **OCR и документы** | Tesseract локально, Yandex Vision OCR или мультимодальная модель; классификация типа документа; извлечение полей по шаблону; ветка «нужна проверка» → очередь ручной верификации; PDF, Word-шаблоны |
| 🧠 **ИИ** | Спросить модель, извлечь поля, классифицировать обращение, пересказать — на Claude, YandexGPT, GigaChat или локальной модели. Подключения и ключи — в интерфейсе |
| 🇷🇺 **Экосистема Яндекса** | Object Storage (S3, своя реализация SigV4), Яндекс Диск, Vision OCR (включая модели паспорта и ВУ), YandexGPT, SpeechKit, Переводчик, Трекер, Мессенджер |
| 🖥 **Desktop** | Селекторы окон `app=Калькулятор; role=button; name=Равно` для Windows UIA и macOS Accessibility, инспектор элементов, горячие клавиши |
| 🛰 **Citrix / RDP / VDI** | Поиск образца на экране (OpenCV), клик по тексту через OCR со смещением «в поле справа от подписи», ожидание появления/исчезновения, ввод кириллицы через буфер |
| 🔌 **Интеграции** | REST, SOAP, 1С через OData (чтение, создание, проведение), SQL (PostgreSQL, MS SQL, Oracle, MySQL), почта IMAP/SMTP с вложениями, Telegram, вебхуки, XML/JSON, сверка таблиц |
| 📥 **Очереди** | Транзакционная обработка: приоритеты, защита от дублей, повторы при сбое, бизнес-исключения, SLA и просрочки, триггер «запустить N роботов, когда есть работа», правка данных и повтор вручную |
| 📈 **Аналитика** | Сэкономленные часы, FTE и рубли, успешность, запуски по дням, загрузка роботов, очереди |
| 🔐 **Безопасность** | Роли (наблюдатель, оператор, разработчик, администратор, робот), вход через LDAP / Active Directory с ролями по группам, персональные API-токены, секреты в шифрованном виде с маскировкой в журналах, полный аудит |
| 🤖 **Оркестратор** | Роботы на Windows, Linux и macOS по pull-модели, метки, расписания cron, остановка, обнаружение пропавших роботов, уведомления о сбоях в Telegram и вебхук |

<table>
<tr>
<td width="50%"><img src="docs/img/templates.webp" alt="Шаблоны"><br><sub>Галерея шаблонов: создать робота — один клик</sub></td>
<td width="50%"><img src="docs/img/ocr.webp" alt="OCR"><br><sub>OCR-шаблон: поля, зоны и проверка на образце</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/img/queues.webp" alt="Очереди"><br><sub>Очереди с SLA, повторами и триггерами</sub></td>
<td width="50%"><img src="docs/img/models.webp" alt="Модели ИИ"><br><sub>YandexGPT, GigaChat, Claude и локальные модели</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/img/designer.webp" alt="Дизайнер"><br><sub>Дизайнер процессов</sub></td>
<td width="50%"><img src="docs/img/job-failed.webp" alt="Разбор ошибки"><br><sub>Сбой — с ошибкой, блоком и скриншотом</sub></td>
</tr>
</table>

## 🏦 Шаблоны для банка

Готовые процессы в `templates/` и в разделе «Шаблоны» интерфейса. Создайте процесс из шаблона и подставьте свои адреса, пути и имена секретов.

| Шаблон | Что делает | Экономия |
|---|---|---|
| Курсы валют ЦБ РФ в Excel и Telegram | Официальные курсы → журнал Excel → сводка казначейству | 10 мин/день |
| Мониторинг ключевой ставки | Изменение ставки → Мессенджер + задача в Трекере на пересмотр ставок | 15 мин |
| Выписка 1С → реестр операций | kl_to_1c.txt → операции и обороты по контрагентам в Excel | 30 мин |
| Сверка платежей банк ↔ 1С | Выписка против реестра оплат 1С (OData), расхождения — в Excel и почту | 90 мин |
| Проверка контрагентов по ЕГРЮЛ (KYC) | Контрольные суммы ИНН, сведения ФНС, ликвидированные компании | 120 мин |
| Скрининг по перечням (115-ФЗ) | Клиенты АБС против перечня Росфинмониторинга: ИНН и нечёткое ФИО → очередь комплаенса | 180 мин |
| Открытие счёта: паспорт | Сканы из почты → OCR паспорта с MRZ → анкета в CRM или ручная проверка | 12 мин/клиент |
| Решения ФНС о приостановлении | XML из почты → реквизиты решения → приоритетная очередь с SLA | 25 мин |
| Ввод платёжек в АБС через Citrix | Исполнитель очереди: поля по тексту на экране, ввод, скриншот, повтор при сбое | 6 мин/платёж |
| Кредитные заявки: ИИ | PDF-анкеты → поля через ИИ → проверка ИНН → база скоринга | 20 мин/заявка |
| Обращения клиентов | Письма → классификация ИИ → задача в Трекере → ответ клиенту | 8 мин/письмо |
| Просроченная задолженность | SQL → персональные письма с суммой прописью → журнал | 60 мин |
| Реестр выплат → платёжки 1С | Проверка счетов по БИК → 1CClientBankExchange → Яндекс Диск | 45 мин |
| Отчётность в Object Storage | SQL → Excel → Yandex Object Storage → временная ссылка в Telegram | 40 мин |
| Счета поставщиков: OCR → 1С | Распознавание счетов, проверка ИНН/БИК, документ в 1С | 10 мин/счёт |

## 🚀 Установка

### Docker (оркестратор + PostgreSQL + робот)

```bash
git clone https://github.com/vladkondratyev/gebrpa && cd gebrpa
export RPA_TOKEN=$(openssl rand -hex 24); echo $RPA_TOKEN
docker compose up -d
```

Откройте `http://localhost:8000`, войдите по токену и создайте пользователей в разделе «Пользователи».

### Из архива (Python 3.9+)

Архив с собранным интерфейсом — в [Releases](https://github.com/vladkondratyev/gebrpa/releases/latest), Node.js не нужен.

```bash
unzip gebrpa-0.2.0.zip && cd gebrpa-0.2.0
python3 -m venv .venv && source .venv/bin/activate        # Windows: py -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -r requirements-extra.txt                      # OCR, Citrix, PDF/Word, Claude, LDAP — по желанию
export RPA_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
python -m orchestrator create-user admin --role admin     # вход по логину и паролю
uvicorn orchestrator.main:app --host 0.0.0.0 --port 8000
```

### Робот — на каждой рабочей машине

```bash
pip install -r requirements.txt && python -m playwright install chromium
python -m rpa_robot agent --server http://<оркестратор>:8000 --name robot-01 --tags web,excel,citrix --token <токен>
```

Токен робота — RPA_TOKEN или персональный токен пользователя с ролью «Робот». Для OCR установите Tesseract с русским
языком (`apt install tesseract-ocr-rus`, `brew install tesseract-lang`, установщик UB-Mannheim для Windows).

### Настройки

| Переменная | Назначение |
|---|---|
| `RPA_TOKEN` | Главный ключ (права администратора и робота) |
| `RPA_DATABASE_URL` | `postgresql+psycopg://user:pass@host/rpa` для промышленной эксплуатации; по умолчанию SQLite |
| `RPA_SECRET_KEY` | Ключ шифрования хранилища секретов (иначе создаётся файл `rpa_secret.key` — сохраните его копию) |
| `RPA_LDAP_URL`, `RPA_LDAP_USER`, `RPA_LDAP_BASE`, `RPA_LDAP_ROLES` | Вход через Active Directory: `ldaps://dc.corp.local`, `{username}@corp.local`, `dc=corp,dc=local`, `CN=RPA-Admins,…=admin;CN=RPA-Dev,…=developer` |
| `RPA_NOTIFY_TELEGRAM_TOKEN`, `RPA_NOTIFY_TELEGRAM_CHAT`, `RPA_NOTIFY_WEBHOOK` | Уведомления о сбоях процессов |
| `RPA_PUBLIC_URL` | Адрес интерфейса для ссылок в уведомлениях |
| `RPA_HOUR_COST` | Стоимость часа сотрудника для расчёта экономии в рублях |

## 🛠 Инструменты робота

```bash
python -m rpa_robot run process.json --var файл=/tmp/in.xlsx       # отладка процесса локально
python -m rpa_robot record https://portal.example.com --out p.json  # рекордер действий в браузере
python -m rpa_robot inspect --app Calculator                        # элементы окна и готовые селекторы
python -m orchestrator export ./processes --git                     # процессы в Git
```

## 🏗 Архитектура и стек

```
 Браузер ─┐                      ┌─ Робот Windows (Web, Excel, UIA, Citrix)
 1С / BPM ┼─ REST ─ Оркестратор ─┼─ Робот Linux / Docker (Web, OCR, SQL, ИИ)
 Скрипты ─┘     FastAPI + БД     └─ Робот macOS (Web, Accessibility)
                 │  очереди, расписания, секреты, роли, аудит, аналитика
                 └─ ИИ: YandexGPT · GigaChat · Claude · Ollama/vLLM
```

Роботы сами забирают задачи (pull): входящие порты на рабочих машинах открывать не нужно.

| Слой | Технологии (open source) | Лицензия |
|---|---|---|
| Интерфейс | React 18, React Flow (@xyflow/react), Vite, TypeScript | MIT |
| API и оркестратор | FastAPI, Uvicorn, Pydantic, SQLAlchemy 2, croniter | MIT / BSD |
| База данных | PostgreSQL или SQLite | PostgreSQL / Public Domain |
| Web-автоматизация | Playwright (Chromium, Firefox, WebKit) | Apache 2.0 |
| Excel и документы | openpyxl, pypdf, pypdfium2, python-docx | MIT / BSD / Apache 2.0 |
| OCR и зрение | Tesseract, OpenCV, Pillow, PyAutoGUI | Apache 2.0 / Apache 2.0 / MIT-CMU / BSD |
| Desktop | pywinauto (Windows UIA), JXA / Accessibility (macOS) | BSD |
| Безопасность | cryptography (Fernet), ldap3 | Apache 2.0 / LGPL |
| ИИ | anthropic SDK; YandexGPT, GigaChat, OpenAI-совместимые API через httpx | MIT / BSD |

## 🔭 Дальше

Рекордер для окон Windows · SSO через OIDC/SAML · Helm-чарт для Kubernetes · двусторонняя синхронизация с Git ·
маркетплейс блоков · AI-агент, который сам чинит упавший селектор · Exchange EWS · обработка длинных аудиозаписей.
Нужно раньше — создайте issue или пришлите pull request.

## Разработка

```bash
pip install -r requirements.txt -r requirements-extra.txt
pytest                                   # 40+ тестов: движок, оркестратор, OCR, банковские утилиты, S3, очереди
cd frontend && npm install && npm run dev
python tools/build_templates.py          # пересобрать галерею шаблонов
```

Новый блок — функция с декоратором `@block(...)` в `rpa_engine/blocks/`: он сразу появится в палитре дизайнера,
в генераторе процессов по описанию и в API.

## Автор

**Влад Кондратьев** — [github.com/vladkondratyev](https://github.com/vladkondratyev) · сайт проекта [rpa.qso-log.ru](https://rpa.qso-log.ru)

Маскот проекта — робот **Гэби**: его глаза — два блока процесса, соединённые ребром, а улыбка — ветка графа.

## Лицензия

[MIT](LICENSE) — используйте, меняйте и встраивайте в коммерческие продукты свободно.
