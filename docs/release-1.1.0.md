# Predictive Query Optimization 1.1.0

## English and Russian desktop interface

Check SQL rewrites, indexes and transaction performance on PostgreSQL test copies.
The desktop app now includes English across connection setup, query analysis,
transaction checks, history, experiments and training.

Select **English** in **Язык / Language** on the home screen or in Settings.
Russian remains the default. Save edits and results before switching languages.
The workspace reopens, remembers your choice and clears session passwords.
For a single session, start the executable with `--language en`.
Your SQL, database names and saved screenshots stay in their original language.

[Explore the demo in English](https://alexandch.github.io/predictive-query-optimization/?lang=en#demo)
or run `python scripts/demo.py --language en` from the source environment with local PostgreSQL tools.

## Русский и английский интерфейс

Выберите язык на стартовом экране или в настройках. Переведены подключение к БД,
анализ запросов и транзакций, история, эксперименты, обучение и демонстрация.
Русский язык остаётся основным. Сохраните правки и результаты до переключения.
Рабочее окно откроется заново, выбор сохранится, пароли потребуется ввести повторно.
Для одного сеанса используйте `--language en` или `--language ru`.

[Интерактивная демонстрация](https://alexandch.github.io/predictive-query-optimization/#demo)
показывает сохранённый эксперимент без подключения к БД.

## Downloads / Установка

| Platform | File | Installation / Установка |
| --- | --- | --- |
| Windows 10/11 x64 | `PredictiveQueryOptimization-Setup-1.1.0.exe` | Run the per-user installer / Запустите установщик для текущего пользователя |
| Linux x86_64 | `PredictiveQueryOptimization-1.1.0-Linux-x86_64.tar.gz` | Extract / Распакуйте через `tar -xzf`, затем запустите `./PredictiveQueryOptimization/PredictiveQueryOptimization` |
| macOS Apple Silicon | `PredictiveQueryOptimization-1.1.0-macOS-arm64.zip` | Extract and move the app to Applications / Распакуйте и перенесите приложение в «Программы» |

Verify the download against `SHA256SUMS.txt`. Windows and macOS builds lack
a trusted publisher signature. The macOS app is not notarized. Your OS may block launch.

Сверьте SHA-256 с `SHA256SUMS.txt`. Сборки Windows и macOS без доверенной подписи
издателя. Нотарификация Apple не проводилась. ОС может заблокировать запуск.

### Ubuntu 24.04 · Qt libraries / Библиотеки Qt

```sh
sudo apt update
sudo apt install libegl1 libgl1 libglib2.0-0t64 libfontconfig1 fonts-dejavu-core libdbus-1-3 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-xinerama0
```

### PostgreSQL

Use an isolated test server for execution. Trials can create indexes, write data and
commit transactions on copies. Creating copies requires `pg_dump`, `pg_restore`
and the `CREATEDB` privilege on the test server.

Для фактических проверок используйте изолированный стенд. На копиях приложение
может создавать индексы, изменять данные и фиксировать транзакции. Для создания
копий нужны `pg_dump`, `pg_restore` и право `CREATEDB` на тестовом сервере.

[Source / Исходный код](https://github.com/Alexandch/predictive-query-optimization/tree/v1.1.0)
· [Issues / Сообщить о проблеме](https://github.com/Alexandch/predictive-query-optimization/issues)
· GPL-3.0-only
