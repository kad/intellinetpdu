"""Stop requests from finding credentials on its own."""

import requests


def no_auth(request: requests.PreparedRequest) -> requests.PreparedRequest:
    """Use as `session.auth` when there are no credentials.

    Without it requests reads ~/.netrc or the URL's user:password. Turning off
    `trust_env` would also lose REQUESTS_CA_BUNDLE and proxy settings.
    """
    return request
