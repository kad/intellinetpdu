"""Exceptions raised by intellinetpdu."""


class PDUError(Exception):
    """Base class for all intellinetpdu errors."""


class PDUConnectionError(PDUError):
    """The device could not be reached or did not answer in time."""


class AuthenticationError(PDUError):
    """The device rejected the username or password."""


class PDUResponseError(PDUError):
    """The device answered with an HTTP error or an unrecognised page."""
