"""What the agents did, for the eval log: prints {"run_log": ..., "sessions": {name: transcript}}.

On a Claude plan the agents' calls do not go through Inspect, so their transcripts come from
the sessions Claude Code saves. The plan token is blanked out wherever an agent printed it.
"""

import json
import os
import sys
from pathlib import Path

BLOCK = 4000  # characters kept of each message or tool result


def render(entry: dict) -> list[str]:
    message = entry.get("message") or {}
    content = message.get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
    lines = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            text = block["text"]
        elif kind == "tool_use":
            text = f"{block['name']} {json.dumps(block['input'])}"
        elif kind == "tool_result":
            text = block["content"] if isinstance(block.get("content"), str) else json.dumps(block.get("content"))
        else:
            continue
        lines.append(f"[{message.get('role')} {kind}] {text[:BLOCK]}")
    return lines


def main(run_log: str) -> None:
    sessions = {}
    for path in sorted((Path.home() / ".claude" / "projects").rglob("*.jsonl"), key=lambda p: p.stat().st_mtime):
        entries = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        lines = [line for entry in entries if entry.get("type") in ("user", "assistant") for line in render(entry)]
        if lines:
            sessions[f"{path.parent.name}/{path.stem}"] = "\n\n".join(lines)
    log = Path(run_log)
    output = json.dumps({"run_log": log.read_text()[-20000:] if log.exists() else "", "sessions": sessions})
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    print(output.replace(token, "[plan token]") if token else output)


if __name__ == "__main__":
    main(sys.argv[1])
