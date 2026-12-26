# Predictive Query Optimization 1.0.0

Настольное приложение для проверки индексов и переписывания SQL в PostgreSQL.
Интерфейс на русском языке. [Интерактивная демонстрация](https://alexandch.github.io/predictive-query-optimization/#demo)
показывает сохранённый эксперимент на синтетических данных. Для просмотра PostgreSQL не нужен.

## Установка

| Платформа | Файл | Запуск |
| --- | --- | --- |
| Windows 10/11 x64 | `PredictiveQueryOptimization-Setup-1.0.0.exe` | Запустите установщик для текущего пользователя |
| Linux x86_64 | `PredictiveQueryOptimization-1.0.0-Linux-x86_64.tar.gz` | Распакуйте через `tar -xzf`, запустите `./PredictiveQueryOptimization/PredictiveQueryOptimization` |
| macOS Apple Silicon | `PredictiveQueryOptimization-1.0.0-macOS-arm64.zip` | Распакуйте и перенесите приложение в Applications |

Сборки Windows и macOS без доверенной подписи издателя и нотарификации Apple.
ОС может заблокировать запуск. Соблюдайте политику безопасности своей системы.
Linux собирается на Ubuntu 24.04. Поддержка старых систем не проверена.
Сравните SHA-256 с `SHA256SUMS.txt` через `Get-FileHash`, `sha256sum` или `shasum -a 256`.

Для запуска на Ubuntu 24.04 нужны системные библиотеки Qt для графической среды.
Если при старте отсутствует `libEGL.so.1` или библиотеки XCB, установите зависимости.

```sh
sudo apt update
sudo apt install libegl1 libgl1 libglib2.0-0t64 libfontconfig1 fonts-dejavu-core libdbus-1-3 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-xinerama0
```

## Первое подключение

- Подключите доверенный сервер PostgreSQL, выберите схемы и проверьте доступ.
- Для создания копий нужны клиентские утилиты pg_dump и pg_restore и право CREATEDB на тестовом сервере.
- Выполняйте реальные пробы только на изолированном стенде. Проверка может создавать индексы, выполнять команды записи и фиксировать транзакции на копиях.
- Прогноз по плану приблизителен. Сопоставьте исходный SQL, индекс, переписывание и их комбинацию. Проверьте соответствие результатов, итоговых данных и разброс времени.

[Документация и исходный код](https://github.com/Alexandch/predictive-query-optimization/tree/v1.0.0)
· [Сообщить о проблеме](https://github.com/Alexandch/predictive-query-optimization/issues)
· GPL-3.0-only. Сторонние компоненты сохраняют собственные лицензии.
