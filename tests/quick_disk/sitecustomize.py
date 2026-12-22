"""For the programs that tests start (tests/__init__.py puts this folder into their PYTHONPATH; Python imports `sitecustomize` by itself): no waiting for the real disk."""
import os

os.fsync = lambda fd: None
