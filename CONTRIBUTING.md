# Участие в разработке

[English version](CONTRIBUTING.en.md)

## <a id="setup"></a>Установка

```bash
python -m pip install -e ".[dev,mpp]"   # mpp — чтение MPP через MPXJ, нужна Java 17+
```

## <a id="before-a-pull-request"></a>Перед отправкой pull request

```bash
python -m pytest tests -q
python scripts/build_evidence.py --check
python scripts/lint_claims.py
ruff check src tests scripts && ruff format --check src tests scripts
mypy src
```

## <a id="conventions"></a>Соглашения

* Каждый план проходит независимую проверку до того, как попадёт в отчёт,
  экспорт или журнал. Новую возможность планировщика тестируют через эту
  проверку, а не через внутренний учёт решателя.
* Вердикт честный. `OPTIMAL` и `INFEASIBLE` ставятся только по доказательству
  решателя; невыполнимый срок объясняется свидетелем — набором требований,
  которые вместе выполнить нельзя.
* Импорт ничего не теряет молча. Округление, приближение или пропуск
  записываются в отчёт импорта с кодом, и `--strict` на них останавливается.
* Числа в документах берутся из скриптов. `evidence.json` пишет
  `scripts/build_evidence.py`; запрещённые формулировки из `BANNED_CLAIMS.txt`
  ловит `scripts/lint_claims.py`, допустимые утверждения собраны в
  `CLAIMS_REGISTRY.md`. Вместо правки числа перезапустите скрипт.
* Ошибка входных данных — это код. Командная строка печатает одну строку в
  stderr и завершается с кодом 2.
* Никаких реальных данных предприятий: только синтетические программы и PSPLIB.
* Изменения, заметные пользователю, записываются в `CHANGELOG.md`.
