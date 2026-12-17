import argparse
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

type Item = tuple[str, str]

VALUE: Item = ("value", "")
ERROR: Item = ("error", "")
BLANK = "не заполнено"
MASK = "<секрет скрыт>"
PREVIEW = 160
WINDOW = 15
TAIL_LINES = 30
DEFAULT_HTTP_MS = 10_000
DEFAULT_RUN_MS = 30_000
DEFAULT_JOB_MS = 600_000

EXITS = {
    "input": ["success"],
    "validator": ["passed", "failed", "partial"],
    "context": ["success"],
    "llm": ["success", "error"],
    "condition": ["else"],
    "http": ["success", "error"],
    "script": ["error"],
    "output": [],
    "transfer": [],
    "empty": [],
}

TEMPLATE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
TEMPLATE_PATH = re.compile(r"context\.(input|vars|data|error)\b(?:\.([\w-]+))?")
TEMPLATE_VALUE = re.compile(r"\s*value\b")

JS_NOISE = re.compile(
    r"""//[^\n]*|/\*.*?\*/|'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\]|\\.)*`""", re.DOTALL
)
JS_INSERT = re.compile(r"\$\{([^}]*)\}")
JS_PATH = re.compile(
    r"""\bcontext\??\.(input|vars|data|error)\b(?:\??\.([\w$]+)|(?:\?\.)?\[["']([^"']+)["']\])?"""
)
JS_SOURCE = r"\s*=\s*context(?:\??\.(input|vars|data))?(?![\w.$?\[])"
JS_PICK = re.compile(r"\{([^{}]*)\}" + JS_SOURCE)
JS_ANY_PICK = re.compile(r"\}" + JS_SOURCE)
JS_WHOLE = re.compile(r"(?<![\w.$])context\b(?!\s*\??\.\s*(?:input|vars|data|error)\b)")
JS_VALUE = re.compile(r"(?<![\w.$])value\b")
JS_OWN_VALUE = re.compile(
    r"\b(?:const|let|var)\s+(?:value\b|[{\[][^}\]]*\bvalue\b(?!\s*:))|\bvalue\s*=>"
)
JS_PARAMS = re.compile(r"(\w*)\s*\([^()]*\bvalue\b[^()]*\)\s*(?:=>|\{)")
JS_EXIT = re.compile(r"\bexit\.([\w$]+)\s*\(")

SECRET = r"(?:authorization|cookie|token|secret|passw(?:or)?d|api[_-]?key)"
SECRET_NAME = re.compile(rf"{SECRET}$|^{SECRET}", re.IGNORECASE)
SECRET_TEXT = [
    (re.compile(r"\b(Bearer|Basic)\s+[\w.+/=~-]{8,}", re.IGNORECASE), rf"\1 {MASK}"),
    (re.compile(r"\b(?:sk|pk|ghp|gho|glpat|xox[a-z])[-_][\w-]{12,}"), MASK),
    (re.compile(r"(://[^/\s:@{}]+:)[^/\s@{}]+(?=@)"), rf"\1{MASK}"),
    (re.compile(rf"([?&][\w-]*{SECRET}=)[^&\s{{}}\"']+", re.IGNORECASE), rf"\1{MASK}"),
    (
        re.compile(rf"({SECRET}[\w-]*[\"']?\s*[:=]\s*[\"'])[^\"'\s{{}}]{{12,}}", re.IGNORECASE),
        rf"\1{MASK}",
    ),
]


def hide(value: Any, *, secret: bool = False) -> Any:
    if isinstance(value, str):
        if secret and value and not TEMPLATE.search(value):
            return MASK
        for pattern, replacement in SECRET_TEXT:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, list):
        return [hide(item, secret=secret) for item in value]
    if isinstance(value, dict):
        named = bool(SECRET_NAME.search(str(value.get("name") or "")))
        return {
            key: hide(item, secret=bool(SECRET_NAME.search(key)) or (named and key == "value"))
            for key, item in value.items()
        }
    return value


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return []


def short(value: Any, limit: int = PREVIEW) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[:limit]}… [{len(text)} симв.]"


def load(path: str) -> dict[str, Any]:
    raw = sys.stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8")
    data = json.loads(raw)
    if isinstance(data, list):
        data = json.loads(next(item["text"] for item in data if item.get("type") == "text"))
    if "document" not in data:
        sys.exit("В файле нет document: нужен ответ get_scheme")
    data["document"] = hide(data["document"])
    for frame in data["document"]["frames"]:
        frame["params"] = frame.get("params") or {}
        frame["type"] = frame.get("type") or "empty"
        frame["name"] = frame.get("name") or BLANK
    return data


def readable_js(code: str) -> str:
    def keep(found: re.Match[str]) -> str:
        text = found.group()
        if text[0] == "`":
            return " ".join(JS_INSERT.findall(text))
        if text[0] in "'\"" and code[: found.start()].endswith("["):
            return text
        return "" if text[0] == "/" else '""'

    return JS_NOISE.sub(keep, code)


def mentions(pattern: re.Pattern[str], code: str) -> int:
    return sum(
        not (
            code[: found.start()].rstrip().endswith(("{", ","))
            and code[found.end() :].lstrip().startswith(":")
        )
        for found in pattern.finditer(code)
    )


def reads_js_value(code: str, *, after_script: bool) -> bool:
    if not mentions(JS_VALUE, code):
        return False
    params = any(name not in {"if", "while", "switch"} for name in JS_PARAMS.findall(code))
    return after_script or not (params or JS_OWN_VALUE.search(code))


class Scheme:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.params = data["document"].get("params") or {}
        self.frames = {frame["id"]: frame for frame in data["document"]["frames"]}
        self.next = {
            frame_id: {
                name: link["to"]
                for name, link in (frame.get("next") or {}).items()
                if link and link.get("to") in self.frames
            }
            for frame_id, frame in self.frames.items()
        }
        self.into: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for source, exits in self.next.items():
            for name, target in exits.items():
                self.into[target].append((source, name))
        self.js = {
            frame_id: readable_js(self.code(frame_id))
            for frame_id, frame in self.frames.items()
            if frame["type"] == "script"
        }
        self.partial_reads: set[str] = set()
        self.order, self.cyclic = self._order()
        self.windows = {frame_id: self._windows(frame_id) for frame_id in self.js}

    def title(self, frame_id: str) -> str:
        return f"«{self.frames[frame_id]['name']}» ({frame_id})"

    def code(self, frame_id: str) -> str:
        return self.frames[frame_id]["params"].get("code") or ""

    def _order(self) -> tuple[list[str], bool]:
        entry = self.params.get("entry")
        seen: set[str] = set()
        stack = [entry] if entry in self.frames else []
        while stack:
            frame_id = stack.pop()
            if frame_id not in seen:
                seen.add(frame_id)
                stack += self.next[frame_id].values()
        waiting = {
            frame_id: sum(source in seen for source, _ in self.into[frame_id])
            for frame_id in self.frames
            if frame_id in seen
        }
        ready = [frame_id for frame_id, count in waiting.items() if count == 0]
        order: list[str] = []
        while ready:
            frame_id = ready.pop(0)
            order.append(frame_id)
            for target in self.next[frame_id].values():
                waiting[target] -= 1
                if waiting[target] == 0:
                    ready.append(target)
        return order, len(order) != len(seen)

    def _windows(self, frame_id: str) -> set[tuple[str, ...]]:
        lines = [line for line in self.code(frame_id).splitlines() if line.strip()]
        return {tuple(lines[i : i + WINDOW]) for i in range(len(lines) - WINDOW + 1)}

    def folded_code(self, frame_id: str) -> tuple[str, int]:
        lines = self.code(frame_id).splitlines()
        filled = [i for i, line in enumerate(lines) if line.strip()]
        twins: list[set[str]] = [set() for _ in filled]
        for start in range(len(filled) - WINDOW + 1):
            window = tuple(lines[i] for i in filled[start : start + WINDOW])
            owners = {
                other
                for other, seen in self.windows.items()
                if other != frame_id and window in seen
            }
            for position in range(start, start + WINDOW):
                twins[position] |= owners
        foldable = len(filled) - TAIL_LINES
        result: list[str] = []
        hidden = position = printed = 0
        while position < len(filled):
            end, common = position, twins[position]
            while end < foldable and common & twins[end]:
                common = common & twins[end]
                end += 1
            if end - position >= WINDOW:
                result += lines[printed : filled[position]]
                count = filled[end - 1] - filled[position] + 1
                result.append(
                    f"/* … {count} строк, таких же, как в: {', '.join(sorted(common))} … */"
                )
                hidden += count
                printed = filled[end - 1] + 1
                position = end
            else:
                position += 1
        return "\n".join([*result, *lines[printed:]]), hidden

    def exits(self, frame_id: str) -> dict[str, str | None]:
        frame = self.frames[frame_id]
        names = list(EXITS.get(frame["type"], []))
        if frame["type"] == "condition":
            branches = frame["params"].get("branches") or []
            names = [str(branch.get("id") or BLANK) for branch in branches] + names
        if frame["type"] == "script":
            names = list(dict.fromkeys(JS_EXIT.findall(self.js[frame_id]))) + names
        linked = self.next[frame_id]
        return {name: linked.get(name) for name in dict.fromkeys([*names, *linked])}

    def reads(self, frame_id: str, *, guarded: bool = True) -> set[Item]:
        frame = self.frames[frame_id]
        params, kind = frame["params"], frame["type"]
        if kind == "script":
            return self._script_reads(frame_id)
        if kind == "context":
            found: set[Item] = set()
            written: set[Item] = set()
            for row in params.get("values") or []:
                found |= self._in_templates(row.get("value")) - written
                written.add(self._row_target(row))
            return found
        if kind == "condition":
            return self._in_paths(
                [
                    path
                    for branch in params.get("branches") or []
                    for rule in branch.get("rules") or []
                    if guarded or rule.get("op") not in {"empty", "not_empty"}
                    for path in (rule.get("left"), (rule.get("right") or {}).get("path"))
                    if path
                ]
            )
        if kind == "http":
            body = sent_body(params)
            files = [
                part.get("value") or ""
                for part in (body if isinstance(body, list) else [])
                if part.get("kind") == "file"
            ]
            return self._in_templates([params.get("url"), params.get("headers"), body]) | (
                self._in_paths(files)
            )
        return self._in_templates(params)

    def _script_reads(self, frame_id: str) -> set[Item]:
        code = self.js[frame_id]
        found = {(shelf, name or key) for shelf, name, key in JS_PATH.findall(code)}
        picks = JS_PICK.findall(code)
        for names, shelf in picks:
            for part in names.split(","):
                name = re.split(r"[:=]", part, maxsplit=1)[0].strip()
                if name and not name.startswith("..."):
                    found.add((shelf, name) if shelf else (name, ""))
        whole = mentions(JS_WHOLE, code) > sum(not shelf for _, shelf in picks)
        nested = len(JS_ANY_PICK.findall(code)) > len(picks)
        aliases = {("vars", ""), ("data", "")} & found
        flat = {(shelf, "") for _, shelf in picks if shelf}
        if whole or nested or aliases - flat:
            self.partial_reads.add(frame_id)
        found -= {("vars", ""), ("data", "")}
        after_script = any(
            self.frames[source]["type"] == "script" and name != "error"
            for source, name in self.into[frame_id]
        )
        if reads_js_value(code, after_script=after_script):
            found.add(VALUE)
        return found

    @staticmethod
    def _in_paths(paths: list[str]) -> set[Item]:
        found = {item for path in paths for item in TEMPLATE_PATH.findall(path)}
        if any(TEMPLATE_VALUE.match(path) for path in paths):
            found.add(VALUE)
        return found

    def _in_templates(self, value: Any) -> set[Item]:
        return self._in_paths([path for text in strings(value) for path in TEMPLATE.findall(text)])

    @staticmethod
    def _row_target(row: dict[str, Any]) -> Item:
        return (
            "data" if row.get("keep") == "conversation" else "vars",
            row.get("name") or BLANK,
        )

    def writes(self, frame_id: str) -> set[Item]:
        frame = self.frames[frame_id]
        if frame["type"] == "context":
            return {self._row_target(row) for row in frame["params"].get("values") or []}
        saved = frame["params"].get("saveAs")
        return {("vars", saved)} if saved else set()

    def after(self, source: str, exit_name: str, known: set[Item]) -> set[Item]:
        left = known - {VALUE}
        if exit_name == "error":
            return left | {ERROR}
        left |= self.writes(source)
        return left | {VALUE} if self.frames[source]["type"] == "script" else left

    def flow(self) -> tuple[dict[str, set[Item]], dict[str, set[Item]]]:
        always: dict[str, set[Item]] = {}
        sometimes: dict[str, set[Item]] = {}
        for frame_id in self.order:
            sources = [(item, name) for item, name in self.into[frame_id] if item in always]
            incoming = [self.after(item, name, always[item]) for item, name in sources]
            possible = [self.after(item, name, sometimes[item]) for item, name in sources]
            always[frame_id] = set.intersection(*incoming) if incoming else set()
            sometimes[frame_id] = set().union(*possible)
        return always, sometimes

    def longest_wait(self) -> tuple[int, list[str], bool]:
        best: dict[str, tuple[int, list[str], bool]] = {}
        for frame_id in reversed(self.order):
            frame = self.frames[frame_id]
            own, endless = 0, False
            if frame["type"] == "http":
                own = frame["params"].get("timeoutMs") or DEFAULT_HTTP_MS
            elif frame["type"] == "llm":
                own = frame["params"].get("timeoutMs") or 0
                endless = own == 0
            rest = max(
                (best[item] for item in self.next[frame_id].values() if item in best),
                default=(0, [], False),
            )
            path = [frame_id, *rest[1]] if own or endless else rest[1]
            best[frame_id] = (own + rest[0], path, endless or rest[2])
        return best.get(self.params.get("entry"), (0, [], False))


def sent_body(params: dict[str, Any]) -> Any:
    body = params.get("body") or {}
    if params.get("method") == "GET":
        return None
    return {"json": body.get("json"), "multipart": body.get("parts") or []}.get(body.get("mode"))


def label(item: Item) -> str:
    shelf, name = item
    if item == VALUE:
        return "value"
    return f"context.{shelf}.{name}" if name else f"context.{shelf}"


def describe_rule(rule: dict[str, Any]) -> str:
    left, op = rule.get("left") or BLANK, rule.get("op") or BLANK
    if op in {"empty", "not_empty"}:
        return f"{left} {op}"
    right = rule.get("right") or {}
    return f"{left} {op} {right.get('path') or json.dumps(right.get('value'), ensure_ascii=False)}"


def describe_llm(scheme: Scheme, frame: dict[str, Any]) -> list[str]:
    params = frame["params"]
    system = params.get("system") or ""
    twin = next(
        (
            other
            for other in scheme.frames
            if system
            and scheme.frames[other]["type"] == "llm"
            and scheme.frames[other]["params"].get("system") == system
        ),
        frame["id"],
    )
    schema = params.get("schema") or {}
    fields = ", ".join(schema.get("properties") or {})
    names = ("model", "thinking", "temperature", "maxTokens", "timeoutMs")
    settings = {name: params[name] for name in names if params.get(name) is not None}
    answer = f"объект с {fields}" if fields else "по схеме" if schema else "текст"
    return [
        f"настройки: {short(settings)}",
        f"system: {short(system or 'нет') if twin == frame['id'] else f'такой же, как у {twin}'}",
        f"prompt: {short(params.get('prompt') or BLANK)}",
        f"ответ: {answer}",
    ]


def describe(scheme: Scheme, frame: dict[str, Any]) -> list[str]:
    params, kind = frame["params"], frame["type"]
    match kind:
        case "input":
            fields = [
                f"{field.get('name') or BLANK}: {field.get('type') or BLANK}"
                f"{'' if field.get('required', True) else '?'}"
                for field in params.get("fields") or []
            ]
            number = params.get("conversationField")
            return [
                f"поля: {', '.join(fields) or 'нет'}",
                f"номер разговора: {number or 'поле не выбрано'}",
            ]
        case "context":
            return [
                f"{'.'.join(scheme._row_target(row))}"
                f"{' (если пусто)' if row.get('ifEmpty') else ''} = {short(row.get('value'))}"
                for row in params.get("values") or []
            ]
        case "llm":
            return describe_llm(scheme, frame)
        case "condition":
            return [
                f"{branch.get('id') or BLANK}: "
                + (" ИЛИ " if branch.get("match") == "any" else " И ").join(
                    describe_rule(rule) for rule in branch.get("rules") or []
                )
                for branch in params.get("branches") or []
            ]
        case "http":
            lines = [f"{params.get('method') or BLANK} {params.get('url') or BLANK}"]
            if params.get("headers"):
                lines.append(f"заголовки: {', '.join(params['headers'])}")
            if body := sent_body(params):
                lines.append(f"тело: {short(body, 400)}")
            return [*lines, f"срок: {params.get('timeoutMs') or DEFAULT_HTTP_MS} мс"]
        case "script":
            total = len(scheme.code(frame["id"]).splitlines())
            hidden = scheme.folded_code(frame["id"])[1]
            return [
                f"код: {total} строк{f', из них {hidden} повторяют другие Script' if hidden else ''}"
            ]
        case "output":
            lines = [f"код {params.get('code', 200)}, тело: {short(params.get('body'), 400)}"]
            key = params.get("routingKey")
            return [*lines, f"ключ RabbitMQ: {key}"] if key else lines
        case "empty":
            return ["пустой фрейм, тип не выбран: схему с ним не запустить"]
        case _:
            return [f"{key}: {short(value)}" for key, value in params.items()]


def missing(
    scheme: Scheme,
    frame_id: str,
    always: dict[str, set[Item]],
    sometimes: dict[str, set[Item]],
) -> Iterator[tuple[Item, bool, list[str]]]:
    for item in sorted(scheme.reads(frame_id, guarded=False)):
        shelf, name = item
        key = ERROR if shelf == "error" else item
        if shelf == "input" or (shelf in {"vars", "data"} and not name) or key in always[frame_id]:
            continue
        origins = [
            f"{source}/{exit_name}"
            for source, exit_name in scheme.into[frame_id]
            if source in always and key not in scheme.after(source, exit_name, always[source])
        ]
        yield item, key in sometimes[frame_id], origins


def data_risks(scheme: Scheme) -> Iterator[str]:
    always, sometimes = scheme.flow()
    declared = {
        field.get("name")
        for frame in scheme.frames.values()
        if frame["type"] == "input"
        for field in frame["params"].get("fields") or []
    }
    for frame_id in scheme.order:
        kind, title = scheme.frames[frame_id]["type"], scheme.title(frame_id)
        gaps = list(missing(scheme, frame_id, always, sometimes))
        if kind == "script" and gaps:
            names = ", ".join(label(item) for item, _, _ in gaps)
            yield f"{title}: на части путей нет {names}; смотри, учитывает ли это код"
        elif gaps:
            effect = "там будет null" if kind == "condition" else "фрейм упадёт с template_failed"
            for item, possible, origins in gaps:
                state = "есть не на всех путях" if possible else "никто до него не пишет"
                if item == VALUE:
                    state = "value живёт один шаг после Script"
                memory = ", если этого нет в памяти разговора" if item[0] == "data" else ""
                yield (
                    f"{title} читает {label(item)}: {state}, нет при входе из "
                    f"{', '.join(origins)}; {effect}{memory}"
                )
        unknown = sorted(
            name
            for shelf, name in scheme.reads(frame_id)
            if shelf == "input" and name and name not in declared
        )
        if unknown:
            yield f"{title} читает поля, которых нет в Input: {', '.join(unknown)}"
        if frame_id in scheme.partial_reads:
            yield f"{title}: код берёт context целиком, список чтений неполный, проверь по коду"


def risks(scheme: Scheme) -> Iterator[str]:
    if scheme.cyclic:
        yield "В схеме есть цикл: платформа её не запустит, проверки данных и сроков неполные"
    yield from data_risks(scheme)
    for frame_id in scheme.order:
        frame = scheme.frames[frame_id]
        if frame["type"] == "llm" and not frame["params"].get("timeoutMs"):
            yield f"{scheme.title(frame_id)}: у LLM нет timeoutMs, модель может съесть весь срок"
    total, path, endless = scheme.longest_wait()
    limits = {
        "обычного запуска": scheme.params.get("timeoutMs") or DEFAULT_RUN_MS,
        "фонового запуска": scheme.params.get("jobTimeoutMs") or DEFAULT_JOB_MS,
    }
    over = [f"{name} {limit} мс" for name, limit in limits.items() if total > limit]
    if over:
        yield (
            f"В худшем случае ожидание LLM и HTTP {'не меньше ' if endless else ''}{total} мс, "
            f"а срок {' и '.join(over)}: {' → '.join(path)}"
        )
    lost = [scheme.title(item) for item in scheme.frames if item not in scheme.order]
    if lost and not scheme.cyclic:
        yield f"До этих фреймов нельзя дойти от Input: {', '.join(lost)}"


def header(scheme: Scheme) -> list[str]:
    data, params = scheme.data, scheme.params
    versions = data.get("versions") or []
    names = ", ".join(str(item["version"]) for item in versions)
    active = next((item["version"] for item in versions if item.get("is_active")), None)
    state = "черновик" if data.get("source") == "draft" else "опубликованная версия"
    limits = f"срок {params.get('timeoutMs')} мс, в фоне {params.get('jobTimeoutMs')} мс"
    lines = [
        f"# {data.get('name')} — {data.get('type')}, версия {data.get('version')}, {state}",
        f"scheme_id {data.get('scheme_id')}, tag_id {data.get('tag_id')}",
        f"версии: {names}; активная: {active or 'нет'}",
        f"{limits}, maxSteps {params.get('maxSteps')}, фреймов {len(scheme.frames)}",
    ]
    for key, title in (("issues", "Ошибка"), ("warnings", "Предупреждение")):
        for item in data.get(key) or []:
            frame_id = item.get("frame_id")
            where = scheme.title(frame_id) if frame_id in scheme.frames else "схема"
            lines.append(f"{title} платформы: {where}, {item.get('field')} — {item.get('message')}")
    unknown = sorted({frame["type"] for frame in scheme.frames.values()} - EXITS.keys())
    if unknown:
        lines.append(f"Незнакомые типы фреймов: {', '.join(unknown)} — смотри get_frame_types")
    return lines


def outline(scheme: Scheme) -> str:
    lines = [*header(scheme), "\n## Фреймы: каждый идёт после всех, кто в него ведёт"]
    rest = [item for item in scheme.frames if item not in scheme.order]
    for frame_id in [*scheme.order, *rest]:
        frame = scheme.frames[frame_id]
        lines.append(f"\n### {scheme.title(frame_id)} — {frame['type']}")
        lines += [f"- {line}" for line in describe(scheme, frame)]
        for title, items in (
            ("читает", scheme.reads(frame_id)),
            ("пишет", scheme.writes(frame_id)),
        ):
            if items:
                lines.append(f"- {title}: {', '.join(sorted(label(item) for item in items))}")
        exits = [f"{name} → {to or 'никуда'}" for name, to in scheme.exits(frame_id).items()]
        if exits:
            lines.append(f"- выходы: {'; '.join(exits)}")
    lines.append("\n## Что проверить")
    lines += [f"- {item}" for item in risks(scheme)] or [
        "- автоматические проверки ничего не нашли"
    ]
    return "\n".join(lines)


def frame_text(scheme: Scheme, frame_id: str, *, full: bool) -> str:
    if frame_id not in scheme.frames:
        sys.exit(f"Фрейма {frame_id} нет. Есть: {', '.join(scheme.frames)}")
    frame = scheme.frames[frame_id]
    lines = [f"### {scheme.title(frame_id)} — {frame['type']}"]
    for key, value in frame["params"].items():
        if key == "code" and frame["type"] == "script" and not full:
            value = scheme.folded_code(frame_id)[0]
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
        lines.append(f"\n[{key}]\n{text}")
    return "\n".join(lines)


def difference(scheme: Scheme, other: Scheme) -> str:
    lines = [f"# {scheme.data.get('version')} {scheme.data.get('source')}: чем отличается"]
    for title, left, right in (("есть только здесь", scheme, other), ("здесь нет", other, scheme)):
        only = [left.title(item) for item in left.frames if item not in right.frames]
        if only:
            lines.append(f"- {title}: {', '.join(only)}")
    if scheme.params != other.params:
        lines.append(f"- настройки: {short(other.params)} → {short(scheme.params)}")
    for frame_id in scheme.frames:
        if frame_id not in other.frames:
            continue
        now, was = scheme.frames[frame_id], other.frames[frame_id]
        changed = [
            key
            for key in sorted(now["params"].keys() | was["params"].keys())
            if now["params"].get(key) != was["params"].get(key)
        ]
        changed += ["связи"] if scheme.next[frame_id] != other.next[frame_id] else []
        changed += ["тип"] if now["type"] != was["type"] else []
        if changed:
            lines.append(f"- {scheme.title(frame_id)}: другие {', '.join(changed)}")
    return "\n".join(lines if len(lines) > 1 else [*lines, "- ничем"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("file", help="ответ get_scheme, сохранённый в файл; - для stdin")
    parser.add_argument("--frame", nargs="+", metavar="ID", help="показать фреймы целиком")
    parser.add_argument("--full", action="store_true", help="с --frame: не сворачивать общий код")
    parser.add_argument("--compare", metavar="FILE", help="чем схема отличается от этой версии")
    args = parser.parse_args()
    if args.full and not args.frame:
        parser.error("--full работает только вместе с --frame")
    scheme = Scheme(load(args.file))
    if args.compare:
        print(difference(scheme, Scheme(load(args.compare))))
    elif args.frame:
        print("\n\n".join(frame_text(scheme, item, full=args.full) for item in args.frame))
    else:
        print(outline(scheme))


if __name__ == "__main__":
    main()
