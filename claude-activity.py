#!/usr/bin/env python3
"""Count Claude Code user prompts per day and publish them as activity.json.

Reads ~/.claude/projects/**/*.jsonl and ~/.claude/history.jsonl, counts real
user prompts per calendar day (Europe/Berlin), merges with the existing
activity.json (keeping the highest value per day) and pushes the file to
GitHub if the numbers changed.

Standard library only. Never prints anything and never raises.
"""

import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_DIR = Path(__file__).resolve().parent
ACTIVITY_FILE = REPO_DIR / "activity.json"
LAST_PUSH_FILE = REPO_DIR / ".last-push"
LOCK_FILE = REPO_DIR / ".lock"
PROJECTS_DIR = Path.home() / ".claude" / "projects"
# Prompt history; unlike transcripts it is not removed by cleanupPeriodDays.
HISTORY_FILE = Path.home() / ".claude" / "history.jsonl"

TZ = ZoneInfo("Europe/Berlin")
KEEP_DAYS = 400
PUSH_INTERVAL_SECONDS = 10 * 60
GIT_TIMEOUT_SECONDS = 60

# Text prefixes of user entries that Claude Code generates itself
# (slash commands, command output, interrupts, notifications).
SYNTHETIC_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<local-command-",
    "<task-notification",
    "<system-reminder>",
    "<artifact-view-context",
    "[Request interrupted",
)


def prompt_text(content):
    """Return the text of a message content, or None if it is a tool result."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_result":
                return None
            if item.get("type") == "text":
                parts.append(item.get("text") or "")
        return " ".join(parts)
    return None


def is_user_prompt(entry):
    if entry.get("type") != "user":
        return False
    if entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):
        return False
    if "toolUseResult" in entry:
        return False
    text = prompt_text((entry.get("message") or {}).get("content"))
    if text is None:
        return False
    origin = entry.get("origin")
    if isinstance(origin, dict):
        # Newer transcripts mark who sent an entry; only "human" is the user.
        return origin.get("kind") == "human"
    # Older transcripts without an origin field: filter generated entries.
    stripped = text.lstrip()
    return bool(stripped) and not stripped.startswith(SYNTHETIC_PREFIXES)


def count_prompts():
    counts = {}
    seen = set()
    for path in PROJECTS_DIR.rglob("*.jsonl"):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    # Cheap pre-filter before parsing JSON.
                    if '"type":"user"' not in line or '"toolUseResult"' in line:
                        continue
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(entry, dict) or not is_user_prompt(entry):
                        continue
                    uid = entry.get("uuid")
                    if uid:
                        if uid in seen:
                            continue
                        seen.add(uid)
                    try:
                        ts = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
                    except (KeyError, AttributeError, ValueError):
                        continue
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    day = ts.astimezone(TZ).date().isoformat()
                    counts[day] = counts.get(day, 0) + 1
        except OSError:
            continue
    return counts


def count_history():
    """Count typed inputs per day from history.jsonl, skipping slash commands."""
    counts = {}
    try:
        with open(HISTORY_FILE, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                    text = (entry.get("display") or "").strip()
                    if not text or text.startswith("/"):
                        continue
                    ts = datetime.fromtimestamp(entry["timestamp"] / 1000, timezone.utc)
                except Exception:
                    continue
                day = ts.astimezone(TZ).date().isoformat()
                counts[day] = counts.get(day, 0) + 1
    except OSError:
        pass
    return counts


def load_days(raw):
    try:
        days = json.loads(raw).get("days", {})
        return {str(k): int(v) for k, v in days.items()}
    except Exception:
        return {}


def git(*args):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true")
    return subprocess.run(
        ["git", "-C", str(REPO_DIR), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        timeout=GIT_TIMEOUT_SECONDS,
    )


def maybe_push(days):
    try:
        last_push = float(LAST_PUSH_FILE.read_text().strip())
    except Exception:
        last_push = 0.0
    if time.time() - last_push < PUSH_INTERVAL_SECONDS:
        return
    remote = git("show", "origin/main:activity.json")
    if remote.returncode == 0 and load_days(remote.stdout.decode("utf-8", "replace")) == days:
        return
    git("add", "activity.json")
    if git("diff", "--cached", "--quiet").returncode != 0:
        if git("commit", "-q", "-m", "chore: update activity").returncode != 0:
            return
    if git("push", "-q", "origin", "main").returncode == 0:
        LAST_PUSH_FILE.write_text(str(time.time()))


def main():
    try:
        os.nice(10)
    except OSError:
        pass
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return  # another run is already in progress

    days = {}
    try:
        days = load_days(ACTIVITY_FILE.read_text(encoding="utf-8"))
    except OSError:
        pass
    # Per day keep the maximum of all sources so nothing is counted twice
    # and nothing is lost when older transcripts get deleted.
    for source in (count_prompts(), count_history()):
        for day, n in source.items():
            if n > days.get(day, 0):
                days[day] = n

    cutoff = (datetime.now(TZ).date() - timedelta(days=KEEP_DAYS - 1)).isoformat()
    days = {d: n for d, n in sorted(days.items()) if n > 0 and d >= cutoff}

    payload = {
        "updated": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "days": days,
    }
    tmp = ACTIVITY_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, ACTIVITY_FILE)

    if (REPO_DIR / ".git").is_dir():
        maybe_push(days)


if __name__ == "__main__":
    try:
        sys.stdout = sys.stderr = open(os.devnull, "w")
        main()
    except BaseException:
        pass
    sys.exit(0)
