# Мониторинг и SIEM

## Метрики Prometheus

Оркестратор отдаёт метрики по адресу `/metrics` в текстовом формате Prometheus.

Доступ:
- `RPA_METRICS_TOKEN=<секрет>` — отдельный токен только для сбора метрик (рекомендуется);
- без него подойдёт API-токен любого пользователя с ролью «наблюдатель» и выше.

| Метрика | Что показывает |
|---|---|
| `gebrpa_info{version}` | версия оркестратора |
| `gebrpa_jobs{status}` | запуски по статусу |
| `gebrpa_jobs_finished_24h{process,status}` | завершённые за сутки запуски |
| `gebrpa_job_duration_seconds_sum/_count{process}` | длительность запусков за сутки |
| `gebrpa_job_queue_wait_seconds` | сколько ждёт самый старый запуск без робота |
| `gebrpa_robots{state}`, `gebrpa_robot_up{robot,os}` | роботы: на связи, заняты, не на связи |
| `gebrpa_queue_items{queue,status}`, `gebrpa_queue_sla_overdue{queue}` | очереди и нарушения SLA |
| `gebrpa_human_tasks_pending` | задачи сотрудникам без решения |
| `gebrpa_saved_minutes_total` | сэкономленный ручной труд |
| `gebrpa_siem_queue`, `gebrpa_siem_sent_total`, `gebrpa_siem_errors_total` | отправка аудита в SIEM |

Готовые файлы:
- [`deploy/prometheus/gebrpa-scrape.yml`](../deploy/prometheus/gebrpa-scrape.yml) — настройка сбора;
- [`deploy/prometheus/gebrpa-alerts.yml`](../deploy/prometheus/gebrpa-alerts.yml) — оповещения: оркестратор недоступен, робот не на связи, запуски ждут, нарушен SLA, много ошибок, SIEM недоступен;
- [`deploy/grafana/gebrpa-dashboard.json`](../deploy/grafana/gebrpa-dashboard.json) — дашборд Grafana (Dashboards → Import).

## Журнал аудита в SIEM

Каждое событие аудита — вход и неудачный вход, изменения процессов, пользователей и секретов, выдача секретов роботу — сразу после записи уходит в SIEM по syslog (RFC 5424).

```bash
RPA_SIEM_URL=udp://siem.corp.local:514      # или tcp://…:514, tls://…:6514
RPA_SIEM_FORMAT=cef                         # cef (по умолчанию) или json
RPA_SIEM_CA=/etc/gebrpa/siem-ca.pem        # свой УЦ для tls://, если нужен
```

- **CEF** понимают ArcSight, MaxPatrol SIEM, KUMA, QRadar; **JSON** удобен для Splunk, ELK, Wazuh.
- По TCP и TLS сообщения передаются с подсчётом длины (RFC 6587).
- Отправка идёт из фонового потока: недоступный SIEM не тормозит работу. События копятся в очереди (до 10 000) и уходят после восстановления связи, а в метриках растёт `gebrpa_siem_queue`.
- Важность в CEF: неудачный вход и удаление секретов/пользователей — 7, изменение секретов и пользователей — 5–6, остальное — 3.
