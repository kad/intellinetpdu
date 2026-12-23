"""Describe a failure for the debug log without risking a secret.

The message of a `requests` error can quote a URL or a header value, so only
exception class names and error codes are kept.
"""

import errno
import traceback


def cause_chain(error: BaseException) -> str:
    """`ConnectionError > MaxRetryError > NewConnectionError > gaierror[EAI_NONAME]`."""
    names: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        name = type(current).__name__
        code = getattr(current, "errno", None)
        if isinstance(code, int) and code in errno.errorcode:
            name += f"[{errno.errorcode[code]}]"
        names.append(name)
        current = current.__cause__ or current.__context__
    return " > ".join(names)


def frames(error: BaseException) -> str:
    """The call stack of an error, without its message."""
    return "".join(traceback.format_tb(error.__traceback__)).rstrip()
