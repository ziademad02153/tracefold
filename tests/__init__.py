"""Tracefold automated regression tests."""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile

# Importing app.py opens the data folder: the tests get an empty one, never the projects saved on this computer.
_data = tempfile.mkdtemp(prefix='tracefold-tests-')
os.environ['TRACEFOLD_DATA_DIR'] = _data
os.environ.pop('DATABASE_URL', None)


@atexit.register
def _clean_up():
    if 'app' in sys.modules:
        sys.modules['app'].engine.dispose()  # Windows cannot delete a database that is still open.
    shutil.rmtree(_data, ignore_errors=True)


def image_ready(image):
    try:
        return subprocess.run(['docker', 'image', 'inspect', image], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
