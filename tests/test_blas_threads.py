"""numpy's OpenBLAS must run without worker threads: they can deadlock a fork (any
subprocess, e.g. exiftool) and freeze the app -- see app/__init__.py."""

import subprocess
import sys


def test_openblas_has_one_thread_once_the_app_is_imported():
    code = "import app, numpy, os; print(os.environ['OPENBLAS_NUM_THREADS'])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "1"
