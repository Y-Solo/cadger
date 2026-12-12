"""Structured logging: one line per event, always timestamped.

Everything the controller logs has to survive being read inside journald, where a
multi-line message is split into confusing fragments. The formatter therefore
keeps each record on a single line, and setup() is idempotent so importing the
package or reloading during tests never stacks handlers.
"""
import logging

_FORMAT = "%(asctime)s [cadger] %(levelname)s %(name)s %(message)s"
_configured = False


def setup(level=logging.INFO):
    """Install the single-line formatter on the root logger, once."""
    global _configured
    root = logging.getLogger()
    if not _configured:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(_FORMAT))
        root.handlers[:] = [handler]
        root.setLevel(level)
        _configured = True
    return root


def get_logger(name):
    return logging.getLogger(name)
