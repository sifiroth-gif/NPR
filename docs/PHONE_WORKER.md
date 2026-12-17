# NPR на Android (Termux, ARM64)

Установка не меняет игровой курсор, не переводит GitHub Actions в резерв и не отправляет запросов DeepSeek/Nemotron. Не нужен root Android, сервер, ПК, systemd или открытый входящий порт. Предпочтителен Termux F-Droid/GitHub, современный PRoot-Distro v5. Нужны Wi-Fi и свободное место (рекомендуемый резерв 6–10 ГБ, фактическое потребление зависит от размера истории).

В Termux:
```sh
pkg update && pkg install -y proot-distro
termux-wake-lock
proot-distro install ubuntu:24.04
proot-distro login ubuntu
```

Команды ниже выполняются в Ubuntu (приглашение root@localhost, это эмуляция root внутри гостя, не Android root):
```sh
apt-get update && apt-get install -y --no-install-recommends git ca-certificates
git clone --depth 1 https://github.com/sifiroth-gif/NPR.git /tmp/npr-install
bash /tmp/npr-install/deploy/install-phone.sh
```

Проверить строки NPR_PHONE_E5_OK и NPR_PHONE_INSTALLED. Если установка не завершилась, не переключать транспорт. Путь по умолчанию ~/npr, сценарий не удаляет клоны и не очищает память. При повторном запуске используй прежний /tmp/npr-install или сначала обнови его через git pull --ff-only.

## Подключение только после успешной установки

`~/.local/bin/npr-phone keys` — приватный ввод токенов на телефоне без их отображения: GitHub fine-grained PAT для NPR с Contents RW, Variables R, Metadata R; действующие DeepSeek, OpenRouter и прежний NPR_BRIDGE_KEY (пусто только если раньше использовался тот же DeepSeek как fallback). GitHub Secrets не выдаёт старые значения. Если ключи утрачены, это отдельная задача безопасной миграции, а не повод пересоздавать запечатанную главу.

`~/.local/bin/npr-phone check` — чтение состояния и проверка ключа запечатанного кеша, не меняет игру. Сверить курсор, E5 и pending. Дальше между ходами применить порядок переключения из RESIDENT_WORKER.md (обязательно проверить gate на npr/chat; сначала остановить текущие команды). После установки NPR_EXECUTOR=resident, `~/.local/bin/npr-phone run` — процесс в терминале. До переключения он не исполняет запросы. Не выполнять одновременно на двух устройствах.

Для будущих запусков: открыть Termux, `termux-wake-lock`, `proot-distro login ubuntu -- /root/.local/bin/npr-phone run`. Остановить Ctrl+C, после возвращения в Termux `termux-wake-unlock`. Разрешить фоновую работу и убрать ограничение батареи для Termux, не закрывать сессию. Android всё равно может остановить процесс; повторный запуск сверяет GitHub. Никакой гарантии постоянной фоновой работы. При возврате к Actions сначала остановить телефонный процесс, затем изменить NPR_EXECUTOR и проверить незавершённую заявку.

E5 использует два CPU-потока по умолчанию для телефонного профиля. Результат preflight и реальный хронометраж с телефона обязательны: тесты GitHub не доказывают совместимость Android/PRoot. Свёртку сохраняет существующий GitHub workflow, текущий CAS неизменен.

## Быстрая синхронизация

Resident проверяет main и state независимыми параллельными GET; повторно использует локальную копию только при совпадении SHA и чистом tracked-индексе. Повторная проверка заявки читает ref, fetch только при изменении. Публикация результата использует точный lease исходного checkout; при неопределённом push читает состояние удалённой ветки и не затирает новую заявку. CAS игрового TURN и сверка актуального состояния перед ним остаются прежними. Измерять реальную скорость на следующих ходах; обновление Python на границе запроса одноразово.
