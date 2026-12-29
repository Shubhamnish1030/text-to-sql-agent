"""A log of the questions that were asked, one JSON object per line.

The file is plain JSON Lines, so it can be searched with grep or loaded with
any tool. It keeps the question, the answer and the SQL, not the result rows:
those can be large, and they can be had again by running the SQL.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def history_entry(res, database: str, when: datetime | None = None) -> dict[str, Any]:
    """What is kept about one answered question (``res`` is an AgentResult)."""
    when = when or datetime.now().astimezone()
    return {
        "time": when.isoformat(timespec="seconds"),
        "database": database,
        "question": res.question,
        "ok": res.ok,
        "answer": res.answer,
        "sql": res.sql,
        "rows": len(res.result.rows) if res.result else None,
        "model_calls": res.turns,
        "input_tokens": res.input_tokens,
        "output_tokens": res.output_tokens,
    }


def append_history(path: str | Path, res, database: str, when: datetime | None = None) -> None:
    """Add one question to the end of the history file, creating the file and its folder if needed."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(history_entry(res, database, when), ensure_ascii=False) + "\n")
