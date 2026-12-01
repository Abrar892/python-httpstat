"""httpstat — zero-dependency HTTP(S) timing inspector.

Public API: :func:`fetch`, :class:`Result`, :class:`Hop`, :class:`Timing`,
:class:`HttpStatError`.
"""

from .client import HttpStatError, Hop, Result, Timing, fetch

__version__ = "1.0.0"
__all__ = ["fetch", "Result", "Hop", "Timing", "HttpStatError", "__version__"]
