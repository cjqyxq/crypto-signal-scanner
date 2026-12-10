# Изменения относительно исходного сканера

Логика стратегий не менялась. Реальных ордеров в коде нет и не добавлялось.

1. `public_signals.py` (новый файл) и `settings.json` (новый файл): список активных моделей, фильтры (BTC 4H режим, минимальный стоп),
   размер позиции, дневной лимит убытка и лимит числа сигналов, формат сообщения Telegram.
2. `scanner.py`:
   - импорт `public_signals`, константа `PUBLIC_ACTIVE`;
   - в основной бумажный журнал регистрируются только модели из `PUBLIC_ACTIVE`;
   - запись в журналы top_trader и trap только для моделей из `PUBLIC_ACTIVE`;
   - переменная `contracts` инициализируется до запроса (нужна для минимального ордера BingX);
   - вместо `prepare_profit_signals(...)` и prepend `vwap_quote.alerts(...)` в Telegram уходит только результат `public_signals.prepare(...)`;
   - в `latest.json` добавлено поле `public_signals`.
3. `strategy_lab.py`: в `update()` регистрируются только кандидаты из списка активных моделей.
4. `profit_review_watchlist.json`: начальный пустой реестр `{"variants": {}}` (в исходнике его создавал предыдущий запуск; без него сканер падает при пустом состоянии).
5. `tests/test_scanner.py`: два теста про `claude_flag.py` помечены `skip` (модуля нет в проекте). Добавлен `tests/test_public_signals.py`.
6. `.github/workflows/skan.yml` (новый): запуск только `python scanner.py`, состояние в ветке `state`.


## Добавлено: лонг-модель
- `settings.json`: в `active_models` добавлена `BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H` (алиас создаётся `bull_long_regime.promote_all` в `scanner.py` — код не менялся, проверено повтором 6 реальных сигналов); `block_btc_4h_regimes` разделён на `_short` (TRANSITION/UNKNOWN) и `_long` (TRANSITION/UNKNOWN/DOWNTREND).
- `public_signals.py`: фильтр режима BTC выбирается по стороне сигнала; причина пропуска `BTC_4H_<РЕЖИМ>_<LONG|SHORT>`.
- `tests/test_public_signals.py`: тесты режимов и минимального стопа для лонга.

## Добавлено: адаптивные веса
- `public_signals.py`: учёт исходов отправленных (`state.public_signals.sent`) и «виртуальных» сигналов моделей на паузе (`virtual`), пересчёт весов раз в сутки UTC (`weights`), порядок отправки по весу, еженедельная сводка. Параметры — `settings.json → weighting`.
- `tests/test_public_signals.py`: тесты скользящей статистики, весов, паузы/восстановления, порядка отправки, дневного лимита и сводки.
