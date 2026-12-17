# NPR: постоянный исполнитель на Linux

Цель: убрать создание GitHub-hosted окружения на каждый ход. Один долгоживущий Python-процесс, локальные Git-клоны, уже загруженный E5. Используются исходные chat_bridge, планировщик, модели, проверка и CAS. Состояние каждый раз подтверждается по Git; не появляется второй источник канона. Игровая свёртка пока остаётся прежней GitHub Actions (PAT push в game-state/shiki запускает workflow). Это не новый агент и не перенос мастерства из ChatGPT.

## 1. Машина

OCI Always Free, Ubuntu 24.04 ARM64, VM.Standard.A1.Flex, 2 OCPU / 12 GB RAM, диск 50–80 GB в пределах бесплатного общего лимита. Проверить метку Always Free eligible и цену в своей консоли. Не подключать платный план автоматически. Наличие A1 в домашнем регионе не гарантировано; Oracle может изъять простаивающие экземпляры. Допустим любой другой Linux с теми же ресурсами. SSH с ключом, вход только с нужных адресов; HTTP-сервер и публичные игровые порты не требуются.

## 2. Установка

На созданной машине под обычным пользователем Ubuntu:

```bash
git clone --depth 1 https://github.com/sifiroth-gif/NPR.git /tmp/npr-install
bash /tmp/npr-install/deploy/install-resident.sh
```

Скрипт ставит зависимости, три отдельных клона, Python venv, E5 и unit systemd. Он не включает сервис и не переключает игровой транспорт.

## 3. Секреты

В GitHub создать fine-grained PAT только для NPR: Contents read/write, Variables read, Metadata read (автоматически). Если доступ к Variables read ограничен политикой аккаунта, не переключать транспорт до успешного preflight. Для частного репозитория понадобится разрешение владельца. Токен не должен быть в URL, репозитории или чате.

Редактировать на сервере `~/.config/npr/worker.env` (0600): GH_TOKEN, DEEPSEEK_API_KEY, OPENROUTER_API_KEY, прежний NPR_BRIDGE_KEY. GitHub не показывает уже записанное значение секрета. Нужен прежний ключ из собственных записей; если он утерян, сначала отдельно согласовать повторную настройку sealed cache из приватного плана. Не заменять ключ случайным, не менять главу. Если Actions использовал fallback DEEPSEEK_API_KEY, требуется тот же ключ. Установка и preflight не должны расходовать токены моделей.

```bash
nano ~/.config/npr/worker.env
chmod 600 ~/.config/npr/worker.env
cd ~/npr/engine
set -a
source ~/.config/npr/worker.env
set +a
export GIT_ASKPASS="$HOME/npr/engine/deploy/git-askpass.sh"
export GIT_TERMINAL_PROMPT=0
export NPR_MEANING_MODEL="$HOME/npr/meaning"
~/npr/venv/bin/python -m rpg_engine.resident --chat ~/npr/chat --state ~/npr/state --lock ~/npr/resident.lock --check
unset GH_TOKEN DEEPSEEK_API_KEY OPENROUTER_API_KEY NPR_BRIDGE_KEY
```

Preflight проверяет синхронизацию, дешифрование существующего кеша и подготовленной капсулы, игровой курсор и E5 без запроса писателю. `resident_enabled:false` нормально до переключения; если чтение Variables не подтверждено, после установки переменной проверить ещё раз до запуска.

## 4. Переключение без двух исполнителей

Проводить между ходами, после завершения всех запусков NPR literary turn и получения результата на последнюю заявку. В GitHub Settings → Secrets and variables → Actions → Variables добавить repository variable NPR_EXECUTOR=resident. Ветка npr/chat и main должны содержать условие `vars.NPR_EXECUTOR != 'resident'` у job turn. Это отключает обработку заявок Actions, но не свёртку и тесты. Не отправлять заявки во время переключения.

```bash
sudo loginctl enable-linger "$USER"
systemctl --user enable --now npr-resident.service
systemctl --user status npr-resident.service
journalctl --user -u npr-resident.service -n 40 --no-pager
```

Первая проверка после активации — штатная команда consult (чтение без изменения хода), затем один обычный ход и замер. Сверить nonce, SHA, NEXT и фактическую свёртку. При необходимости свёртку запустить вручную через Actions → Shiki live memory fold → Run workflow → game-state/shiki. Не отправлять новый ход при неразрешённом сбое.

## 5. Резервный режим

Сначала `systemctl --user stop npr-resident.service` и дождаться штатного завершения активной команды; затем убрать NPR_EXECUTOR или установить actions. После этого Actions снова обслуживает новые заявки. Если команда осталась необработанной, проверить TURN и NPR_RESULT, затем запустить NPR literary turn вручную на npr/chat. Не посылать тот же ход новым nonce вслепую. Автоматический failover намеренно не включён: двойной вызов модели и спор за публикацию опаснее ручного переключения.

## 6. Эксплуатация

Сервис опрашивает GitHub ref с ETag каждые 5 секунд, обрабатывает один запрос одновременно и использует штатный CAS. Ключи лежат только в локальном environment-файле. При ошибках доступа — backoff, при новом main — fast-forward и перезапуск Python на границе запроса, чтобы не смешивать версии. При изменении требований зависимостей между ходами остановить сервис и повторить installer. Перезапуск E5 при обновлении кода закономерен. Память и модель не заменяются статической сводкой; индекс может перестраиваться по версии состояния. Реальное ускорение, расход диска и устойчивость OCI определяются измерением после запуска, не обещаны заранее.

## Android

Для Termux используется отдельный установщик без sudo и systemd: [PHONE_WORKER.md](PHONE_WORKER.md). Порядок проверки и безопасного переключения общий.
