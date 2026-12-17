import json
import os
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "vendor", ".turbo", "coverage"}
CODE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".php", ".rb", ".java", ".kt", ".cs", ".rs", ".sh"}
TEXT_EXT = CODE_EXT | {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".j2", ".jinja", ".prompt", ".prompty", ".tmpl", ""}
MAX_BYTES = 2_000_000

LLM_CALL = re.compile(
    r"/api/chat|/api/generate|chat/completions|/v1/messages|/v1/responses|ollama|openai|anthropic|ChatOpenAI|"
    r"messages\.create|completions\.create|generateContent|response_format|json_schema|llama|vllm|litellm|langchain|"
    r"gemini|mistral|groq|bedrock|/v1/completions|/v1/embeddings",
    re.I,
)
LLM_PARAM = re.compile(r"temperature|top_p|top_k|max_tokens|num_predict|num_ctx|enable_thinking|reasoning_effort|\bthink\b|seed\b|stop\b")
ROLE = re.compile(r"""["']role["']\s*:\s*["'](system|user|assistant)["']|role\s*=\s*["'](system|user)["']""")
ROUTE = re.compile(
    r"createServer|app\.(get|post|put|use)\(|@app\.(get|post)|@router\.(get|post)|APIRouter|"
    r"router\.(get|post)\(|HandleFunc|Route::(get|post)|pathname\s*===|path\s*===|req\.url"
)
VALIDATION = re.compile(r"\bAjv\b|jsonschema|pydantic|zod|validate\(|JSON\.parse|json\.loads|retry|timeout", re.I)
PROMPT_DIR = re.compile(r"(^|/)(prompts?|templates?|instructions?)(/|$)", re.I)
SYSTEM_BLOCK = re.compile(r'^SYSTEM\s+"""', re.M)
PROMPT_CONST = re.compile(r"\b\w*(SYSTEM|PROMPT|INSTRUCTION)\w*\s*[:=]\s*(f|r)?(\"\"\"|\'\'\'|`)", re.I)
EXAMPLE_DIR = re.compile(r"(^|/)(examples?|fixtures?|samples?|tests?|postman|requests?)(/|$)", re.I)
CONFIG_NAMES = {"dockerfile", "makefile", "justfile", "procfile", ".env.example", ".env.sample", ".env.dist", ".env.template"}


def walk(root: Path):
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            path = Path(folder) / name
            lower = name.lower()
            textual = path.suffix.lower() in TEXT_EXT or lower.startswith("modelfile") or lower in CONFIG_NAMES
            if textual and path.is_file() and path.stat().st_size <= MAX_BYTES:
                yield path


def read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def hits(text: str, pattern: re.Pattern, limit: int = 40) -> list[dict]:
    found = []
    for no, line in enumerate(text.splitlines(), 1):
        if pattern.search(line):
            found.append({"line": no, "text": line.strip()[:200]})
            if len(found) >= limit:
                break
    return found


def describe_json(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    info: dict = {"keys": sorted(value)[:30]}
    if isinstance(value.get("messages"), list):
        info["model"] = value.get("model")
        info["roles"] = [m.get("role") for m in value["messages"] if isinstance(m, dict)]
        info["content_chars"] = [len(m.get("content") or "") for m in value["messages"] if isinstance(m, dict)]
        info["has_format"] = "format" in value or "response_format" in value
        info["options"] = {k: value[k] for k in ("options", "temperature", "think", "stream", "max_tokens") if k in value}
        return {"kind": "llm_request", **info}
    if value.get("type") == "object" and "properties" in value or "$schema" in value:
        return {"kind": "json_schema", **info}
    return {"kind": "json", **info}


def scan(root: Path) -> dict:
    report: dict = {"root": str(root), "docs": [], "prompt_files": [], "llm_code": [], "routes": [], "examples": [],
                    "schemas": [], "other_json": [], "tests": [], "config": []}
    for path in walk(root):
        rel = str(path.relative_to(root))
        text = read(path)
        if text is None:
            continue
        name = path.name.lower()
        if name.startswith("modelfile") or SYSTEM_BLOCK.search(text) or path.suffix in {".prompt", ".prompty", ".j2", ".jinja"} \
                or (PROMPT_DIR.search(rel) and path.suffix in {".md", ".txt", ".tmpl", ".yaml", ".yml", ".json", ""}):
            params = dict(re.findall(r"^PARAMETER\s+(\w+)\s+(.+)$", text, re.M))
            report["prompt_files"].append({"file": rel, "chars": len(text), "has_system_block": bool(SYSTEM_BLOCK.search(text)),
                                           "from": (re.search(r"^FROM\s+(.+)$", text, re.M) or [None, None])[1], "params": params})
            continue
        if path.suffix == ".md":
            report["docs"].append({"file": rel, "title": next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), ""),
                                   "llm_mentions": len(LLM_CALL.findall(text))})
            continue
        if path.suffix == ".json":
            try:
                info = describe_json(json.loads(text))
            except json.JSONDecodeError:
                info = None
            if info and info["kind"] == "llm_request":
                report["examples"].append({"file": rel, **info})
            elif info and info["kind"] == "json_schema":
                report["schemas"].append({"file": rel, **info})
            elif EXAMPLE_DIR.search(rel) or "postman" in name:
                report["other_json"].append({"file": rel, **(info or {"kind": "json"})})
            continue
        if name in CONFIG_NAMES or name.startswith(("docker-compose", "compose")) or path.suffix in {".toml", ".yaml", ".yml"}:
            report["config"].append({"file": rel, "llm": hits(text, LLM_CALL, 10)})
            continue
        if path.suffix in CODE_EXT:
            calls = hits(text, LLM_CALL)
            entry = {"file": rel, "lines": text.count("\n") + 1, "llm_calls": calls, "params": hits(text, LLM_PARAM, 20),
                     "roles": hits(text, ROLE, 20), "validation": hits(text, VALIDATION, 20),
                     "prompt_consts": hits(text, PROMPT_CONST, 20)}
            is_test = re.search(r"(^|/)(tests?|spec|__tests__)(/|$)|(^|/)test_|\.test\.|_test\.|smoke", rel)
            if is_test and calls:
                report["tests"].append({"file": rel, "llm_calls": len(calls)})
            elif calls or entry["roles"] or entry["prompt_consts"] or PROMPT_DIR.search(rel):
                report["llm_code"].append(entry)
            routes = hits(text, ROUTE, 20)
            if routes:
                report["routes"].append({"file": rel, "routes": routes})
    return report


def summary(report: dict) -> str:
    lines = [f"root: {report['root']}"]
    for key in ("docs", "prompt_files", "llm_code", "routes", "examples", "schemas", "other_json", "tests", "config"):
        items = report[key]
        lines.append(f"{key}: {len(items)}")
        for item in items[:60]:
            extra = ""
            if key == "prompt_files":
                extra = f" params={item['params']} system_block={item['has_system_block']}"
            elif key == "llm_code":
                extra = f" llm_calls={len(item['llm_calls'])} roles={len(item['roles'])} prompt_consts={len(item['prompt_consts'])} validation={len(item['validation'])}"
            elif key == "examples":
                extra = f" model={item.get('model')} roles={item.get('roles')} format={item.get('has_format')}"
            lines.append(f"  {item['file']}{extra}")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: scan_repo.py <repo> <inventory.json>")
    root = Path(sys.argv[1]).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"нет папки {root}")
    report = scan(root)
    Path(sys.argv[2]).write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(summary(report))
