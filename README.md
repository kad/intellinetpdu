# intellinetpdu

Python API for the Intellinet 163682 IP smart PDU (8 outlets). It talks to the
device's web interface over HTTP.

See the [manufacturer's product page](https://intellinetsolutions.com/products/intellinet-en-19-intelligent-8-port-pdu-163682)
or the [device overview](docs/product.md).

## Command line

Install the `intellinetpdu` command from a checkout of this repository:

```sh
uv tool install .   # or: make tool-install
```

It reads the device URL and credentials from the environment:

```sh
export INTELLINETPDU_URL=http://localhost:8100
export INTELLINETPDU_USERNAME='<YOUR_USERNAME>'
export INTELLINETPDU_PASSWORD='<YOUR_PASSWORD>'

intellinetpdu status         # sensors and outlet states
intellinetpdu sensors        # current, temperature, humidity, alarm state
intellinetpdu outlets        # state and name of every outlet
intellinetpdu outlets 1 4    # only outlets 1 and 4
intellinetpdu rename 4 NAS   # change an outlet's name
intellinetpdu on 4           # switch on
intellinetpdu off 4 8        # switch off
intellinetpdu cycle 4        # power-cycle
```

`status` and `sensors` need only the URL, no username or password.

`--url` overrides `INTELLINETPDU_URL`. The exit code is 0 on success, 1 if the
device could not be queried or controlled, and 2 for invalid usage. As with the
library, `on`, `off` and `cycle` report that the command was sent; run `outlets`
to confirm the result.

### Env files

If the directory you run the command in has a `.env` file, settings are read from
it. To get started, copy the example and fill it in:

```sh
cp .env.example .env
intellinetpdu sensors
```

Use `--env-file PATH` to read a different file instead. Values in the file take
precedence over environment variables, and `--url` takes precedence over both.
This means the directory you are in can decide which PDU gets switched, and a
`.env` from someone else can send your exported credentials to their URL.

Lines are `KEY=VALUE`; blank lines, `#` comment lines, a leading `export` and
surrounding quotes are accepted. `.env` files are ignored by git.

## Standalone executable

```sh
make zipapp   # writes dist/intellinetpdu.pyz
```

This is a [zipapp](https://docs.python.org/3/library/zipapp.html): one executable
file containing the CLI and its dependencies. Copy it anywhere that has Python
3.10 or newer as `python3`; nothing needs to be installed.

```sh
./intellinetpdu.pyz sensors
```

It takes the same commands and environment variables as above.

## Python usage

```python
from intellinetpdu import PDU

with PDU("http://localhost:8100", "<YOUR_USERNAME>", "<YOUR_PASSWORD>") as pdu:
    status = pdu.get_status()
    print(status.current, status.temperature, status.humidity, status.alarm)

    for outlet in pdu.get_outlets():
        print(outlet.number, outlet.name, "on" if outlet.is_on else "off")
```

| Method | Returns |
| --- | --- |
| `get_status()` | current (A), temperature (°C), humidity (%), alarm state, outlet states |
| `get_outlets()` | name, state and on/off delays for each outlet |
| `get_thresholds()` | warning and overload limits |
| `get_system_info()` | model, firmware, MAC, system name, administrator, location |
| `get_network_config()` | hostname, addresses, DHCP, DNS |
| `rename_outlet(outlet, name)` | changes an outlet's name and confirms it was saved |
| `turn_on(*outlets)` | switches outlets on |
| `turn_off(*outlets)` | switches outlets off |
| `cycle(*outlets)` | power-cycles outlets |

Outlets are numbered 1-8. All errors derive from `PDUError`; invalid outlet
numbers raise `ValueError` before anything is sent.

## Switching outlets

The control methods have been tested only against a fake PDU, never against the
real device. Try them first on an outlet with nothing important plugged in.

A control method returning normally means the device answered HTTP 200, not that
the outlet has changed. The device applies its on/off delays, so read
`get_status()` afterwards to confirm. If a control request fails or times out,
the outlet state is unknown; requests are never retried automatically.

The PDU uses HTTP Basic auth without TLS, so keep it on a trusted network. It
also serves sensor readings and outlet states (`status.xml`) without any
password. `get_status()`, `intellinetpdu status` and `intellinetpdu sensors`
therefore succeed even with wrong credentials; don't use them to check a password.

## Renaming outlets

Names are 1-11 printable ASCII characters, without `<`, `>`, `"` or `&`. The
device saves its outlet settings as one form, so a rename resends the other names
and all on/off delays unchanged, then reads them back. Renaming has been tested
only against the fake PDU.

## Limits

- The device shows voltage thresholds but no live voltage reading.
- Outlet names are the only setting that can be changed, not delays, thresholds,
  users or network.

## Development

```sh
make install  # set up the virtualenv
make check    # lint, format check and tests
make format   # fix formatting
make          # list all targets
```

Tests run against a local fake PDU serving pages captured from the device, so
they need no hardware and switch nothing.

## License

[MIT](LICENSE)
