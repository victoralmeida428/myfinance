"""Application-level errors raised by infrastructure adapters."""


class ProviderError(Exception):
    """Raised when an external provider call fails."""


class ApplicationError(Exception):
    """Base class for errors surfaced by application use cases."""


class InvalidDateReference(ApplicationError):
    """Raised when a date reference cannot be resolved to a concrete day."""


class ToolInvocationError(ApplicationError):
    """Raised when a tool call names an unknown tool or carries bad arguments.

    Callers in an agent loop should hand the message back to the model as the
    content of a ``tool`` reply instead of aborting, so it can correct itself.
    """
