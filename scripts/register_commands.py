#!/usr/bin/env python3
import os
import pathlib
import sys
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".env"

COMMANDS = [
    {"name": "hi", "description": "Say hi", "type": 1},
    {
        "name": "more-news",
        "description": "Trigger a fresh cybersecurity threat briefing",
        "type": 1,
        "options": [
            {
                "name": "instruction",
                "description": "Optional note to bias this briefing (e.g. 'focus on ransomware')",
                "type": 3,  # STRING
                "required": False,
                "max_length": 300,
            }
        ],
    },
    {
        "name": "task",
        "description": "Manage the task board",
        "type": 1,
        "options": [
            {
                "name": "add",
                "description": "Add a new task",
                "type": 1,  # SUB_COMMAND
                "options": [
                    {
                        "name": "text",
                        "description": "Task title",
                        "type": 3,  # STRING
                        "required": True,
                    }
                ],
            }
        ],
    },
    {
        "name": "task-list",
        "description": "List tasks from the task board",
        "type": 1,
        "options": [
            {
                "name": "status",
                "description": "Filter by status (default: pending)",
                "type": 3,  # STRING
                "required": False,
                "choices": [
                    {"name": "pending", "value": "pending"},
                    {"name": "done", "value": "done"},
                    {"name": "all", "value": "all"},
                ],
            }
        ],
    },
]


def load_env(path: pathlib.Path) -> dict[str, str]:
    if not path.is_file():
        sys.exit(f"Missing {path} — create it with APPLICATION_ID and BOT_TOKEN (optionally GUILD_ID).")
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip()
    return env


def main():
    env = load_env(ENV_FILE)
    application_id = env.get("APPLICATION_ID") or sys.exit("APPLICATION_ID not set in .env")
    bot_token = env.get("BOT_TOKEN") or sys.exit("BOT_TOKEN not set in .env")
    guild_id = env.get("GUILD_ID")

    if guild_id:
        url = f"https://discord.com/api/v10/applications/{application_id}/guilds/{guild_id}/commands"
        print(f"Registering guild commands for guild {guild_id} (near-instant)...")
    else:
        url = f"https://discord.com/api/v10/applications/{application_id}/commands"
        print("Registering global commands (can take up to an hour to propagate)...")

    import json

    body = json.dumps(COMMANDS).encode()
    request = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={
            "Authorization": f"Bot {bot_token}",
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://github.com, 1.0)",
        },
    )
    try:
        with urllib.request.urlopen(request) as response:
            print(response.read().decode())
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode()}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
