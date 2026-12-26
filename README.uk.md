# ZAGOR Disk Monitor

[![CI](https://github.com/ZaGOR-1/zagor-disk-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/ZaGOR-1/zagor-disk-monitor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux%20%7C%20Proxmox-orange.svg)](https://www.proxmox.com/en/products/proxmox-virtual-environment/overview)

[English](README.md) · [Релізи](https://github.com/ZaGOR-1/zagor-disk-monitor/releases) · [Історія змін](CHANGELOG.md)

Набір легких утиліт для моніторингу дисків Linux, зокрема хоста Proxmox VE. Початкове призначення — Lenovo ThinkStation D30 із SATA SSD, SATA HDD та SAS HDD. Сторонні бібліотеки Python не потрібні.

## Як це виглядає

![ZAGOR Disk Monitor — температури SMART п’яти дисків на Proxmox-хості автора](docs/images/disk-temps.png)

Реальний вивід утиліти на Lenovo ThinkStation D30 із Proxmox VE.

## Компоненти

| Утиліта | Призначення | Інтервал |
|---|---|---|
| `zagor-monitor` | Інтерактивний огляд, SMART, I/O, історія й JSON | 2 с I/O, 45 с SMART |
| `disk-temps` | Температури SMART та кольоровий статус | Одноразово |
| `disk-io` | Швидкість читання/запису, затримки, IOPS, черга, зайнятість | 2 с |
| `disk-io-logger` | Історія показників у CSV | 10 с |
| `disk-io-logger.service` | Фоновий збір через systemd | Автозапуск після увімкнення |

## Єдиний монітор v1.2.0

На екрані F3 та в JSON за наявності даних видно [обсяги читання й запису за весь час та оцінку ресурсу SSD](docs/monitor.uk.md#ata-device-statistics). Журнал і надалі містить лише статистику вводу-виводу Linux. Див. [результати перевірки на Proxmox VE та обмеження](docs/monitor.uk.md#перевірка-на-proxmox-ve).

Потрібен Python 3.10+. Після встановлення запусти `sudo zagor-monitor`. Без root доступні показники ядра, але SMART може бути недоступний. Клавіша Tab перемикає екрани, стрілки вибирають диск, Enter показує деталі, ? відкриває довідку, q завершує роботу. Для знімка використовуй `zagor-monitor --json`.

[Керування, конфігурація, поля JSON, архітектура й усунення проблем](docs/monitor.uk.md) · [Приклад INI](config.ini.example)

## Встановлення на Debian / Proxmox VE

Виконуй на самому хості, а не у VM чи LXC. Для SMART та встановлення потрібні права root.

```bash
sudo apt update
sudo apt install git python3 smartmontools
git clone https://github.com/ZaGOR-1/zagor-disk-monitor.git
cd zagor-disk-monitor
sudo ./install.sh --enable-logger
```

Якщо працюєш під root у Proxmox, `sudo` не потрібне. Інсталятор замінює наявні чотири команди, спільні модулі Python й unit-файл; зроби резервну копію власних змін. CSV не видаляються інсталятором, але звичайна політика очищення логера залишається чинною. Без `--enable-logger` інсталятор не запускає і не перезапускає службу; якщо вона вже працює, продовжить працювати до явного перезапуску.

## Використання

```bash
sudo disk-temps
sudo watch -c -t -n 30 disk-temps
sudo disk-temps sda

disk-io
disk-io sda
disk-io sda sdd sde
```

Вихід — Ctrl+C. Для таблиці `disk-io` бажано мати термінал шириною щонайменше 105 символів. Опція `disk-temps --no-color` вимикає ANSI-кольори. Пороги температури 45/55 °C і зайнятості 60/90% умовні, не є паспортними межами чи діагнозом. Деякі RAID/USB-контролери потребують спеціальних параметрів SMART, яких тут немає.

## Логування

```bash
systemctl status disk-io-logger --no-pager
journalctl -u disk-io-logger -n 30 --no-pager
ls -lh /var/log/disk-io/
tail -n 20 /var/log/disk-io/$(date +%F).csv
```

Перший запис з'являється після одного інтервалу збору. Окремий файл на добу, час локальний із зазначенням зміщення UTC. За замовчуванням зберігаються 14 календарних діб, включаючи поточну; старі CSV з іменами у форматі дати автоматично видаляються. Не зберігай сторонні файли в каталозі логера. Записуються також періоди простою.

Для запису лише активних дисків або зміни інтервалу виконай `systemctl edit disk-io-logger`:

```ini
[Service]
ExecStart=
ExecStart=/usr/local/sbin/disk-io-logger --interval 10 --retention 14 --active-only
```

Потім `systemctl restart disk-io-logger`. Без `--active-only` зберігається повна історія, що краще для розрахунку середніх. Окремий тестовий збір: `disk-io-logger --interval 2 --once --directory /tmp/disk-io-sample`.

### Поля CSV

| Поле | Значення |
|---|---|
| `timestamp`, `sample_s` | Час завершення та фактична тривалість вибірки, с |
| `device`, `model` | Ім'я пристрою та модель із sysfs |
| `read_mib_s`, `write_mib_s` | Швидкість читання/запису, МіБ/с |
| `read_iops`, `write_iops` | Завершені операції читання/запису за секунду |
| `read_await_ms`, `write_await_ms` | Середня затримка, мс; порожньо за відсутності завершених операцій |
| `queue` | Середня кількість незавершених I/O |
| `util_pct` | Частка часу зайнятості диска, % |
| `read_bytes`, `write_bytes` | Кількість прочитаних/записаних байтів за інтервал |

Для загального обсягу підсумовуй байти; середню швидкість та зайнятість зважуй на `sample_s`, затримки — на кількість відповідних операцій. Пропуски в логах не означають простій. Інтервал на межі доби записується за датою завершення. Імена `/dev/sdX` можуть змінюватися після перезавантаження. Перед порівнянням історії перевір ідентичність пристрою. Фільтрування за іменем блочного пристрою не гарантує, що він фізичний; віртуальні диски теж можуть відображатися. Лічильники ядра не тотожні швидкості додатків або фізичного носія. 100% зайнятості не універсальний критерій насичення SSD/NVMe; висока затримка сама по собі не означає поломку.

## Видалення

```bash
systemctl disable --now disk-io-logger.service
rm -f /etc/systemd/system/disk-io-logger.service
systemctl daemon-reload
rm -f /usr/local/sbin/disk-temps /usr/local/sbin/disk-io /usr/local/sbin/disk-io-logger /usr/local/sbin/zagor-monitor
rm -rf /usr/local/sbin/zagor
```

Логи залишаються в `/var/log/disk-io/`.

## Розробка й тести

Виконуй з кореня репозиторію:

```sh
python3 -m unittest discover -s tests -v
python3 -m py_compile bin/disk-temps bin/disk-io bin/disk-io-logger bin/zagor-monitor bin/zagor/*.py tests/*.py
sh -n install.sh
DESTDIR="$(mktemp -d)" sh install.sh
```

CI перевіряє Ubuntu 22.04 та 24.04 для main, гілок feature і refactor та запитів на злиття в main. Тести використовують синтетичні дані, псевдотермінал Linux і тимчасовий каталог встановлення. Реальні диски та права root не потрібні.

[Аудит архітектури й перевірки v1.1.1 (англійською)](docs/audits/v1.1.1-code-quality-audit.md)

## Ліцензія

Проєкт поширюється за [ліцензією MIT](LICENSE).
