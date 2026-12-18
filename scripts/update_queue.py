"""Durable work queues and OS locks shared by update scripts and the batch runner."""

from contextlib import contextmanager
import json
import os
from pathlib import Path

from process_limits import atomic_json_write

PENDING_EXIT = 75
BUSY_EXIT = 73


class UpdateBusy(Exception):
    pass


@contextmanager
def update_lock(path):
    """Release ownership automatically even when a process is forcibly stopped."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise UpdateBusy(f"Another update owns {path}") from error
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def queue_path(script):
    script = Path(script).resolve()
    return script.parent.parent / "masterdata" / "pending" / (script.stem + ".json")


class UpdateQueue:
    def __init__(self, path, outputs=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state.get("version") != 1:
                raise ValueError(f"Unsupported queue version: {self.path}")
        else:
            self.state = {"version": 1, "outputs": outputs, "items": [], "sources": []}
        if outputs is not None and self.state["outputs"] != outputs:
            raise ValueError(f"Output settings changed while work is pending: {self.path}")

    @property
    def attempt_path(self):
        return self.path.with_suffix(".attempt.json")

    @property
    def pending(self):
        return len(self.state["sources"]) + sum(
            item["stage"] not in ("done", "rejected") for item in self.state["items"]
        )

    def save(self):
        atomic_json_write(self.path, self.state)

    def add(self, rows, mode):
        known = {item["row"]["link"] for item in self.state["items"]}
        for row in rows:
            link = row.get("link") or row.get("url")
            if not link or link in known:
                continue
            row = dict(row, link=link)
            self.state["items"].append({"row": row, "mode": mode, "stage": "review"})
            known.add(link)
        self.save()

    def recover_attempt(self):
        """A killed article worker retains its latest body or feed fallback."""
        active = self.state.get("active_url")
        if active and self.attempt_path.exists():
            result = json.loads(self.attempt_path.read_text(encoding="utf-8"))["article"]
            if result.get("url") != active:
                raise ValueError("Article checkpoint does not match its queued URL")
            for item in self.state["items"]:
                if item["row"]["link"] == active and item["stage"] == "article":
                    item["result"] = result
                    item["stage"] = "sentiment" if self.state["outputs"].get("sentiment") else "done"
                    if item['row'].get('tricare_quality'):
                        item['stage'] = 'quality_review'
            self.state.pop("active_url", None)
            self.save()
            self.attempt_path.unlink()
            print(f"Recovered interrupted article: {active}", flush=True)

    def clear_if_finished(self):
        if not self.state["items"] and not self.state["sources"]:
            self.path.unlink(missing_ok=True)
            self.attempt_path.unlink(missing_ok=True)
