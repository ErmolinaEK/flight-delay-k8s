# ДЗ2 · проверка в Kubernetes

[Сборка образов](https://github.com/ErmolinaEK/flight-delay-k8s/actions/runs/49785189967) · [Первичное развёртывание](https://github.com/ErmolinaEK/flight-delay-k8s/actions/runs/49785420452) · [Полный прогон](https://github.com/ErmolinaEK/flight-delay-k8s/actions/runs/49785771701)

Проверка 16 декабря 2026 года выполнена в GitHub Actions на Linux amd64. Для полного прогона создан отдельный одноузловой кластер k3d 5.8.3 с Kubernetes v1.34.3+k3s1, local-path и Metrics Server. Проверка прав выполняется через kubectl auth can-i до создания временного namespace. Имена ресурсов в манифестах не зависят от namespace.

## Основные сценарии

| Критерий | Что проверялось | Наблюдение |
|---|---|---|
| Реплики и ресурсы | Deployment inference, версии, запросы и лимиты CPU и памяти | Две готовые реплики. Образ задан тегом и digest. На реплику запрошено 150m и 160 MiB, лимиты 1 CPU и 512 MiB |
| Сеть | Запрос из отдельного Pod по DNS и запрос через port-forward сервиса | Оба варианта вернули 0,09554335. Прошли также проверки OIP с 300 случайными и граничными запросами |
| Конфигурация | Два ключа из inference-config и смена имени с перезапуском | Метаданные сервера и модели изменились с flight-delay на flight-delay-test и обратно. Запрос по новому пути прошёл |
| Файлы модели | Job и PVC, права монтирования в обеих репликах, хэш и время модификации файла | В /proc/self/mountinfo найден флаг ro. У нового Pod тот же SHA-256 и mtime, у Job сохранились UID и время завершения |
| Пробы и восстановление | Удаление активного Pod и проверка состава Deployment | Готовы две реплики, новый UID отличается от удалённого. Обе вернули ожидаемую вероятность |

Успешная загрузка модели обязательна для готовности приложения. Входной файл проверяется по SHA-256 `13b9a1e865c12601c0ff7e4db2a8b4a628cde13d2f5b4766cc32f38a561419cf`.

## Дополнительные сценарии

### Обновление и откат

| Этап | GET /v2 → version | Метаданные модели → versions | Прогноз |
|---|---|---|---:|
| Начало | 1.0.0 | ["1"] | 0,09554335 |
| kubectl set image | 2.0.0 | ["2"] | 0,09554335 |
| kubectl rollout undo | 1.0.0 | ["1"] | 0,09554335 |

Обе версии используют один и тот же файл модели. Одинаковый прогноз ожидаем. После каждой операции проверены метаданные, ответ и смонтированный файл в обеих репликах.

### Redis

Один и тот же [запрос](../examples/redis.json) выполнен через Service и напрямую в каждой реплике. При изменении ключа flight:demo с 0,11 на 0,55 вероятность выросла с 9,55% до 15,52%, то есть на 5,97 процентного пункта. После теста начальное значение восстановлено. Пароль не записан в Git и не выводится в отчёте.

### Масштабирование по CPU

Отдельный Pod генерировал восемь параллельных потоков запросов через ClusterIP. Скрипт не меняет число реплик вручную. Он ждёт совпадения желаемого количества в Deployment, значения readyReplicas и фактического числа готовых Pod без метки удаления.

| Время UTC | Этап | Готовых Pod | CPU относительно запроса |
|---|---|---:|---:|
| 11:29:10 | До запуска нагрузки | 2 | — |
| 11:29:42 | Под нагрузкой | 3 | 627% |
| 11:31:19 | После снятия нагрузки | 2 | 1% |

Цель HPA равна 60% от CPU request 150m. Значение выше 100% допустимо, поскольку 150m меньше лимита в 1 CPU. В момент измерения две исходные реплики потребляли 973m и 910m. Третья реплика q8972 прочитала тот же файл и вернула 0,09554335. После снижения нагрузки в работе остались ljvl4 и rk8cc.

В строках kubectl get hpa колонка REPLICAS ещё показывала предыдущее значение на обоих переходах. Числа в таблице получены из проверок Deployment и отдельных готовых Pod. Ниже приведены фрагменты журнала с ответами каждой реплики.

## Результат и воспроизводимость

Все сценарии собственного проверочного скрипта прошли. После прогона временный кластер удалён. Проверка не подтверждает права пользователя в другом кластере и не заменяет проверяющий скрипт курса. Файл check.yaml составлен по предоставленному описанию.

[Код прогона](https://github.com/ErmolinaEK/flight-delay-k8s/tree/818acb7d64a93c642645b00d9018da88c59d977b) · [Журнал CI](https://github.com/ErmolinaEK/flight-delay-k8s/actions/runs/49785771701/job/153380290680) · [Артефакт проверки](https://github.com/ErmolinaEK/flight-delay-k8s/actions/runs/49785771701/artifacts/16992194331)

<details>
<summary>Выдержка из журнала GitHub Actions, время UTC</summary>

```text
11:27:48 namespace/flight-hw2-0aab1c47 created
11:28:11 Installed /models/flight.onnx 13b9a1e865c12601c0ff7e4db2a8b4a628cde13d2f5b4766cc32f38a561419cf
11:28:11 - inference-84ddfcdffb-c4mmf: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:12 - inference-84ddfcdffb-vrj7j: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:12 - PASS two ready replicas and read-only PVC
11:28:14 - PASS DNS http://inference.flight-hw2-0aab1c47.svc:8080/v2/models/flight-delay/infer
11:28:14 - Port-forward: flight-delay, server 1.0.0, model 1, p=0.09554335
11:28:16 - PASS OIP including 300 randomized/boundary requests
11:28:24 - inference-84ddfcdffb-mpgjc: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:24 - inference-84ddfcdffb-vrj7j: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:24 - PASS replacement pod, same model and completed Job
11:28:34 - Port-forward: flight-delay-test, server 1.0.0, model 1, p=0.09554335
11:28:35 - inference-54d479d7fc-j86mz: flight-delay-test v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:35 - inference-54d479d7fc-rqv8q: flight-delay-test v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:45 - Port-forward: flight-delay, server 1.0.0, model 1, p=0.09554335
11:28:46 - inference-7c59b95fff-8x98n: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:46 - inference-7c59b95fff-gc7z6: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:46 - PASS ConfigMap rename and restore
11:28:56 - Port-forward: flight-delay, server 2.0.0, model 2, p=0.09554335
11:28:57 - inference-57dc74dd75-cglmn: flight-delay v2, p=0.09554335, ro, mtime_ns=1797420480135973090
11:28:57 - inference-57dc74dd75-ckd9x: flight-delay v2, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:07 - Port-forward: flight-delay, server 1.0.0, model 1, p=0.09554335
11:29:08 - inference-7c59b95fff-ljvl4: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:08 - inference-7c59b95fff-rk8cc: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:08 - PASS rollout and undo 1 -> 2 -> 1
11:29:08 - Redis flight:demo=0.11 -> p=0.09554335
11:29:09 - inference-7c59b95fff-ljvl4: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:09 - inference-7c59b95fff-rk8cc: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:09 - Redis flight:demo=0.55 -> p=0.15523902
11:29:10 - inference-7c59b95fff-ljvl4: flight-delay v1, p=0.15523902, ro, mtime_ns=1797420480135973090
11:29:10 - inference-7c59b95fff-rk8cc: flight-delay v1, p=0.15523902, ro, mtime_ns=1797420480135973090
11:29:10 - PASS same request, two Redis values, both replicas
11:29:42 - Under load: inference   Deployment/inference   cpu: 627%/60%   2     3     2     114s
11:29:43 - inference-7c59b95fff-ljvl4: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:44 - inference-7c59b95fff-q8972: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:29:45 - inference-7c59b95fff-rk8cc: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:31:19 - After load: inference   Deployment/inference   cpu: 1%/60%   2     3     3     3m31s
11:31:20 - inference-7c59b95fff-ljvl4: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:31:20 - inference-7c59b95fff-rk8cc: flight-delay v1, p=0.09554335, ro, mtime_ns=1797420480135973090
11:31:20 - PASS HPA 2 -> 3 -> 2
11:31:20 - PASS all scenarios
```
</details>
