# claude-activity

Daily count of prompts sent to Claude Code, used as the data source for a
contribution-style grid widget.

- `claude-activity.py` counts real user prompts per day (Europe/Berlin) from the
  local Claude Code transcripts and the prompt history (`~/.claude/history.jsonl`,
  slash commands excluded), keeps the highest count per day and writes
  `activity.json`. Standard library only.
- It runs in the background from a Claude Code `Stop` hook and pushes
  `activity.json` when the numbers change (at most every 10 minutes).
- `activity.json` contains only daily counts for the last 400 days, no content:

```json
{"updated": "2026-01-01T12:00:00Z", "days": {"2026-01-01": 12}}
```
