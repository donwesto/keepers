"""Keepers: a local photo-library assistant."""

import os

# numpy's math library (OpenBLAS) runs on one thread. With its own worker threads, a
# fork -- every subprocess, e.g. exiftool reading a photo's metadata -- can wait forever
# for those workers to shut down while holding Python's interpreter lock, freezing the
# whole app (seen with the content search and training work running alongside). The
# app's matrix work is small; one thread costs nothing noticeable. Set before numpy is
# first imported (every app module imports this package first; so do scan workers).
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
