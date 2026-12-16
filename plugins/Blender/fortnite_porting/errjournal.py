"""Python tracebacks appended to a local error journal (one JSON line each) that a nightly check reads.

Active only where the journal's folder exists (Documents/Claude/.journal) or CLAUDE_ERROR_JOURNAL names a file, so a
copy shipped inside an add-on does nothing on other machines. install(source) once per add-on: the first call wraps
sys.stderr (Blender prints operator, draw, handler and timer errors there) and the exception hooks; later calls only
add their source name. Master copy: fpfork-private/bench/errjournal.py (copies live in the add-ons)."""
import json
import os
import sys
import threading
import time

_KEY = "_claude_error_journal"


def journal_path():
    env = os.environ.get("CLAUDE_ERROR_JOURNAL")
    if env:
        return env
    folder = os.path.join(os.path.expanduser("~"), "Documents", "Claude", ".journal")
    return os.path.join(folder, "errors.jsonl") if os.path.isdir(folder) else None


def write(source, kind, text):
    path = journal_path()
    if not path:
        return
    line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "source": source, "pid": os.getpid(),
                       "exe": os.path.basename(sys.executable), "kind": kind, "text": text[-6000:]})
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


class _Tee:
    """Passes everything through; a "Traceback (most recent call last):" block is also written to the journal."""

    def __init__(self, inner, state):
        self._inner, self._state, self._buf, self._block = inner, state, "", None

    def write(self, s):
        try:
            self._scan(s)
        except Exception:
            pass
        return self._inner.write(s)

    def _scan(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if self._block is None:
                if line.startswith("Traceback (most recent call last):"):
                    self._block = [line]
                continue
            self._block.append(line)
            if line and not line.startswith((" ", "\t", "Traceback", "During handling", "The above exception")):
                write(self._state["source"], "traceback", "\n".join(self._block))
                self._block = None

    def __getattr__(self, name):
        return getattr(self._inner, name)


def install(source):
    state = getattr(sys, _KEY, None)
    if state is not None:
        if source not in state["source"].split("+"):
            state["source"] += "+" + source
        return
    state = {"source": source}
    setattr(sys, _KEY, state)
    if sys.stderr is not None:
        sys.stderr = _Tee(sys.stderr, state)
    old_thread = threading.excepthook

    def thread_hook(args):
        import traceback
        write(state["source"], "thread", "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
        old_thread(args)
    threading.excepthook = thread_hook
