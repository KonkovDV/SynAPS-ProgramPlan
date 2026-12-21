# Безопасность

[English version](SECURITY.en.md)

## <a id="supported-versions"></a>Поддерживаемые версии

| Версия | Поддерживается |
| --- | --- |
| 0.1.x | да |

## <a id="reporting-a-vulnerability"></a>Как сообщить об уязвимости

Сообщите через закрытый security advisory на GitHub:
https://github.com/KonkovDV/SynAPS-ProgramPlan/security/advisories/new

Пожалуйста, не открывайте публичный issue об уязвимости.

## <a id="data"></a>Данные

В репозитории только синтетические программы и открытые экземпляры PSPLIB. Не
коммитьте и не прикладывайте к issue и pull request реальные планы предприятий,
названия изделий, фамилии и сведения ограниченного доступа. Пример ошибки
сначала обезличьте у себя:
`python scripts/anonymize_program.py program.json --shift-days 100 --out anonymized.json`
заменяет имена кодами и сдвигает все даты.

## <a id="network"></a>Сеть

Расчёт, проверка, отчёт и рабочее место не обращаются во внешнюю сеть, отчёт
открывается без интернета. Исключение одно: команда `ask` (языковая записка).
Она выключена, пока не заданы `SYNAPS_PROGRAMPLAN_YANDEX_API_KEY` и
`SYNAPS_PROGRAMPLAN_YANDEX_FOLDER`; с ними факты принятого плана уходят в
Yandex Cloud AI Studio. В закрытом контуре эти переменные не задают. Файлы MPP
читаются локально через MPXJ.

Подробнее — [безопасность и данные](docs/security-and-data.md) и
[модель угроз](docs/threat-model.md).

## <a id="supply-chain"></a>Цепочка поставки

Версии зависимостей зафиксированы: `requirements.lock` и
`requirements-hashed.txt` с хешами SHA-256, установщик — `requirements-pip.txt`;
перечень компонентов — `sbom.cdx.json`. При каждом изменении `main` и раз в
неделю `pip-audit` проверяет зависимости по базам уязвимостей, gitleaks — всю
историю git на секреты с исключениями из `.gitleaks.toml`
(`.github/workflows/security.yml`), CodeQL — код и сценарии CI
(`.github/workflows/codeql.yml`). Pull request, который добавляет зависимость с
известной уязвимостью высокой степени или под лицензией GPL-3.0 и AGPL-3.0,
останавливает `.github/workflows/dependency-review.yml`. Действия CI закреплены
по SHA коммита, Dependabot обновляет их раз в неделю. CI собирает набор колёс,
сверяет его хеши с `requirements-hashed.txt` и проверяет образ контейнера без
сети.
