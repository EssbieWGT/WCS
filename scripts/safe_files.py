"""Replace complete files so a stopped update leaves the previous data intact."""

from contextlib import contextmanager
import os
import tempfile


@contextmanager
def atomic_text_file(path, encoding="utf-8", newline=None):
    target = os.path.abspath(path)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding=encoding, newline=newline,
            dir=os.path.dirname(target), prefix=os.path.basename(target) + ".",
            suffix=".tmp", delete=False,
        ) as handle:
            temporary_path = handle.name
            yield handle
        os.replace(temporary_path, target)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)


def write_csv_atomic(dataframe, path):
    with atomic_text_file(path, encoding="utf-8-sig", newline="") as handle:
        dataframe.to_csv(handle, index=False)
