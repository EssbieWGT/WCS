"""Run updates sequentially with elapsed-time and silence limits."""

import argparse
import codecs
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from process_limits import start_process, stop_process_tree, release_process
from update_queue import queue_path, update_lock, UpdateBusy, PENDING_EXIT, BUSY_EXIT

SCRIPTS = [
    "tricare.py", "cef.py", "immigration.py",
    "stateNews.py", "c2es.py", "epn.py", "nflps.py",
    "krantz.py", "gitPush.py",
]


class LiveLog:
    """Mirror each output chunk to the console and a flushed, readable log."""

    def __init__(self, console, logfile, lock):
        self.console = console
        self.logfile = logfile
        self.lock = lock

    @property
    def encoding(self):
        return self.console.encoding

    def isatty(self):
        return False

    def fileno(self):
        return self.console.fileno()

    def write(self, value):
        with self.lock:
            self.logfile.write(value)
            self.logfile.flush()
            self.console.write(value)
            self.console.flush()
        return len(value)

    def flush(self):
        with self.lock:
            self.logfile.flush()
            self.console.flush()


@contextmanager
def live_logging(path):
    if path is None:
        yield
        return
    previous_stdout, previous_stderr = sys.stdout, sys.stderr
    with open(path, "a", encoding="utf-8", newline="") as logfile:
        lock = threading.RLock()
        sys.stdout = LiveLog(previous_stdout, logfile, lock)
        sys.stderr = LiveLog(previous_stderr, logfile, lock)
        try:
            yield
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            sys.stdout, sys.stderr = previous_stdout, previous_stderr


def log(message):
    print(f"[{datetime.now().astimezone().isoformat()}] {message}", flush=True)


def run_command(command, timeout, idle_timeout, *, env_overrides=None):
    environment = os.environ.copy()
    environment.update(
        PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
        GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=15",
    )
    environment.update(env_overrides or {})
    process = start_process(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env=environment,
    )
    output = queue.Queue()

    def read_output():
        try:
            while True:
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    break
                output.put(chunk)
        finally:
            output.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    started = last_output = time.monotonic()
    next_heartbeat = started + 30
    stream_closed = False
    try:
        while True:
            now = time.monotonic()
            if process.poll() is not None:
                release_process(process)
            if process.poll() is not None and stream_closed:
                sys.stdout.write(decoder.decode(b"", final=True))
                sys.stdout.flush()
                return process.returncode, None
            reason = None
            if now - started >= timeout:
                reason = f"elapsed-time limit ({timeout:.1f}s)"
            elif now - last_output >= idle_timeout:
                reason = f"no output for {idle_timeout:.1f}s"
            if reason:
                log(f"TIMEOUT: {reason}; stopping PID {process.pid} and its children")
                stop_process_tree(process)
                return 124, reason
            if now >= next_heartbeat:
                log(f"Still running PID {process.pid}: elapsed={now - started:.1f}s, silent={now - last_output:.1f}s")
                next_heartbeat = now + 30
            try:
                chunk = output.get(timeout=min(0.2, max(0.001, timeout - (now - started))))
            except queue.Empty:
                continue
            if chunk is None:
                stream_closed = True
            else:
                last_output = time.monotonic()
                sys.stdout.write(decoder.decode(chunk))
                sys.stdout.flush()
    except BaseException:
        stop_process_tree(process)
        raise
    finally:
        release_process(process)
        reader.join(timeout=2)
        if not reader.is_alive():
            process.stdout.close()


def run_scripts(scripts, script_timeout=600, idle_timeout=180, run_timeout=2700):
    started = time.monotonic()
    scripts = [Path(script) for script in scripts]
    failures = {}
    publication = next((script for script in scripts if script.name == "gitPush.py"), None)
    pending = []

    def remaining():
        return max(0, run_timeout - (time.monotonic() - started))

    def run_step(script, timeout, *, resume=False):
        phase = "RESUME" if resume else "START"
        step_started = time.monotonic()
        # Leave time for a cooperative save, while retaining a hard deadline
        # for calls that hang or ignore their own timeout.
        work_seconds = max(0, timeout - min(30, timeout * 0.2))
        environment = {"WCS_WORK_DEADLINE": str(time.time() + work_seconds),
                       "WCS_RESUME_ONLY": "1" if resume else "0"}
        log(f"{phase} {script} deadline={timeout:.1f}s silence_limit={idle_timeout}s")
        try:
            code, reason = run_command(
                [sys.executable, "-u", str(script)], timeout, idle_timeout,
                env_overrides=environment,
            )
        except Exception as error:
            code, reason = 1, str(error)
        log(f"END {script} elapsed={time.monotonic() - step_started:.1f}s exit={code}")
        checkpoint = queue_path(script)
        if code not in (0, PENDING_EXIT, BUSY_EXIT) and checkpoint.exists():
            # The child may have been forcibly killed. Recover its durable
            # results in a new process before moving on to publication.
            recovery_timeout = min(60, remaining())
            if recovery_timeout > 0:
                log(f"RECOVER {script}: saving checkpointed results")
                try:
                    recovery_code, recovery_reason = run_command(
                        [sys.executable, "-u", str(Path(__file__).with_name("resumable_updates.py")),
                         "--flush", str(checkpoint)], recovery_timeout, idle_timeout,
                        env_overrides={"WCS_RESUME_ONLY": "1"},
                    )
                except Exception as error:
                    recovery_code, recovery_reason = 1, str(error)
                if recovery_code:
                    reason = f"{reason or code}; recovery failed: {recovery_reason or recovery_code}"
                elif code == 124 and not checkpoint.exists():
                    code, reason = 0, None
        if code:
            failures[script] = reason or ("work remains queued" if code == PENDING_EXIT else f"exit code {code}")
            log(f"Continuing after {'deferral' if code == PENDING_EXIT else 'failure'} in {script}")
        else:
            failures.pop(script, None)
        return code

    for index, script in enumerate(scripts):
        # Reserve publication after the first pass, and another push after
        # continuation. Recovery time is charged to this same batch budget.
        available = remaining() - (min(120, run_timeout * 0.1) if publication else 0)
        timeout = min(script_timeout, max(0, available) / (len(scripts) - index))
        if script == publication:
            timeout = min(remaining(), 120)
        if timeout <= 0:
            failures[script] = "run budget exhausted"
            log(f"SKIPPED {script}: run budget exhausted")
            continue
        code = run_step(script, timeout)
        if script != publication and code != BUSY_EXIT and queue_path(script).exists():
            pending.append(script)

    resumed = False
    while pending:
        next_round = []
        for index, script in enumerate(pending):
            # Keep 120 seconds for publishing continuation results, and allow
            # a useful work slice instead of launching near the hourly cutoff.
            available = remaining() - (120 if publication else 0)
            timeout = min(script_timeout, max(0, available) / (len(pending) - index))
            if timeout < 10:
                log(f"DEFER {script}: remaining work retained for the next hourly run")
                continue
            checkpoint = queue_path(script)
            if not checkpoint.exists():
                continue
            before = checkpoint.read_bytes()
            resumed = True
            code = run_step(script, timeout, resume=True)
            if checkpoint.exists():
                failures.setdefault(script, "work remains queued")
                if code != BUSY_EXIT and checkpoint.read_bytes() != before:
                    next_round.append(script)
                else:
                    log(f"DEFER {script}: no queue progress; retry on the next hourly run")
        pending = next_round
    if resumed and publication:
        timeout = min(120, remaining())
        if timeout > 0:
            log("Publishing results saved during continuation")
            run_step(publication, timeout)
        else:
            failures[publication] = "no time to publish continuation results"
    log(f"Run finished: steps={len(scripts)}, failures={len(failures)}, elapsed={time.monotonic() - started:.1f}s")
    for script, reason in failures.items():
        log(f"FAILED {script}: {reason}")
    return 1 if failures else 0


def positive_seconds(value):
    seconds = float(value)
    if not 0 < seconds < float("inf"):
        raise argparse.ArgumentTypeError("deadline must be positive and finite")
    return seconds


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script-timeout", type=positive_seconds, default=600)
    parser.add_argument("--idle-timeout", type=positive_seconds, default=180)
    parser.add_argument("--run-timeout", type=positive_seconds, default=2700)
    parser.add_argument("--log-file", type=Path, help="append and flush output here as it arrives")
    args = parser.parse_args()
    scripts_directory = Path(__file__).resolve().parent
    os.chdir(scripts_directory.parent)
    with live_logging(args.log_file):
        try:
            with update_lock(scripts_directory.parent / "masterdata" / "pending" / "batch.lock"):
                result = run_scripts(
                    [scripts_directory / script for script in SCRIPTS],
                    script_timeout=args.script_timeout, idle_timeout=args.idle_timeout,
                    run_timeout=args.run_timeout,
                )
        except UpdateBusy as error:
            log(str(error))
            result = BUSY_EXIT
    sys.exit(result)
