import argparse
import json
import sys
from pathlib import Path

from mcp_call import call_tool
from spec import SpecError, load, resolve

BUILT_IN = {"input", "output"}
TYPES = {"voice", "chat", "automation", "analysis"}
MAX_OPERATIONS = 100
MAX_BATCH_BYTES = 900_000
MAX_DOCUMENT_BYTES = 1_000_000


def validate(scheme: dict) -> list[str]:
    errors = []
    if scheme.get("type") not in TYPES:
        errors.append(f"type схемы — одно из {sorted(TYPES)}")
    ops = scheme.get("operations") or []
    ids = set(BUILT_IN)
    for op in ops:
        if op.get("op") == "add_frame":
            if op["id"] in ids:
                errors.append(f"повтор id {op['id']}")
            ids.add(op["id"])
            if op["type"] == "llm":
                missing = {"model", "prompt", "saveAs"} - set(op.get("params", {}))
                if missing:
                    errors.append(f"{op['id']}: у LLM нет {sorted(missing)}")
        if op.get("op") == "delete_frame":
            ids.discard(op["id"])
    for op in ops:
        for key in ("id", "from", "to"):
            if key in op and op.get("op") != "add_frame" and op[key] not in ids:
                errors.append(f"{op['op']}: нет фрейма {op[key]}")
    return errors


def expected_params(ops: list[dict]) -> dict[str, dict]:
    expected: dict[str, dict] = {}
    for op in ops:
        if op.get("op") in {"add_frame", "update_frame"}:
            expected.setdefault(op["id"], {}).update(op.get("params", {}))
    return expected


def compare(document: dict, ops: list[dict]) -> list[str]:
    frames = {f["id"]: f for f in document["frames"]}
    problems = []
    for frame_id, params in expected_params(ops).items():
        actual = frames.get(frame_id, {}).get("params", {})
        for key, value in params.items():
            if value is None:
                continue
            if actual.get(key) != value:
                problems.append(f"{frame_id}.{key} отличается от источника")
    return problems


def size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def use_model(scheme: dict, model: str | None) -> dict:
    if model:
        for op in scheme["operations"]:
            if op.get("type") == "llm":
                op["params"]["model"] = model
    return scheme


def batches(operations: list[dict]) -> list[list[dict]]:
    parts: list[list[dict]] = [[]]
    used = 0
    for op in operations:
        weight = size(op) + 2
        if parts[-1] and (len(parts[-1]) == MAX_OPERATIONS or used + weight > MAX_BATCH_BYTES):
            parts.append([])
            used = 0
        parts[-1].append(op)
        used += weight
    return parts


def edit(where: dict, revision: int, operations: list[dict]) -> dict:
    done: dict = {"revision": revision, "overlaps": []}
    for part in batches(operations):
        done = call_tool("edit_scheme", {**where, "revision": done["revision"], "operations": part})
    return {"revision": done["revision"], "overlaps": done["overlaps"]}


def updating(operations: list[dict], document: dict) -> list[dict]:
    present = {f["id"]: f for f in document["frames"]}
    result = []
    for op in operations:
        old = present.get(op["id"]) if op.get("op") == "add_frame" else None
        if old is None:
            result.append(op)
            continue
        if old["type"] != op["type"]:
            raise RuntimeError(f"{op['id']}: на платформе тип {old['type']}, в spec {op['type']}; дай фрейму другой id")
        gone = {key: None for key in old.get("params", {}) if key not in op.get("params", {})}
        result.append({"op": "update_frame", "id": op["id"], "params": gone | op.get("params", {})})
        if op.get("name"):
            result.append({"op": "rename_frame", "id": op["id"], "name": op["name"]})
        if "x" in op and "y" in op:
            result.append({"op": "move_frame", "id": op["id"], "x": op["x"], "y": op["y"]})
    return result


def update(scheme: dict, scheme_id: str) -> dict:
    shown = call_tool("get_scheme", {"scheme_id": scheme_id})
    if shown["name"] != scheme["name"]:
        raise RuntimeError(f"под этим scheme_id схема {shown['name']!r}, а в spec {scheme['name']!r}")
    where = {"scheme_id": scheme_id, "tag_id": shown["tag_id"]}
    done = edit(where, shown["revision"], updating(scheme["operations"], shown["document"]))
    frames = call_tool("get_scheme", where)["document"]["frames"]
    wanted = BUILT_IN | {op["id"] for op in scheme["operations"] if op.get("op") == "add_frame"}
    extra = sorted(f["id"] for f in frames if f["id"] not in wanted)
    links = {(op["from"], op["exit"]) for op in scheme["operations"] if op.get("op") == "link"}
    stale = sorted(f"{f['id']}.{name}" for f in frames if f["id"] in wanted
                   for name, link in (f.get("next") or {}).items() if link and (f["id"], name) not in links)
    return {"name": scheme["name"], "status": "updated", "scheme_id": scheme_id, "extra_frames": extra, "extra_links": stale, **done, **verify(scheme, scheme_id, shown["tag_id"])}


def verify(scheme: dict, scheme_id: str, tag_id: str | None = None) -> dict:
    where = {"scheme_id": scheme_id} | ({"tag_id": tag_id} if tag_id else {})
    shown = call_tool("get_scheme", where)
    issues = call_tool("check_scheme", where)["issues"]
    return {"issues": issues, "mismatches": compare(shown["document"], scheme["operations"])}


def build(scheme: dict) -> dict:
    existing = {s["name"]: s["scheme_id"] for s in call_tool("list_schemes", {})["schemes"]}
    if scheme["name"] in existing:
        scheme_id = existing[scheme["name"]]
        return {"name": scheme["name"], "status": "skipped", "reason": "схема с таким именем уже есть, проверена как есть",
                "scheme_id": scheme_id, "overlaps": [], **verify(scheme, scheme_id)}
    created = call_tool("create_scheme", {"name": scheme["name"], "type": scheme["type"]})
    result = {"name": scheme["name"], "scheme_id": created["scheme_id"], "tag_id": created["tag_id"]}
    try:
        where = {"scheme_id": created["scheme_id"], "tag_id": created["tag_id"]}
        return result | {"status": "created", **edit(where, created["revision"], scheme["operations"]),
                         **verify(scheme, created["scheme_id"], created["tag_id"])}
    except (RuntimeError, OSError, KeyError, SystemExit) as e:
        return result | {"status": "error", "error": str(e), "issues": ["схема создана, но не собрана: исправь spec и запусти с --update"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec", type=Path)
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--update", metavar="SCHEME_ID")
    parser.add_argument("--model")
    args = parser.parse_args()
    spec = load(args.spec)
    chosen = [s for s in spec["schemes"] if not args.only or s["name"] in args.only]
    if args.update and len(chosen) != 1:
        parser.error("--update правит одну схему: выбери её через --only")
    repo = Path(spec["repo"])
    failed = False
    resolved_all = []
    for raw in chosen:
        try:
            scheme = resolve(raw, repo)
        except SpecError as e:
            print(json.dumps({"name": raw["name"], "status": "spec_error", "error": str(e)}, ensure_ascii=False))
            failed = True
            continue
        errors = validate(scheme)
        if errors:
            print(json.dumps({"name": scheme["name"], "status": "invalid", "errors": errors}, ensure_ascii=False))
            failed = True
            continue
        use_model(scheme, args.model)
        resolved_all.append(scheme)
        weight = size(scheme["operations"])
        if weight > MAX_DOCUMENT_BYTES:
            print(json.dumps({"name": scheme["name"], "status": "too_big", "bytes": weight, "limit": MAX_DOCUMENT_BYTES}, ensure_ascii=False))
            failed = True
            continue
        if args.dry_run:
            llm = [o for o in scheme["operations"] if o.get("type") == "llm"]
            print(json.dumps({"name": scheme["name"], "status": "ok", "operations": len(scheme["operations"]), "bytes": weight,
                              "llm": {o["id"]: {"system_chars": len(o["params"].get("system") or ""),
                                                "prompt": o["params"]["prompt"][:160]} for o in llm}}, ensure_ascii=False))
            continue
        try:
            result = update(scheme, args.update) if args.update else build(scheme)
        except (RuntimeError, OSError, KeyError, SystemExit) as e:
            result = {"name": scheme["name"], "status": "error", "error": str(e)}
        failed |= result["status"] == "error" or bool(result.get("issues") or result.get("mismatches") or result.get("overlaps")
                                                   or result.get("extra_frames") or result.get("extra_links"))
        print(json.dumps(result, ensure_ascii=False))
    if not args.only and not args.model:
        args.spec.with_suffix(".resolved.json").write_text(json.dumps(resolved_all, ensure_ascii=False, indent=1))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
