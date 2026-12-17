import json
import statistics as st
import sys
from collections import defaultdict
from typing import Any


def pick(value: Any, path: str) -> list[Any]:
    items = [value]
    for key in path.split("."):
        nxt = []
        for item in items:
            if key == "*" and isinstance(item, list):
                nxt.extend(item)
            elif isinstance(item, dict) and key in item:
                nxt.append(item[key])
            elif key == "#" and isinstance(item, (list, str)):
                nxt.append(len(item))
        items = nxt
    return items


def signature(r: dict) -> str:
    if r["value"] is None:
        return "ошибка"
    if not r["compare"]:
        return "без полей сравнения"
    return " · ".join(f"{p}={','.join(map(str, pick(r['value'], p)))}" for p in r["compare"])


def fmt(xs: list[float | None], digits: int = 1) -> str:
    xs = [x for x in xs if x is not None]
    if not xs:
        return "—"
    sd = st.pstdev(xs) if len(xs) > 1 else 0
    return f"{st.mean(xs):.{digits}f} ± {sd:.{digits}f}"


def total(rs: list[dict], key: str, digits: int = 1) -> str:
    xs = [r.get(key) for r in rs]
    return "—" if not xs or any(x is None for x in xs) else f"{sum(xs):.{digits}f}"


def main(path: str) -> None:
    rows = json.load(open(path))
    groups = defaultdict(list)
    for r in rows:
        groups[(r["test"], r["stack"])].append(r)
    print("| Тест | Стек | Успех | По схеме | Время, с | LLM, с | Вне LLM, с | Токены вход | Токены выход | Разных ответов | Ответы |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for (name, stack), rs in groups.items():
        ok = sum(r["code"] == 200 for r in rs)
        checked = [r["schema_ok"] for r in rs if r["schema_ok"] is not None]
        sigs = [signature(r) for r in rs]
        outside = [r["wall_s"] - r["llm_s"] if r.get("llm_s") is not None else None for r in rs]
        print(f"| {name} | {stack} | {ok}/{len(rs)} | {f'{sum(checked)}/{len(checked)}' if checked else '—'} "
              f"| {fmt([r['wall_s'] for r in rs])} | {fmt([r.get('llm_s') for r in rs])} | {fmt(outside, 2)} "
              f"| {fmt([r.get('tokens_in') for r in rs], 0)} | {fmt([r.get('tokens_out') for r in rs], 0)} "
              f"| {len(set(sigs))} из {len(rs)} | {'; '.join(dict.fromkeys(sigs))[:300]} |")
    print()
    common = {r["test"] for r in rows if r["stack"] == "original"} & {r["test"] for r in rows if r["stack"] == "platform"}
    only = sorted({r["test"] for r in rows} - common)
    print("Итог по тестам, которые прогнаны на обоих стеках" + (f" (без {', '.join(only)})" if only else "") + ":")
    print()
    print("| Стек | Успех | По схеме | Время, с | LLM, с | Токены вход | Токены выход |")
    print("|---|---|---|---|---|---|---|")
    for stack in ("original", "platform"):
        rs = [r for r in rows if r["stack"] == stack and (r["test"] in common or not common)]
        if rs:
            checked = [r["schema_ok"] for r in rs if r["schema_ok"] is not None]
            print(f"| {stack} | {sum(r['code'] == 200 for r in rs)}/{len(rs)} | {f'{sum(checked)}/{len(checked)}' if checked else '—'} "
                  f"| {total(rs, 'wall_s')} | {total(rs, 'llm_s')} | {total(rs, 'tokens_in', 0)} | {total(rs, 'tokens_out', 0)} |")
    pairs = []
    for r in rows:
        if r["stack"] != "platform" or r.get("llm_s") in (None, 0):
            continue
        twin = next((o for o in rows if o["stack"] == "original" and o["test"] == r["test"] and o["rep"] == r["rep"]), None)
        if twin and twin.get("llm_s"):
            pairs.append(r["llm_s"] - twin["llm_s"])
    if len(pairs) > 2:
        mean, sd = st.mean(pairs), st.stdev(pairs)
        t = mean / (sd / len(pairs) ** 0.5) if sd else float("inf")
        print(f"\nПары с вызовом модели: {len(pairs)}, платформа быстрее в {sum(p < 0 for p in pairs)}, "
              f"разница LLM {mean:+.2f} ± {sd:.2f} с, t = {t:.2f} (|t| < 2 — шум)")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: bench_report.py <bench.json>")
    main(sys.argv[1])
