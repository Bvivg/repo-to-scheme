# repo-to-scheme

Скилл для Claude Code и Codex: переносит LLM-сервис из репозитория в схемы бот-платформы и сверяет результат с оригиналом.

## Что нужно

- [uv](https://docs.astral.sh/uv/) и Node.js
- доступ к бот-платформе

## Установка

Claude Code:

```bash
git clone https://github.com/Bvivg/repo-to-scheme.git ~/.claude/skills/repo-to-scheme
```

Codex:

```bash
git clone https://github.com/Bvivg/repo-to-scheme.git ~/.codex/skills/repo-to-scheme
```

Обновить: `git pull` в этой папке. После установки откройте новую сессию.

## Подключить платформу

Откройте `<адрес платформы>/profile/agents`, создайте ключ и выполните показанную там команду в терминале. Если пропустить этот шаг, скилл сам проведёт через него при первом запуске. Ключ в чат не присылайте.

## Запуск

```text
/repo-to-scheme ~/path/to/repo
```

Схемы создаются черновиками. Публикуете их вы.

## Если платформе чего-то не хватает

Скилл соберёт это в `platform-gaps.md` и назовёт путь. Отправьте файл Баатырбеку (bstalbekov).
