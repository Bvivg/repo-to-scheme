# Формат spec.json

Один файл на репозиторий: схемы, которые надо собрать, и тесты, на которых их сравнивают с оригиналом. Тексты промптов и схем ответа в него не копируются: на них ставятся ссылки на файлы репозитория, и скрипты читают их сами.

## Contents

- Верхний уровень
- Ссылки на файлы
- Схема
- Тест
- Пример

## Верхний уровень

```json
{"repo": "~/path/to/repo", "schemes": [ ... ], "tests": [ ... ]}
```

`repo` — абсолютный, с `~` или относительно папки spec.json. Пути в ссылках — относительно `repo` или абсолютные (файлы из рабочей папки); `~` в них не раскрывается.

## Ссылки на файлы

Объект с одним ключом на `$` заменяется значением. Ссылки вкладываются друг в друга.

| Ссылка | Значение |
|---|---|
| `{"$text": "prompts/a.md"}` | текст файла целиком |
| `{"$json": "examples/a.json#/format"}` | значение по JSON Pointer; без `#` — весь файл |
| `{"$modelfile_system": "Modelfile.x"}` | текст между `SYSTEM """` и `"""`, без пробелов по краям |
| `{"$modelfile_param": "Modelfile.x#temperature"}` | число из `PARAMETER temperature …` |
| `{"$regex": {"file": "src/p.py", "pattern": "SYSTEM = \"\"\"(.*?)\"\"\"", "group": 1}}` | группа регулярки (флаги `S` и `M`); вместо `file` можно `text` со ссылкой |
| `{"$embedded_json": <строка>}` | первый JSON-объект внутри строки (данные из user-сообщения) |
| `{"$concat": [<части>]}` | склейка строк |
| `{"$replace": {"text": <строка>, "pairs": [["2026-09-23", "{{context.input.report_date}}"]]}}` | замены; ошибка, если заменяемого нет |

## Схема

```json
{"name": "<имя сценария>", "type": "automation", "operations": [ <операции edit_scheme> ]}
```

`type` обязателен: `voice`, `chat`, `automation` или `analysis`. `operations` — ровно то, что принимает `edit_scheme`: `set_scheme`, `rename_frame`/`update_frame`/`move_frame` для готовых `input` и `output`, `add_frame`, `link`. Значения в `params` могут быть ссылками: код Script — `{"$text": "…/dist/<имя>.js"}`.

## Тест

```json
{
  "name": "overview",
  "scheme": "call-quality-overview",
  "original": {
    "url": "http://127.0.0.1:11437/api/chat",
    "body": {"$json": "examples/call-quality-overview-request.json"},
    "value": "message.content", "value_json": true,
    "tokens_in": "prompt_eval_count", "tokens_out": "eval_count", "llm_ns": "total_duration"
  },
  "input": {"$embedded_json": {"$json": "examples/call-quality-overview-request.json#/messages/0/content"}},
  "schema": {"$json": "examples/call-quality-overview-request.json#/format"},
  "compare": ["tone", "client_satisfied"]
}
```

- `original` — запрос к поднятому оригиналу. `value` — путь к ответу через точки (`choices.0.message.content`), `value_json` — ответ лежит строкой JSON. `tokens_in`, `tokens_out`, `llm_ns` (время модели в наносекундах) — пути в ответе оригинала; можно списком путей, берётся первый найденный. Без `original` тест гоняет только схему.
- `input` — тело для фрейма Input схемы.
- `schema` — JSON Schema для проверки обоих ответов.
- `compare` — пути полей, по которым считается стабильность: `decisions.*.action` (все элементы), `analysis.#` (длина строки или списка). Для текстовых ответов — длина.

## Пример

Рабочий spec на шесть схем text-analysis-llm с обоими видами схем (простая и с развилкой режимов) и тестами, если папка есть на этой машине: `~/Developer/yaros/research/repo-to-scheme/text-analysis-llm/spec.json`. В нём нет `type`: добавь, если берёшь за основу.
