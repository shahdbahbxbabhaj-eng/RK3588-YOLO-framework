"""Offline tooling: dataset intake, training, export and compilation.

The three submodules are imported eagerly so `rkaim.train.prepare.audit(...)` works
from the CLI; heavy third-party imports (ultralytics, rknn) stay inside functions.
"""

from . import convert, fit, prepare

__all__ = ["prepare", "fit", "convert"]
