import argparse
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcp_call import call_tool
from spec import SpecError, load, resolve

REDIS_CONTAINER = os.environ.get("BOT_PLATFORM_REDIS_CONTAINER", "bot-platform-redis-1")
REDIS_PASSWORD = os.environ.get("BOT_PLATFORM_REDIS_PASSWORD", "")
POLL_SECONDS = 2
RUN_DEADLINE_S = int(os.environ.get("BENCH_RUN_DEADLINE_S", "900"))


def dig(value: Any, path: str | list[str] | None) -> Any:
    if path is None:
        return None
    for candidate in [path] if isinstance(path, str) else path:
        current = value
        for key in candidate.split("."):
            if isinstance(current, dict) and key in current:
                current = current[key]
            elif isinstance(current, list) and key.isdigit() and int(key) < len(current):
                current = current[int(key)]
            else:
                current = None
                break
        if current is not None:
            return current
    return None


def run_original(cfg: dict) -> dict:
    started = time.monotonic()
    body = json.dumps(cfg["body"]).encode()
    request = urllib.request.Request(cfg["url"], data=body, method=cfg.get("method", "POST"),
                                     headers={"Content-Type": "application/json", **cfg.get("headers", {})})
    try:
        with urllib.request.urlopen(request, timeout=cfg.get("timeout_s", 600)) as resp:
            code, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    except (urllib.error.URLError, TimeoutError) as e:
        return {"code": None, "wall_s": time.monotonic() - started, "error": f"оригинал недоступен: {e}", "value": None}
    wall = time.monotonic() - started
    try:
        data = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return {"code": code, "wall_s": wall, "error": "оригинал вернул не JSON", "value": None}
    value = dig(data, cfg.get("value")) if cfg.get("value") else data
    if code == 200 and cfg.get("value_json") and isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = None
    llm_s = dig(data, cfg.get("llm_ns"))
    return {"code": code, "wall_s": wall, "value": value if code == 200 else None,
            "llm_s": llm_s / 1e9 if isinstance(llm_s, (int, float)) else None,
            "tokens_in": dig(data, cfg.get("tokens_in")), "tokens_out": dig(data, cfg.get("tokens_out")),
            "error": None if code == 200 else (dig(data, "error") or str(data)[:300])}


def redis_steps(run_id: str) -> list[dict] | None:
    auth = ["-a", REDIS_PASSWORD, "--no-auth-warning"] if REDIS_PASSWORD else []
    try:
        raw = subprocess.run(["docker", "exec", REDIS_CONTAINER, "redis-cli", *auth, "--raw", "LRANGE",
                              f"draft-run:{run_id}:steps", "0", "-1"], capture_output=True, text=True, check=True, timeout=30).stdout
    except (subprocess.SubprocessError, FileNotFoundError):
        return None
    return [json.loads(line) for line in raw.splitlines() if line.strip().startswith("{")]


def run_platform(scheme_id: str, body: dict) -> dict:
    started = time.monotonic()
    r = call_tool("run_example", {"scheme_id": scheme_id, "input": body})
    while r["status"] == "running":
        if time.monotonic() - started > RUN_DEADLINE_S:
            return {"code": None, "wall_s": time.monotonic() - started, "run_id": r["run_id"], "path": [], "value": None,
                    "llm_s": None, "llm_calls": None, "tokens_in": None, "tokens_out": None,
                    "error": f"прогон не закончился за {RUN_DEADLINE_S} с"}
        time.sleep(POLL_SECONDS)
        r = call_tool("get_example_run", {"scheme_id": scheme_id, "tag_id": r["tag_id"], "run_id": r["run_id"]})
    wall = time.monotonic() - started
    path = [s.get("frame_id") for s in r["steps"]]
    expects_llm = any(s.get("node_type", s.get("type")) == "llm" for s in r["steps"])
    steps = redis_steps(r["run_id"])
    llm = [s for s in steps or [] if s.get("node_type") == "llm"]
    if expects_llm and not llm:
        steps = None
    return {"code": r["response_code"], "wall_s": wall, "run_id": r["run_id"], "path": path,
            "value": r["response"] if r["response_code"] == 200 else None,
            "llm_s": sum(s["duration_ms"] for s in llm) / 1000 if steps is not None else None,
            "llm_calls": len(llm) if steps is not None else None,
            "tokens_in": sum(s.get("tokens_in") or 0 for s in llm) if steps is not None else None,
            "tokens_out": sum(s.get("tokens_out") or 0 for s in llm) if steps is not None else None,
            "error": r.get("error")}


def schema_ok(value: Any, schema: dict | None) -> bool | None:
    if schema is None:
        return None
    if value is None:
        return False
    import jsonschema

    return not any(jsonschema.validators.validator_for(schema)(schema).iter_errors(value))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("spec", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--stack", choices=["both", "original", "platform"], default="both")
    args = parser.parse_args()
    spec = load(args.spec)
    repo = Path(spec["repo"])
    tests = []
    for raw in spec.get("tests", []):
        if args.only and raw["name"] not in args.only:
            continue
        try:
            tests.append(resolve(raw, repo))
        except SpecError as e:
            raise SystemExit(f"тест {raw['name']}: {e}") from e
    ids = {s["name"]: s["scheme_id"] for s in call_tool("list_schemes", {})["schemes"]}
    missing = sorted({t["scheme"] for t in tests} - ids.keys())
    if missing and args.stack != "original":
        raise SystemExit(f"нет схем на платформе: {missing}")
    results = []
    for rep in range(1, args.reps + 1):
        for test in tests:
            stacks = ["original", "platform"] if args.stack == "both" else [args.stack]
            if not test.get("original"):
                stacks = [s for s in stacks if s == "platform"]
            if rep % 2 == 0:
                stacks.reverse()
            for stack in stacks:
                res = run_original(test["original"]) if stack == "original" else run_platform(ids[test["scheme"]], test["input"])
                res |= {"test": test["name"], "stack": stack, "rep": rep, "first": stack == stacks[0],
                        "schema_ok": schema_ok(res["value"], test.get("schema")), "compare": test.get("compare", [])}
                results.append(res)
                args.out.write_text(json.dumps(results, ensure_ascii=False, indent=1))
                print(f"{rep} {test['name']:30} {stack:8} {res['code']} {res['wall_s']:6.1f}s "
                      f"in={res.get('tokens_in')} out={res.get('tokens_out')} schema={res['schema_ok']}"
                      + (f" path={'>'.join(res['path'])}" if res.get("path") else "")
                      + (f" error={res['error']}" if res.get("error") else ""), flush=True)


if __name__ == "__main__":
    main()
