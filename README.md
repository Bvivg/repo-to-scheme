# bp

Скиллы бот-платформы для Claude Code и Codex.

| Скилл | Что делает |
|---|---|
| `/bp:port` | Переносит LLM-сервис из репозитория в схемы платформы и сверяет результат с оригиналом |
| `/bp:research-scheme` | Читает схему по MCP и объясняет, как она работает. Ничего в схеме не меняет |

## Что нужно

- [uv](https://docs.astral.sh/uv/); для `/bp:port` ещё Node.js
- доступ к бот-платформе

## Установка

Claude Code:

```text
/plugin marketplace add Bvivg/bp
/plugin install bp@bp
```

Codex:

```bash
git clone https://github.com/Bvivg/bp.git ~/bp && mkdir -p ~/.codex/skills && ln -s ~/bp/skills/* ~/.codex/skills/
```

После установки откройте новую сессию. В Codex скиллы называются `port` и `research-scheme`.

## Подключить платформу

Откройте `<адрес платформы>/profile/agents`, создайте ключ и выполните показанную там команду в терминале. Ключ в чат не присылайте.

## Запуск

```text
/bp:port ~/path/to/repo
/bp:research-scheme Название схемы
```

`/bp:port` создаёт схемы черновиками, публикуете их вы.

## Если платформе чего-то не хватает

`/bp:port` соберёт это в `platform-gaps.md` и назовёт путь. Отправьте файл Баатырбеку (bstalbekov).
