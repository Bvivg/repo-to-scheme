import json
import re
from pathlib import Path
from typing import Any


SCHEMA_KEYS = {"$ref", "$id", "$schema", "$defs", "$anchor", "$comment", "$dynamicRef", "$dynamicAnchor", "$vocabulary"}


class SpecError(Exception):
    pass


def load(path: Path) -> dict:
    spec = json.loads(path.read_text())
    repo = Path(spec.get("repo", ".")).expanduser()
    spec["repo"] = str(repo if repo.is_absolute() else (path.parent / repo).resolve())
    return spec


def _file(repo: Path, rel: str) -> Path:
    path = (repo / rel).resolve()
    if not path.is_file():
        raise SpecError(f"нет файла {path}")
    return path


def _pointer(value: Any, pointer: str, where: str) -> Any:
    if not pointer:
        return value
    for raw in pointer.lstrip("/").split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        try:
            value = value[int(key)] if isinstance(value, list) else value[key]
        except (KeyError, IndexError, ValueError, TypeError) as e:
            raise SpecError(f"{where}: нет пути /{pointer.lstrip('/')}") from e
    return value


def _split(ref: str) -> tuple[str, str]:
    path, _, rest = ref.partition("#")
    return path, rest


def modelfile_system(text: str, where: str) -> str:
    found = re.search(r'SYSTEM\s+"""([\s\S]*?)"""', text)
    if not found:
        raise SpecError(f"{where}: нет блока SYSTEM \"\"\"…\"\"\"")
    return found[1].strip()


def embedded_json(text: str, where: str) -> Any:
    decoder = json.JSONDecoder()
    for found in re.finditer(r"[{\[]", text):
        try:
            value = decoder.raw_decode(text[found.start():])[0]
        except json.JSONDecodeError:
            continue
        if isinstance(value, (dict, list)) and value:
            return value
    raise SpecError(f"{where}: в тексте нет JSON-объекта")


def number(raw: str, where: str) -> int | float:
    value = raw.strip().strip('"')
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError as e:
        raise SpecError(f"{where}: {value!r} не число") from e


def resolve(node: Any, repo: Path) -> Any:
    if isinstance(node, list):
        return [resolve(x, repo) for x in node]
    if not isinstance(node, dict):
        return node
    if len(node) == 1:
        (key, arg), = node.items()
        if key == "$text":
            return _file(repo, arg).read_text()
        if key == "$json":
            path, pointer = _split(arg)
            return _pointer(json.loads(_file(repo, path).read_text()), pointer, arg)
        if key == "$modelfile_system":
            return modelfile_system(_file(repo, arg).read_text(), arg)
        if key == "$modelfile_param":
            path, name = _split(arg)
            found = re.search(rf"^PARAMETER\s+{re.escape(name)}\s+(.+)$", _file(repo, path).read_text(), re.M)
            if not found:
                raise SpecError(f"{arg}: нет PARAMETER {name}")
            return number(found[1], arg)
        if key == "$regex":
            text = resolve(arg["text"], repo) if "text" in arg else _file(repo, arg["file"]).read_text()
            found = re.search(arg["pattern"], text, re.S | re.M)
            if not found:
                raise SpecError(f"$regex не нашёл {arg['pattern']!r}")
            group = arg.get("group", 1 if found.re.groups else 0)
            try:
                return found[group]
            except IndexError as e:
                raise SpecError(f"$regex: в {arg['pattern']!r} нет группы {group}") from e
        if key == "$embedded_json":
            return embedded_json(resolve(arg, repo), "$embedded_json")
        if key == "$concat":
            return "".join(str(resolve(x, repo)) for x in arg)
        if key == "$replace":
            text = resolve(arg["text"], repo)
            for old, new in arg["pairs"]:
                if old not in text:
                    raise SpecError(f"$replace: нет {old!r}")
                text = text.replace(old, new)
            return text
    unknown = [k for k in node if k.startswith("$") and k not in SCHEMA_KEYS]
    if unknown:
        raise SpecError(f"неизвестная ссылка {unknown[0]}")
    return {k: resolve(v, repo) for k, v in node.items()}
