# Сравнительный бенчмарк производительности PostgreSQL и SQLite (`ParcelTrack`)

## 1. Структура репозитория

sql/schema.sql         # DDL-схема таблиц (warehouses, parcels, tracking_events) с PK/FK/NOT 
sql/queries.sql         # Обязательные аналитические запросы Q1–Q4
sql/indexes.sql         # Вторичные индексы для сценария B


src/generate.py         # Детерминированный генератор синтетических данных (seed=42)
src/load.py          # Загрузка CSV в SQLite и PostgreSQL с проверкой целостности
src/verify.py         # Сверка содержимого и SHA-256 контрольных сумм результатов Q1–Q4
src/plans.py           # Сбор планов выполнения (EXPLAIN ANALYZE / EXPLAIN QUERY PLAN)
src/benchmark.py        # Прогрев, замер времени выполнения SELECT и CREATE INDEX, агрегация
src/plots.py          # Построение итоговых графиков в PNG

plans/                  # Текстовые планы выполнения до (before) и после (after) индексации

results/raw_measurements.csv # Сырые замеры времени всех прогонов (224 строки без прогрева)
results/index_creation.csv  # Замеры времени создания индексов (мс)
results/summary.csv       # Сводная статистика (медиана, min, max, коэффициент ускорения)
report_assets/plots/        # Графики для отчёта (сравнение СУБД, влияние индексов, ускорение)

requirements.txt        # Зависимости Python
README.md               # Инструкция по воспроизведению эксперимента


## 2. Тестовая среда и конфигурация

* ОС: Windows 11 (64-bit)
* Аппаратное обеспечение: AMD Ryzen 7, 32гб ОЗУ, 1тб SSD
* Python: 3.14 (`psycopg[binary]`, matplotlib, `numpy`)
* PostgreSQL: 18, стандартные настройки
* SQLite: встроенный модуль sqlite3 3.45., PRAGMA foreign_keys = ON


## 3. Подготовка окружения

1. Создайте виртуальное окружение и установите зависимости:
     python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   
2. Подготовьте базу данных в PostgreSQL (локальный сервер должен быть запущен на `localhost:5432`):
    $env:PGHOST=«localhost»
   $env:PGPORT=«5432»
   $env:PGUSER=«postgres»
   $env:PGPASSWORD=«postgres»
   $env:PGDATABASE=«parceltrack»

   python -c «import os, psycopg; conn = psycopg.connect(host=os.environ[‘PGHOST’], port=int(os.environ[‘PGPORT’]), dbname=‘postgres’, user=os.environ[‘PGUSER’], password=os.environ[‘PGPASSWORD’], autocommit=True); conn.execute(‘CREATE DATABASE parceltrack’); conn.close()»
      *(Пароль передаётся исключительно через переменную окружения PGPASSWORD и не хранится в коде)*


## 4. Пошаговое воспроизведение эксперимента и смысл каждого шага

### Шаг 1. Генерация синтетических данных (`generate.py`)
Зачем: формирует два детерминированных набора данных (`small` - 10 000 событий и large - 100 000 событий) с фиксированным seed=42, перекосом по статусам (`75–90%` доставленных посылок) и выделенной «тяжёлой» посылкой heavy_parcel_id (сохраняется в `meta.json`).python 
* src/generate.py -scale small -seed 42 -out data
* python src/generate.py -scale large -seed 42 -out data


### Шаг 2. Цикл замеров для малого объёма (`small` - 10 000 событий)
Зачем: загружает данные в SQLite (`db/small.
[26.12.2026 1:33] шах казанцева: sqlite3`) и PostgreSQL (`parceltrack`) без вторичных индексов, проверяет эквивалентность ответов Q1–Q4, замеряет время работы до индексов (сценарий **A**), создаёт индексы с отдельным замером времени CREATE INDEX, обновляет статистику (`ANALYZE`) и повторяет замеры (сценарий **B**).python src/load.py -target both -scale small
* python src/verify.py -scale small
* python src/benchmark.py -scale small
* python src/verify.py -scale small
> *Пс* при запуске benchmark.py сначала для small, а затем для large сохраните промежуточный CSV первого прогона (`raw_small.csv` и `index_small.csv`), чтобы объединить оба масштаба в единую таблицу из 224 замеров


### Шаг 3. Цикл замеров и снятие планов для большого объёма (`large` - 100 000 событий)
Зачем: перезаливает в PostgreSQL большой датасет `large`, снимает планы выполнения до индексации эbefore`, выполняет прогрев (2 прогона) и основные замеры (7 прогонов) для сценариев A и B, после чего сохраняет планы выполнения после индексации `after`

# 3.1. Загрузка большого набора и сверка корректности данных
* python src/load.py -target both -scale large
* python src/verify.py -scale large

# 3.2. Сбор планов выполнения ДО создания индексов (сценарий A)
* python src/plans.py -stage before -scale large

# 3.3. Замеры времени (сценарий A -> CREATE INDEX + ANALYZE -> сценарий B)
* python src/benchmark.py -scale large

# 3.4. Сбор планов выполнения ПОСЛЕ создания индексов (сценарий B) и контрольная сверка
* python src/plans.py -stage after -scale large
* python src/verify.py -scale large


### Шаг 4. Построение итоговых графиков (`plots.py`)
Зачем: агрегирует сырые миллисекунды из results/raw_measurements.csv и results/index_creation.csv и сохраняет визуализации (сравнение PostgreSQL vs SQLite, эффект индексов на двух масштабах, коэффициент ускорения и стоимость CREATE INDEX`) в `report_assets/plots/.python src/plots.py


## 5. Краткое описание запросов и индексной стратегии

* Q1 - выборка всех событий конкретной посылки (`WHERE parcel_id = :parcel_id ORDER BY id ASC`). Ускоряется за счёт сужения поиска по префиксу композитного индекса idx_tracking_events_parcel_time_id
* Q2 - широкий поиск доставленных посылок (`WHERE status = ‘delivered’`, доля ~75–90% строк). Индекс на status осознанно не создавался, так как при низкой селективности планировщик предпочитает последовательное сканирование таблицы.
* Q3 - последние 10 событий посылки (`WHERE parcel_id = :parcel_id ORDER BY event_time DESC, id DESC LIMIT 10`). Композитный индекс (parcel_id, event_time DESC, id DESC) устраняет полную сортировку истории посылки
* Q4 - агрегация событий и уникальных посылок по складам (`JOIN + GROUP BY + COUNT(DISTINCT parcel_id)`). Покрывающий композитный индекс (warehouse_id, parcel_id) ускоряет соединение и подсчёт уникальных значений.Ниже готовый текст README.md - можно просто скопировать и вставить в файл (не забудь в разделе 2. Тестовая среда вписать параметры своего ПК и точные версии PostgreSQL/SQLite)