"""One fetch/score at a time, whether started from the web app, the widget, or a terminal."""

import fcntl
import os
from contextlib import contextmanager

from . import db

LOCK_PATH = os.path.join(db.DATA, "run.lock")


class Busy(Exception):
    pass


@contextmanager
def run_lock():
    os.makedirs(db.DATA, exist_ok=True)
    f = open(LOCK_PATH, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise Busy("another fetch or score is already running") from None
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def is_running():
    try:
        with run_lock():
            return False
    except Busy:
        return True
