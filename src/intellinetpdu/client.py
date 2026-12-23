"""HTTP client for the Intellinet 163682 IP smart PDU."""

import requests

from . import parsing
from ._auth import no_auth
from .errors import AuthenticationError, PDUConnectionError, PDUResponseError
from .models import NetworkConfig, Outlet, Status, SystemInfo, Thresholds

# Values of the "op" parameter on control_outlet.htm.
_OP_ON = 0
_OP_OFF = 1
_OP_CYCLE = 2


class PDU:
    """One PDU, addressed by the base URL of its web interface.

    Outlets are numbered 1-8, as the web interface labels them.
    """

    def __init__(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
    ):
        """The username and password may be left out if you only call get_status()."""
        #: Whether the PDU took the password the last time it was sent. None if never sent.
        self.password_accepted: bool | None = None
        self._url = url.rstrip("/")
        self._timeout = timeout
        self._session = requests.Session()
        self._has_credentials = username is not None and password is not None
        self._session.auth = (username, password) if self._has_credentials else no_auth
        self._status_needs_password = False

    def __enter__(self) -> "PDU":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    # Reading

    def get_status(self) -> Status:
        # The PDU normally serves status.xml to anyone, so the password is only sent if refused.
        if not self._status_needs_password:
            try:
                return parsing.parse_status(self._get("status.xml", auth=no_auth))
            except AuthenticationError:
                if not self._has_credentials:
                    raise
                self._status_needs_password = True
        return parsing.parse_status(self._get("status.xml"))

    def get_outlets(self, status: Status | None = None) -> list[Outlet]:
        """Pass a `status` you have already read to avoid fetching it again."""
        page = self._get("config_PDU.htm")
        return parsing.parse_outlets(page, (status or self.get_status()).outlets)

    def get_thresholds(self) -> Thresholds:
        return parsing.parse_thresholds(self._get("config_threshold.htm"))

    def get_system_info(self) -> SystemInfo:
        return parsing.parse_system_info(self._get("info_system.htm"))

    def get_network_config(self) -> NetworkConfig:
        return parsing.parse_network_config(self._get("config_network.htm"))

    # Settings

    def rename_outlet(self, outlet: int, name: str) -> None:
        """Change one outlet's name, then read the settings back to confirm it."""
        parsing.check_outlet_number(outlet)
        parsing.check_outlet_name(name)

        # The device saves a whole form, so send the other names and the delays unchanged.
        form = parsing.parse_outlet_form(self._get("config_PDU.htm"))
        form[f"otlt{outlet - 1}"] = name
        self._post("config_PDU.htm", form)

        if parsing.parse_outlet_form(self._get("config_PDU.htm")) != form:
            raise PDUResponseError("the PDU did not save the settings as sent; check them")

    # Control: these switch real power.

    def turn_on(self, *outlets: int) -> None:
        self._switch(_OP_ON, outlets)

    def turn_off(self, *outlets: int) -> None:
        self._switch(_OP_OFF, outlets)

    def cycle(self, *outlets: int) -> None:
        """Power the outlets off and back on, using the delays set on the device."""
        self._switch(_OP_CYCLE, outlets)

    def _switch(self, op: int, outlets: tuple[int, ...]) -> None:
        # Validate everything before sending, so a bad argument never switches anything.
        if not outlets:
            raise ValueError("name at least one outlet")
        for outlet in outlets:
            parsing.check_outlet_number(outlet)

        params: dict[str, object] = {f"outlet{n - 1}": 1 for n in sorted(set(outlets))}
        params |= {"op": op, "submit": "Anwenden"}
        self._get("control_outlet.htm", params)

    def _get(self, page: str, params: dict[str, object] | None = None, **kwargs) -> str:
        response = self._request("GET", page, params=params, **kwargs)
        # The device declares gb2312/gbk in its pages but not in the HTTP headers.
        return response.content.decode("gbk", errors="replace")

    def _post(self, page: str, form: dict[str, str]) -> None:
        data = {name: value.encode("gbk", errors="replace") for name, value in form.items()}
        # The device may answer a saved form with a redirect.
        self._request("POST", page, data=data, accept=(200, 302, 303))

    def _request(
        self, method: str, page: str, accept: tuple[int, ...] = (200,), **kwargs
    ) -> requests.Response:
        # No retries: repeating a control request could switch an outlet twice.
        try:
            response = self._session.request(
                method,
                f"{self._url}/{page}",
                timeout=self._timeout,
                allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException as error:
            raise PDUConnectionError(f"request for {page} failed: {error}") from error

        if self._has_credentials and kwargs.get("auth") is not no_auth:
            if response.status_code == 401:
                self.password_accepted = False
            elif response.status_code in accept:
                self.password_accepted = True
        if response.status_code == 401:
            raise AuthenticationError("the PDU rejected the username or password")
        if response.status_code not in accept:
            raise PDUResponseError(f"{page} returned HTTP {response.status_code}")
        return response
