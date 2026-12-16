# Flight Delay в Kubernetes · ДЗ2

[![Kubernetes](https://github.com/ErmolinaEK/flight-delay-k8s/actions/workflows/kubernetes.yml/badge.svg)](https://github.com/ErmolinaEK/flight-delay-k8s/actions/workflows/kubernetes.yml)
[![Images](https://github.com/ErmolinaEK/flight-delay-k8s/actions/workflows/images.yml/badge.svg)](https://github.com/ErmolinaEK/flight-delay-k8s/actions/workflows/images.yml)

Сервис из [ДЗ1](https://github.com/ErmolinaEK/flight-delay-oip) оценивает вероятность прилёта с опозданием от 15 минут на внутреннем рейсе США. В ДЗ2 один ONNX-файл обслуживает две реплики, а Redis позволяет обновить историческую долю задержек без пересборки модели.

**Для проверки** · [Манифесты](k8s/) · [check.yaml](check.yaml) · [Пример запроса](examples/morning.json) · [Отчёт](docs/verification.md) · [Контейнеры](https://github.com/ErmolinaEK/flight-delay-k8s/pkgs/container/flight-delay-k8s)

## Архитектура

```mermaid
flowchart TD
    J["Job model-download"] -->|ONNX + SHA-256| V["PVC inference-data"]
    A["Клиент"] --> S["ClusterIP inference:8080"]
    S --> P["Pod 1"]
    S --> Q["Pod 2"]
    V -->|readOnly| P
    V -->|readOnly| Q
    P -->|feature_key| R["Redis features:6379"]
    Q -->|feature_key| R
    H["HPA по CPU"] -->|2–3 реплики| D["Deployment inference"]
    D -.-> P
    D -.-> Q
```

- **Модель.** Job получает готовый файл из зафиксированного по digest публичного образа ДЗ1, проверяет SHA-256 и атомарно записывает файл на PVC. Проверенный файл при повторном выполнении сохраняется. В образах приложения нет весов. Каждый init-контейнер только ожидает появления файла.
- **Готовность.** Приложение берёт MODEL_NAME и MODEL_PATH из inference-config. До завершения проверки SHA-256, загрузки ONNX и пробного предсказания оно не обслуживает HTTP-запросы. Startup и readiness проверяют /v2/health/ready, liveness проверяет /v2/health/live.
- **Ресурсы.** Для каждой реплики запрошено 150m CPU и 160 MiB памяти, лимиты составляют 1 CPU и 512 MiB. HPA использует среднюю загрузку CPU в процентах от запроса. При цели 60% ориентир составляет 90m на реплику. Окно стабилизации при уменьшении числа реплик равно 30 секундам.
- **Хранилище.** Используется ReadWriteOnce с привязкой потребителей к одному узлу через podAffinity. Это подходит для стандартного local-path в учебном кластере. Схема переживает удаление Pod, но не обеспечивает устойчивость к потере узла. Для разных узлов нужен совместимый общий том, например ReadWriteMany, и пересмотр affinity.
- **Условия запуска.** Linux amd64, стандартный StorageClass с динамической выдачей PVC, доступ к GHCR и Docker Hub, рабочие DNS и Metrics Server. Проверки проводятся в отдельном k3d/K3s. В манифестах нет фиксированного namespace и кластерных ролей.

## Полная проверка

Запускайте команды из корня проекта в тестовом кластере. Скрипт проверяет полномочия текущего пользователя, создаёт namespace со случайным именем, применяет манифесты, проверяет сценарии и удаляет только созданный им namespace. Кластер и роли администратора скрипт не создаёт. Для запуска без локального кластера доступен GitHub Actions → Kubernetes acceptance → Run workflow.

```bash
kubectl config current-context
kubectl auth can-i '*' '*' --all-namespaces
kubectl auth can-i create namespaces
python3 -m venv .venv
source .venv/bin/activate
python -m pip install PyYAML==6.0.3
python scripts/verify.py
```

Обе команды проверки прав должны вывести yes. У пользователя, запускающего проверку, и у рабочих Pod разные права. Приложение не получает токен API Kubernetes. Только Job feature-credentials использует ограниченную роль для чтения и обновления одного Secret в своём namespace.

## Ручное развёртывание

```bash
export NS="flight-demo-$(date +%s)"
kubectl create namespace "$NS"
kubectl -n "$NS" apply -f k8s/
kubectl -n "$NS" wait --for=condition=complete job/model-download job/feature-credentials --timeout=180s
kubectl -n "$NS" rollout status deployment/features --timeout=180s
kubectl -n "$NS" rollout status deployment/inference --timeout=180s
kubectl -n "$NS" get pods,pvc,jobs,svc,hpa
kubectl -n "$NS" port-forward svc/inference 8080:8080
```

Из другого терминала в корне проекта выполните

```bash
curl -fsS http://127.0.0.1:8080/v2
curl -fsS http://127.0.0.1:8080/v2/models/flight-delay
curl -fsS -H 'Content-Type: application/json' --data-binary @examples/morning.json \
  http://127.0.0.1:8080/v2/models/flight-delay/infer
```

Ожидается один выход delay_probability типа FP32 с формой [1,1] и значением около 0.09554335. Внутри того же namespace доступен адрес http://inference:8080. При удалении Pod, к которому привязан port-forward, запустите проброс порта повторно.

## Признаки в Redis

В Secret inference-db имя пользователя и пароль генерируются при развёртывании. Если уже заданы username и password, Job их сохраняет. Учётные данные действуют в рамках тестового окружения до удаления Secret и Pod. База хранит только тестовые данные в памяти. При пересоздании Redis восстанавливается начальное значение.

В [примере с Redis](examples/redis.json) параметр feature_key указывает ключ flight:demo. Сервис при каждом запросе подставляет в колонку 13 с нуля историческую долю задержек для маршрута и времени вылета. Остальные 28 признаков остаются прежними. [Порядок признаков модели](https://github.com/ErmolinaEK/flight-delay-oip/blob/2ee365dc8c8cfe43de3d5fe2d5090bc03c385418/model-spec.json).

В терминале с переменной NS и работающим в фоне port-forward выполните

```bash
for rate in 0.11 0.55 0.11; do
  kubectl -n "$NS" exec deploy/features -- sh -ec \
    'redis-cli --user "$DB_USERNAME" SET flight:demo "$1"' redis "$rate"
  curl -fsS -H 'Content-Type: application/json' --data-binary @examples/redis.json \
    http://127.0.0.1:8080/v2/models/flight-delay/infer
  echo
done
```

Прогнозы должны составить 9,55% → 15,52% → 9,55%. Без feature_key сервис использует только переданный тензор. При неизвестном ключе запрос с Redis возвращает 404, при недоступности базы или некорректном значении — 503.

## Обновление и откат

В [check.yaml](check.yaml) указаны обе версии с тегом и SHA-256. В тесте сравниваются поля version у сервера и versions у модели в обеих репликах. При смене версии веса не меняются.

```bash
V2=$(python3 -c 'import yaml; print(yaml.safe_load(open("check.yaml"))["rollout"]["image_v2"])')
kubectl -n "$NS" set image deployment/inference inference="$V2"
kubectl -n "$NS" rollout status deployment/inference
kubectl -n "$NS" exec deployment/inference -c inference -- python -c \
  'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8080/v2").read().decode())'
kubectl -n "$NS" rollout undo deployment/inference
kubectl -n "$NS" rollout status deployment/inference
kubectl -n "$NS" exec deployment/inference -c inference -- python -c \
  'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8080/v2").read().decode())'
```

Для очистки ручного стенда проверьте значение NS и удалите только выделенный для него namespace.

```bash
echo "$NS"
kubectl delete namespace "$NS"
```

## Структура проверки

[Сборка](.github/workflows/images.yml) публикует два образа с тегами, содержащими SHA коммита. Обновление digest в манифестах выполняется явно. [Интеграционная проверка](.github/workflows/kubernetes.yml) разворачивает зафиксированные версии в новом кластере и запускает [scripts/verify.py](scripts/verify.py). Лог сохраняется в артефакте k8s-verification.

Формат check.yaml определён по описанию ДЗ2. Файл лежит в корне и содержит транспорт, порт, пути к образцам и параметры трёх дополнительных сценариев. Официальная схема проверяющего скрипта курса пока не предоставлена.

Модель [balselman/flight-delay-forecasting](https://huggingface.co/balselman/flight-delay-forecasting), вариант plan, распространяется по [лицензии MIT](app/MODEL-LICENSE). Все примеры синтетические.
