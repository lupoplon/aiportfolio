# Демонстрационный сервер

Пример для Debian/Ubuntu с Python 3.11+, systemd и nginx. Изменения отправляются
в GitHub обычным `git push`. На сервере оператор делает `git pull` и запускает
скрипт релиза. Git-копия остаётся у оператора. Сервис запускается из
`/srv/portfolio/current`. В релиз входят пакет приложения, зависимости и
`docs/data-model/credit-portfolio.md`, который читает чат. Спецификации,
сценарии, тесты, локальные данные и секреты в релиз не копируются.

## 1. На своём компьютере — первый push в aiportfolio

В командах ниже замените `ВАШ_ЛОГИН` на владельца репозитория на GitHub.
Первый push рассчитан на пустой репозиторий. Для SSH на вашем компьютере
нужен ключ с доступом к нему.

~~~sh
cd /home/sergey/p/aiportfeller/v0.16
git status --short
git add -u
git add -- deploy/ docs/DEPLOYMENT.md \
  src/portfolio/server_snapshots.py tests/test_server_snapshots.py
git diff --cached --stat
git commit -m "Prepare aiportfolio demo for deployment"
~~~

`git add -u` включает изменения во всех отслеживаемых файлах. Просмотрите
список перед коммитом. Если изменения уже закоммичены, перейдите к настройке
адреса. `.env`, рабочая база и локальная синтетика исключены из Git.

~~~sh
GITHUB_OWNER='ВАШ_ЛОГИН'
git remote add aiportfolio "git@github.com:$GITHUB_OWNER/aiportfolio.git"
git remote get-url --push aiportfolio
~~~

В выводе должен быть адрес `git@github.com:ВАШ_ЛОГИН/aiportfolio.git`. Если remote уже
создан, выполните только `git remote get-url --push aiportfolio`. После проверки отправьте ветку `main`:

~~~sh
git push -u aiportfolio main
~~~

## 2. На сервере — первый запуск

Установите зависимости и создайте Linux-пользователя `portfolio`.
Если он уже существует, пропустите `adduser`.

~~~sh
sudo apt install git curl python3-venv nginx apache2-utils
sudo adduser --disabled-password --gecos "" portfolio
sudo install -d -o portfolio -g portfolio /srv/portfolio /srv/portfolio/snapshots
sudo install -d -m 0700 -o portfolio -g portfolio /srv/portfolio/runtime
sudo -u portfolio touch /srv/portfolio/.env
sudo chmod 600 /srv/portfolio/.env
~~~

Дайте пользователю `portfolio` доступ на чтение приватного репозитория.
Если у него ещё нет подходящего SSH-ключа, создайте отдельный:

~~~sh
sudo -u portfolio -H sh -c 'install -d -m 700 "$HOME/.ssh" &&
  ssh-keygen -t ed25519 -f "$HOME/.ssh/aiportfolio_deploy" -N "" &&
  cat "$HOME/.ssh/aiportfolio_deploy.pub"'
~~~

Добавьте выведенный публичный ключ в GitHub в настройках репозитория
**aiportfolio → Settings → Deploy keys** с доступом на чтение. Затем из
своего терминала на сервере, подставив владельца репозитория, выполните:

~~~sh
GITHUB_OWNER='ВАШ_ЛОГИН'
sudo -u portfolio -H bash -c 'git clone \
  -c core.sshCommand="ssh -i $HOME/.ssh/aiportfolio_deploy -o IdentitiesOnly=yes" \
  "$1" /srv/portfolio/aiportfolio' bash "git@github.com:$GITHUB_OWNER/aiportfolio.git"
~~~

Если у `portfolio` уже настроен ключ с доступом к GitHub, используйте:

~~~sh
GITHUB_OWNER='ВАШ_ЛОГИН'
sudo -u portfolio -H git clone "git@github.com:$GITHUB_OWNER/aiportfolio.git" /srv/portfolio/aiportfolio
~~~

На сервере в том же терминале:

~~~sh
cd /srv/portfolio/aiportfolio
sudoedit /srv/portfolio/.env
sudo install -m 0644 deploy/portfolio.service /etc/systemd/system/portfolio.service
sudo systemctl daemon-reload
sudo systemctl enable portfolio.service
~~~

Заполните `/srv/portfolio/.env` по `.env.example`. Для показа включите
`EDA_MVP_ENABLED=1` и настройте нужный LLM-провайдер. Systemd задаёт
порт 5000, путь к базе и папку снимков. В `/srv/portfolio/runtime` остаются
БД, сессии, мониторы и модели при обновлении кода.

Через `sudo visudo -f /etc/sudoers.d/portfolio-deploy` разрешите учётной записи
перезапуск только этого сервиса. На Debian/Ubuntu путь к `systemctl` обычно
`/usr/bin/systemctl`, он должен совпадать с путём в скрипте.

~~~sudoers
portfolio ALL=(root) NOPASSWD: /usr/bin/systemctl restart portfolio.service
~~~

После настройки `sudoers` запустите первый релиз на сервере:

~~~sh
sudo -u portfolio -H /srv/portfolio/aiportfolio/deploy/release.sh
~~~

## 3. Последующие обновления

На своём компьютере после коммита:

~~~sh
git push aiportfolio main
~~~

На сервере вставьте эту команду целиком:

~~~sh
sudo -u portfolio -H bash -c 'cd /srv/portfolio/aiportfolio && git pull --ff-only && ./deploy/release.sh'
~~~

Команда выполнит и Git, и релиз от имени Linux-пользователя `portfolio`.
Если `git pull` завершится ошибкой, скрипт релиза не запустится. `aiportfolio` —
имя репозитория и каталога.

Скрипт берёт файлы из текущего коммита, создаёт отдельное окружение,
переключает текущий релиз и проверяет HTTP-ответ локального приложения.
Если проверка запуска не проходит, переключает ссылку на предыдущий релиз.
База при откате кода остаётся общей. Для диагностики выполните
`sudo journalctl -u portfolio.service -n 100`.

## 4. Публичный адрес и пароль

Nginx запрашивает логин и пароль через браузер и защищает все пути,
включая API, файлы и документацию API. Авторизованные посетители работают
в одной общей демосреде. Создайте отдельный пароль для показа; чтобы сменить
его, повторите `htpasswd` без `-c`. Здесь `www-data` — группа рабочего
процесса nginx в Debian/Ubuntu.

~~~sh
sudo htpasswd -cB /etc/nginx/portfolio.htpasswd demo
sudo chown root:www-data /etc/nginx/portfolio.htpasswd
sudo chmod 640 /etc/nginx/portfolio.htpasswd
~~~

В firewall провайдера и на сервере разрешите входящие TCP 80 и 443.
Порт 5000 слушает только `127.0.0.1`. Если используете домен,
направьте его запись A на свой IPv4. Если домена нет, в `DEMO_HOST` укажите
сам публичный IPv4, например `203.0.113.10` замените своим адресом.

Команды nginx выполняйте из `/srv/portfolio/aiportfolio` в административной сессии.

Установите Certbot по [его инструкции для вашего дистрибутива](https://certbot.eff.org/instructions).
Для сертификата на IPv4 с webroot нужен Certbot 5.4 или новее.
[Документация Let's Encrypt по IP-сертификатам](https://letsencrypt.org/2026/03/11/shorter-certs-certbot/)

~~~sh
DEMO_HOST=203.0.113.10
sudo install -d -m 0755 /var/www/portfolio-acme
sed "s/DEMO_HOST/$DEMO_HOST/g" deploy/nginx-http.conf | sudo tee /etc/nginx/conf.d/portfolio-http.conf >/dev/null
sudo nginx -t
sudo systemctl reload nginx
~~~

Выполните одну команду выпуска сертификата. Для IPv4:

~~~sh
sudo certbot certonly --webroot -w /var/www/portfolio-acme --cert-name "$DEMO_HOST" --preferred-profile shortlived --ip-address "$DEMO_HOST"
~~~

Для домена:

~~~sh
sudo certbot certonly --webroot -w /var/www/portfolio-acme --cert-name "$DEMO_HOST" -d "$DEMO_HOST"
~~~

Если на этом порту обслуживаются и другие сайты, назначьте демо-сайт
сервером по умолчанию для IPv4 (`listen 443 ssl default_server;`). Это
нужно для клиентов, которые при обращении к IP не передают SNI. Если
существующий сервер по умолчанию трогать нельзя, используйте домен.

Подключите HTTPS и настройте перезагрузку nginx после продления:

~~~sh
sed "s/DEMO_HOST/$DEMO_HOST/g" deploy/nginx-https.conf | sudo tee /etc/nginx/conf.d/portfolio-https.conf >/dev/null
sudo install -D -m 0755 deploy/portfolio-renew.sh /etc/letsencrypt/renewal-hooks/deploy/portfolio-reload-nginx
sudo nginx -t
sudo systemctl reload nginx
sudo certbot renew --dry-run
systemctl list-timers --all | grep -i certbot
~~~

Certbot должен автоматически проверять продление. Для IPv4 это особенно важно:
Let's Encrypt выпускает такой сертификат примерно на шесть дней.

Из интернета откройте `https://<IPv4>/` или `https://<домен>/`.
Перед показом проверьте оба ответа с компьютера вне сервера. Первая команда
ожидает `401`, вторая спросит пароль и должна вернуть `200`.

~~~sh
curl -s -o /dev/null -w '%{http_code}\n' "https://$DEMO_HOST/api/status"
curl -s -o /dev/null -w '%{http_code}\n' -u demo "https://$DEMO_HOST/api/status"
~~~

## 5. Синтетика и сценарии

Поместите существующие папки `2026-06-30`, `2026-07-31`, `2026-08-31` и
`2026-09-30` в `/srv/portfolio/snapshots` или сгенерируйте их там после
первого релиза, выполнив команду под `portfolio`:

~~~sh
/srv/portfolio/current/.venv/bin/python -m portfolio.synthetic --output /srv/portfolio/snapshots
~~~

В каждом снимке нужны `applications.csv`, `monthly.csv`, `overdue.csv`.
Дополнительные `features.csv` и `bki.csv` подхватываются, если присутствуют.
Сервису нужно право чтения этих файлов.

Откройте «Загрузка данных», выберите «Снимок на сервере», затем
«Загрузить в новый набор» → «Собрать витрину» → «Передать в анализ и обновить
мониторинги». Для демонстрации обновления начните с июня, создайте мониторинг
и публикуйте последующие месяцы по одному. Локальный компьютер нужен только
для браузера. Ожидаемые значения — в [прогоне на синтетике](SYNTHETIC_WALKTHROUGH.md).
