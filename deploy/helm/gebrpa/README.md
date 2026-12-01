# Helm-чарт GebRPA

Оркестратор (веб-интерфейс, API, MCP, планировщик) и Linux-роботы с Chromium и Tesseract в Kubernetes.

```bash
helm install rpa ./deploy/helm/gebrpa -n rpa --create-namespace \
  --set publicUrl=https://rpa.company.ru \
  --set ingress.enabled=true --set ingress.host=rpa.company.ru \
  --set database.url='postgresql+psycopg://rpa:пароль@postgres.db.svc:5432/rpa' \
  --set robots.replicas=3

# главный ключ для первого входа
kubectl -n rpa get secret rpa-gebrpa -o jsonpath='{.data.RPA_TOKEN}' | base64 -d; echo
```

## Что разворачивается

| Ресурс | Назначение |
|---|---|
| Deployment оркестратора (1 реплика, Recreate) | веб-интерфейс, API, `/mcp`, `/metrics`, планировщик расписаний и триггеров |
| Service, Ingress (по желанию) | доступ к интерфейсу и API |
| PVC `/data` | SQLite (если без PostgreSQL) и файл ключа шифрования |
| Secret | `RPA_TOKEN`, `RPA_SECRET_KEY` (генерируются и сохраняются между обновлениями), строка БД, секреты SSO и метрик |
| Deployment роботов | каждый под — отдельный робот, имя = имя пода; Chromium с `/dev/shm` в памяти |
| ServiceMonitor (по желанию) | сбор метрик Prometheus Operator |

## Главное

- **Оркестратор — одна копия.** В нём работает планировщик: несколько копий запускали бы задачи по расписанию дважды. Нагрузку несут роботы — масштабируйте `robots.replicas`.
- **PostgreSQL** для промышленной эксплуатации: `database.url`. Без него — SQLite на томе (пилот).
- **Ключ шифрования** (`RPA_SECRET_KEY`) сохраните отдельно: без него секреты в базе не расшифровать. Secret и PVC помечены `helm.sh/resource-policy: keep` и не удаляются вместе с релизом.
- **Свои секреты**: `existingSecret=<имя>` с ключами `RPA_TOKEN`, `RPA_SECRET_KEY` и при необходимости `RPA_DATABASE_URL`, `RPA_OIDC_CLIENT_SECRET`, `RPA_METRICS_TOKEN`.
- **Токен роботов**: лучше отдельный пользователь с ролью «robot» — `robots.tokenFromSecret=<Secret с ключом RPA_TOKEN>`.
- **SSO, SIEM и прочее** — через `orchestrator.env`, например `--set orchestrator.env.RPA_OIDC_ISSUER=https://sso…`.
- **Ingress**: увеличьте `proxy-body-size` (видео и файлы запусков) и `proxy-read-timeout` (MCP `run_process` ждёт итог до 300 с) — примеры в `values.yaml`.
- **Роботы для Windows** (окна, 1С, Citrix) в Kubernetes не запускаются — ставятся на Windows-машины и подключаются к тому же оркестратору.

## Образы

`ghcr.io/vladkondratyev/gebrpa-orchestrator` и `ghcr.io/vladkondratyev/gebrpa-robot` собирает GitHub Actions при выпуске версии (`.github/workflows/docker.yml`). Свой реестр:

```bash
docker build --target orchestrator -t registry.company.ru/gebrpa-orchestrator:0.10.1 .
docker build --target robot        -t registry.company.ru/gebrpa-robot:0.10.1 .
helm install rpa ./deploy/helm/gebrpa --set image.orchestrator=registry.company.ru/gebrpa-orchestrator \
  --set image.robot=registry.company.ru/gebrpa-robot
```

Чарт проверяется в CI: `helm lint` и `kubeconform` по схемам Kubernetes в трёх конфигурациях.
