"""Errors the API reports to the caller, as opposed to faults in our own code."""


class RequestError(ValueError):
    """The request cannot be answered as asked; the message is written for the caller (HTTP 422).

    Any other ``ValueError`` that escapes an endpoint is a bug or bad build data: it is
    logged and answered with a 500 that does not show the message.
    """


class BackendUnavailable(RuntimeError):
    """The search engine did not answer (HTTP 503)."""
