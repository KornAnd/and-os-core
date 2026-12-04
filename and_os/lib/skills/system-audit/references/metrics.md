---
tags:
  - nero
  - skills
  - system
  - audit
  - метрики
---

# Метрики эффективности skill-системы

Референс для `system-audit` (Performance Audit). Источники данных: `and_os/lib/skills/telemetry.md` (routing-лог: одна строка на WORK/STRATEGIC-задачу — с 2026-11-14 конвейер метрик 1–4, 7, 8, 11 питается реальными данными) + архивы `and_os/var/telemetry_archive_YYYYMM.md`, decision-регистры (`and_os/lib/skills/decisions.md`, `Nero/profile/my/decision_log.md`), записи `and_os/var/knowledge_promotion.jsonl` (writer `and_os/bin/knowledge_promoter.py`, с 03.12 F-R), снимки `status-report` (Operational Snapshot).

**Канонический расчёт (с 03.12, F-R волна): `and_os/bin/skill_metrics.py`** — детерминированный компилятор всех 7 векторов по live-журналу + всем архивам (dedup, окна 7/14/30д, `--as-of` для воспроизводимых baseline, `--json`). Ad-hoc awk — только при отсутствии/сбое компилятора.

## Принцип измерения

Мерим только то, что **уже фиксируется** существующими артефактами или одной строкой в telemetry. Не создаём отчётности на каждый QUICK-запрос — это само по себе тратит токены. Если данных мало/нет — вывод помечается как `architectural`, а не статистический.

## 7 метрик

| # | Метрика | Формула | Источник | Цель |
|---|---------|---------|----------|------|
| 1 | **First-pass success** | задачи без rework ÷ все задачи | telemetry `rework=0` | ≥ 70% |
| 2 | **Routing accuracy** | задачи с верным primary ÷ все задачи | telemetry `route=ok` (manual/missed = ошибка маршрутизации) | ≥ 90% |
| 3 | **Context efficiency** | задачи с адекватным контекстом (min/work/compressed без перерасхода) ÷ задачи WORK+ | telemetry `ctx=min/work/compressed` | ≥ 80% |
| 4 | **Knowledge reuse rate** | задачи, решённые существующим знанием ÷ все задачи (только task-строки; авто-события и фасадные `sys.*`/`mcp.*` исключаются — классификация `skill_metrics.py`) | telemetry `result=reused` | ≥ 40% |
| 5 | **Knowledge promotion rate** | промотированные L2+ (записи лога в окне) ÷ значимые завершённые задачи (task-строки в окне) | записи `and_os/var/knowledge_promotion.jsonl` (writer `knowledge_promoter.py`, с 03.12; до этого — proxy, данные отсутствовали, F-R) | рост от 0 |
| 6 | **Decision reuse** | доля ACTIVE решений без повторного обсуждения (сигнал = supersedes-ссылка на id решения в поле «Supersedes / related» новой записи; n < 10 → вывод `architectural`) | `decisions.md` (системные) + `Nero/profile/my/decision_log.md` (личные), владелец — `memory` M4; маркер `D(+)` в строке | — |
| 7 | **Avg iterations** | Σ итераций ÷ число задач | telemetry `iter` | ≤ 1.5 (проверять по **медиане** и P95: среднее искажается эпиковым хвостом — измерено 24.11: mean 3.65 vs median 1.0 при 94/123 = 1 итерация) |
| 8 | **Context cost** | Σ загруженного контекста (фрагменты/токены) на задачу | telemetry `ctx` + фактическая загрузка | снижение |
| 9 | **Version drift** | скиллы, где `lifecycle`/`ttl`/`version`/`reviewed` не обновлены ÷ все скиллы | frontmatter SKILL.md при `system-audit` | ≈ 0 |
| 10 | **Duplicate rate** | дубли/пересечения скиллов и знаний, требующие REVIEW | registry + аудит | снижение |
| 11 | **Target Mix (Domain/System)** | доля прикладных задач (WORK + STRATEGIC) ÷ все задачи | telemetry `MODE=WORK/STRAT` | ≥ 60% |

## Формат строки telemetry

Одна строка на значимую задачу (WORK / STRATEGIC / SYSTEM, **НЕ QUICK**), добавляется после завершения:

```text
- YYYY-MM-DD | MODE | skill | тема/проект | route(ok|manual|missed) | ctx(min|work|full|compressed) | iter | rework(0|n) | result(new|reused) | K(+|-) | D(+|-) | kind(task|invoke)
```

Ровно 12 полей (контракт 29.11, зафиксирован логгером + `rules_probe` + strict-тестом 27.11); 11-полевые строки — pre-contract legacy (покрывается классификацией `skill_metrics.py`).

- `route=ok` — система автономно выбрала верный primary; `route=manual` — пользователь назвал или поправил скилл; `route=missed` — доменный скилл требовался, но не был загружен (recall-miss; F1, D-2026-11-24-01 — до этого значения канал фиксировал только загрузившееся, пропущенные recall были невидимы).
- **Pre-flight Recall (F3, D-2026-11-24-01):** обязателен для WORK/STRATEGIC (Rule #13, фаза Retrieval): `sys_cli find "<тема>" --limit 3` до первого решения/правки. Канал автологится строками `sys.find`; соответствие — качественно в system-audit (presence find-вызова до первой мутации сессии).

**Invoke-строки (автолог ядра, Audit R5, decision R1):** CLI-вызовы (`sys_cli`, closed-loop) пишутся тем же логгером с `kind=invoke` в 12-м поле. Это **не задачи** — они исключаются из метрик 1–4, 7 и 11 (считаются только строки задач: 12 полей, `kind=task`). `K(+)`/`D(+)` ставятся только при фактическом промоушене/фиксации решения; автолог пишет `-`. Логгер: `and_os/bin/telemetry_logger.py` (валидация enum, flock, vault_safe_write; legacy-значения `--result` нормализуются в invoke-строки). С 03.12 `auto_log_telemetry` передаёт `--kind invoke` явно (root-cause F-R: CLI-дефолт `task` делал авто-строки невидимыми для kind-фильтрации); фасадные `sys.*`/`mcp.*`-строки исключает оверлей `skill_metrics.py` и в legacy-поколениях.

- `ctx=min` — точечный контекст (<10 фрагментов / <5k токенов).
- `ctx=work` — рабочий контекст задачи (10–25 фрагментов / 5–20k токенов).
- `ctx=full` — тяжелый анализ (>25 фрагментов / >20k токенов).
- `ctx=compressed` — сжато скриптом (Think in Code) или context-compressor.
- `K(+)` — знание промотировано (`knowledge-promoter` сработал), `K(-)` — нет.
- `D(+)` — решение зафиксировано (`decision-log` сработал), `D(-)` — нет.

## Как читать

1. **Пустой/малый telemetry** → вывод `architectural`, не подменяй числами.
2. **Тренды важнее абсолютов** — сравнивай периоды (месяц к месяцу).
3. **Не штрафуй за K(-)/D(-)** — не каждая задача должна давать знание или решение; важен только тренд метрик #5 и #6.

---
[[and_os/lib/skills/CONTEXT|← Наверх]]