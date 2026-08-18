"""Answering layer.

Depends on `app.router` for the routing decision and is the only module that
calls the answering model. The dependency is one-way by design.
"""

from app.chat.dispatcher import DispatchError, Dispatcher

__all__ = ["DispatchError", "Dispatcher"]
