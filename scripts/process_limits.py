"""Process isolation for operations whose library timeouts may not cover cleanup."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


class _WindowsJob:
    """Keep child ownership in the kernel, without process enumeration."""

    def __init__(self, process):
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.SetInformationJobObject.restype = wintypes.BOOL
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        try:
            if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def start_process(command, **options):
    process = subprocess.Popen(command, **options, **process_options())
    if os.name == "nt":
        try:
            process._wcs_job = _WindowsJob(process)
        except BaseException:
            process.kill()
            process.wait(timeout=10)
            raise
    return process


def release_process(process):
    job = getattr(process, "_wcs_job", None)
    if job is not None:
        job.close()


def atomic_json_write(filepath, value):
    """Publish a complete JSON file with a same-directory replacement."""
    path = Path(filepath).resolve()
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=path.name + ".", suffix=".tmp", delete=False,
        ) as handle:
            temporary_path = handle.name
            json.dump(value, handle)
        os.replace(temporary_path, path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)


def process_options():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def stop_process_tree(process):
    """Stop only this worker and its children, including browser subprocesses."""
    if os.name == "nt":
        job = getattr(process, "_wcs_job", None)
        if job is not None:
            job.close()
            process.wait(timeout=10)
            return
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            pass
        finally:
            if process.poll() is None:
                process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=10)


def run_worker(operation, payload, timeout, *, worker_path=None, checkpoint_path=None):
    """Bound startup, network I/O, extraction and cleanup by elapsed time."""
    if checkpoint_path is not None:
        return _run_worker(operation, payload, timeout, Path(checkpoint_path), worker_path)
    with tempfile.TemporaryDirectory(prefix="wcs-worker-") as directory:
        assert Path(directory).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
        checkpoint_path = Path(directory) / "checkpoint.json"
        return _run_worker(operation, payload, timeout, checkpoint_path, worker_path)


def _run_worker(operation, payload, timeout, checkpoint_path, worker_path):
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    process = start_process(
        [sys.executable, "-u", str(worker_path or Path(__file__).with_name("bounded_worker.py")),
         operation, str(checkpoint_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        # Keep progress visible while stdout carries the machine-readable result.
        stderr=None, env=environment,
    )
    try:
        deadline = time.monotonic() + timeout
        input_data = json.dumps(payload).encode("utf-8")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                output, _ = process.communicate(input_data, timeout=min(0.25, remaining))
                break
            except subprocess.TimeoutExpired:
                input_data = None
                if process.poll() is not None:
                    # A descendant can keep stdout open after the worker has exited.
                    # Release the owned job before waiting for the pipe's EOF.
                    if os.name == "nt":
                        release_process(process)
                    else:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
        if process.returncode:
            raise RuntimeError(f"{operation} worker exited with code {process.returncode}")
        return json.loads(output.decode("utf-8"))
    except subprocess.TimeoutExpired as error:
        stop_process_tree(process)
        print(f"{operation} worker exceeded {timeout}s; stopped its process tree.", flush=True)
        if checkpoint_path.exists():
            result = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            result["timed_out"] = True
            return result
        raise TimeoutError(f"{operation} exceeded its {timeout}s deadline") from error
    except BaseException:
        stop_process_tree(process)
        raise
    finally:
        release_process(process)
        for pipe in (process.stdin, process.stdout):
            pipe.close()


def run_command(command, timeout):
    """Supervise only the command started here; keep its console output visible."""
    started = time.monotonic()
    process = start_process(command)
    print(f"Collector PID={process.pid}, deadline={timeout}s: {' '.join(command)}", flush=True)
    try:
        while True:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                return process.wait(timeout=min(30, remaining))
            except subprocess.TimeoutExpired:
                if time.monotonic() - started >= timeout:
                    raise
                print(f"Collector PID={process.pid} still running; elapsed={time.monotonic() - started:.1f}s.", flush=True)
    except subprocess.TimeoutExpired:
        stop_process_tree(process)
        print(f"Collector PID={process.pid} exceeded {timeout}s; stopped its process tree.", flush=True)
        return 124
    except BaseException:
        stop_process_tree(process)
        raise
    finally:
        release_process(process)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("script")
    arguments = parser.parse_args()
    if arguments.timeout <= 0:
        parser.error("timeout must be positive")
    sys.exit(run_command([sys.executable, "-u", arguments.script], arguments.timeout))
