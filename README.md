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

intellinetpdu info           # everything: readings, outlets, limits, device and network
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

### Config file

Settings can live in a TOML file, found at `$XDG_CONFIG_HOME/intellinetpdu/config.toml`
or `~/.config/intellinetpdu/config.toml`. `-c/--config PATH` uses another file, and a file
that is missing or invalid is an error. Start from [config.example.toml](config.example.toml):

```toml
[[pdu]]
name = "rack1"
url = "http://pdu1.example.com"
username = "admin"
password = "<YOUR_PASSWORD>"           # or password_file = "rack1-password"

[export]
listen = "127.0.0.1:16368"

[otlp]
endpoint = "https://collector.example.com:4318"

[mqtt]
url = "mqtts://broker.example.com"
username = "homeassistant"
password_file = "mqtt-password"
```

Flags override environment variables and the `.env` file, which override the config file.
The file may hold several PDUs. Pick one with `-p/--pdu NAME` instead of `--url`; with a
single PDU in the file it is the default, and with several you must choose:

```sh
intellinetpdu -p rack1 outlets
intellinetpdu -p rack2 on 4
intellinetpdu export               # all configured PDUs, MQTT and OTLP from the file
```

`INTELLINETPDU_URL` and `--url` still select one PDU, with credentials from
`INTELLINETPDU_USERNAME` and `INTELLINETPDU_PASSWORD`. Those variables never replace the
credentials of a PDU named in the file. The PDUs of a file named with `-c` are the
exception to the order above: `INTELLINETPDU_URL`, whether exported or from `.env` or
`--env-file`, does not replace them. A one-shot command given `--url` uses that URL
instead, while `export` rejects `--url` together with such a file. `INTELLINETPDU_URL`
and `--url` do replace the PDUs of the default file.

A secret from the file is never sent to a server it was not written for. If the
environment or a flag sets another OTLP endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`,
`..._METRICS_ENDPOINT`) or MQTT broker (`INTELLINETPDU_MQTT_URL`, `--mqtt`), the file's
token, headers and broker credentials are ignored. Setting only some credentials in the
environment (for example `INTELLINETPDU_MQTT_PASSWORD_FILE`) replaces the file's whole
credential group but keeps its URL.

An `Authorization` header set in the environment's OTLP headers also wins over the file's
`token` or `token_file`.

`--pdu` does not apply to `export`, which always reads every configured PDU.

Passwords can be written in the file (`password`, `token`, header values) or kept in
separate files (`password_file`, `token_file`; relative paths are read from the config
file's directory, or `$CREDENTIALS_DIRECTORY`). If the file holds an inline secret and
other users can read it, the command warns on stderr and tells you to run
`chmod 600`. URLs in the file must not
contain credentials: use `username` and `password` for a PDU or MQTT, and `token` or
`headers` for OTLP. Passwords in separate
files are not checked.

Short flags: `-u --url`, `-p --pdu`, `-c --config`, `-e --env-file`, `-i --interval`,
`-l --listen`, `-m --mqtt`, `-v --verbose`.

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

## Exporting metrics

`intellinetpdu export` sends readings to an OpenTelemetry collector over
OTLP/HTTP (JSON).

```sh
export OTEL_EXPORTER_OTLP_ENDPOINT=https://collector.example.com:4318
intellinetpdu export --once          # one reading, for cron or a timer
```

`--once` exits 0 only if every PDU was read and every push was accepted. It handles
at most 32 PDUs; use the continuous mode for more.

Without `--once` it keeps running until SIGTERM or SIGINT, reading every
`--interval` seconds (default 30, minimum 5):

```sh
intellinetpdu export                            # push continuously
intellinetpdu export --listen 127.0.0.1:16368    # also serve /metrics and /health
```

`--listen` also works without a collector, for Prometheus-style scraping.

Logs go to stderr. By default a failure is logged once when it starts and again
when it ends, with only the kind of error (`Timeout`, `HTTP 401`). To see why a
read or push fails, or to confirm that they succeed, add `-v` (or set
`INTELLINETPDU_LOG_LEVEL=debug`). That logs every read and push, every repeated
failure with its cause (for example `ConnectionError > ... > gaierror[EAI_NONAME]`),
the collector's host and port, and a summary of its reply (media type, size and
whether it rejected points), not the reply itself. Passwords, tokens and URL
paths are never logged. A warning from the collector (`errorMessage`) is shown
with any configured secret removed.

- `/metrics` returns the latest readings in the Prometheus text format. A scrape
  never contacts the PDU. It answers 503 until the first read has finished.
- `/health` answers 200 as long as the exporter keeps polling, and 503 if a poll
  loop has stalled. An unreachable PDU or collector does not make it fail,
  because a restart would not help; watch `intellinetpdu_up` for that. The JSON
  body shows the last read and push results.

Neither endpoint has authentication or TLS. Listen on `127.0.0.1` unless the
network is trusted.

It needs no PDU password. If you give one (`INTELLINETPDU_USERNAME` and
`INTELLINETPDU_PASSWORD`, or per PDU in the config file), it is used to read the
PDU's MAC address, firmware, model, location and configured limits. Readings are
still fetched without it, unless the PDU refuses.

### Several PDUs

`--config pdus.toml` replaces `INTELLINETPDU_URL`, or put the same `[[pdu]]` tables in the
[config file](#config-file):

```toml
[[pdu]]
name = "rack1"
url = "http://pdu1.example.com"

[[pdu]]
name = "rack2"
url = "http://pdu2.example.com"
username = "monitor"
password_file = "rack2-password"   # next to this file, or in $CREDENTIALS_DIRECTORY
host_id = "asset-42"               # optional, instead of the MAC
```

`name` may hold letters, digits, `_`, `.` and `-`.

### Collector settings

| Variable | Meaning |
| --- | --- |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | base URL; `/v1/metrics` is appended |
| `OTEL_EXPORTER_OTLP_METRICS_ENDPOINT` | full URL, used as is |
| `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_EXPORTER_OTLP_METRICS_HEADERS` | `key=value,...` |
| `OTEL_EXPORTER_OTLP_TIMEOUT` | milliseconds, default 10000 |
| `INTELLINETPDU_OTLP_TOKEN_FILE` | file holding a token, sent as `Authorization: Bearer` |
| `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` | added to the resource |

The token is only read from a file, so it never shows in the process list. TLS
certificates are checked against the bundle `requests` uses;
`REQUESTS_CA_BUNDLE` overrides it. A failed push is logged and dropped.

**Proxies:** the usual `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` variables are
honoured (set them in the environment, not in `.env`). They also apply to the
requests to the PDU, so set only `HTTPS_PROXY`, or list your PDUs in `NO_PROXY`,
to keep PDU traffic, and any PDU password, away from the proxy.

### Metrics

| Name | Unit | Attributes | Value |
| --- | --- | --- | --- |
| `hw.host.ambient_temperature` | `Cel` | | temperature |
| `hw.status` | `1` | `hw.type=enclosure`, `hw.state=ok/degraded/failed` | 1 for the current state |
| `intellinetpdu.current` | `A` | | total load |
| `intellinetpdu.relative_humidity` | `1` | | 0 to 1 |
| `intellinetpdu.outlet.on` | `{state}` | `intellinetpdu.outlet=1..8` | 1 on, 0 off |
| `intellinetpdu.alarm` | `{state}` | `intellinetpdu.alarm.type` | 1 for the current alarm |
| `intellinetpdu.up` | `{state}` | | 1 if the last read worked |
| `intellinetpdu.authorization` | `{state}` | `intellinetpdu.authorization.state=ok/failed/none` | 1 for the current state |
| `intellinetpdu.last_success.time` | `s` | | time of the last good read |

With the PDU password, the limits configured on the device are exported too:

| Name | Unit | `hw.limit_type` |
| --- | --- | --- |
| `hw.temperature.limit` | `Cel` | `low.degraded`, `high.degraded` |
| `hw.voltage.limit` | `V` | `high.degraded`, `high.critical` |
| `intellinetpdu.current.limit` | `A` | `high.degraded`, `high.critical` |
| `intellinetpdu.relative_humidity.limit` | `1` | `high.degraded` |

They are read at start and then hourly. The voltage limits have no reading to
compare with, because the device reports no live voltage.

`intellinetpdu.authorization` is `failed` when the PDU rejects the password,
`none` when no password is configured, and absent while the PDU cannot be read.
A wrong password is retried every interval. An accepted one is re-checked hourly,
so a password changed on the PDU can take that long to show as `failed`.

Every point carries `hw.id`, the PDU's name. A reading that is missing, or whose
read failed, is left out rather than repeated. The `hw.*` names follow the
OpenTelemetry hardware conventions, which are still in development.

### Resource attributes

Each PDU is its own resource, and `host.*` describes the PDU.

| Always | With the PDU password |
| --- | --- |
| `service.name`, `service.instance.id`, `service.version` | `host.id` (the MAC, unless `host_id` is set) |
| `host.name` (the PDU's name) | `host.mac`, `host.ip`, `host.type` |
| `server.address`, `server.port` | `hw.firmware_version` |
| `hw.vendor` | `intellinetpdu.location` |

If your collector runs the `resourcedetection` processor, check that it does not
overwrite `host.*` with the collector's own machine (`override: false`).

### Home Assistant (MQTT)

`--mqtt` publishes every reading to an MQTT broker and announces the PDU to
Home Assistant with MQTT discovery, so it shows up as a device with no YAML.
It only reads, unless you enable [outlet control](#switching-outlets-from-home-assistant)
for a PDU.

```sh
export INTELLINETPDU_MQTT_USERNAME=homeassistant
export INTELLINETPDU_MQTT_PASSWORD_FILE=/path/to/mqtt-password
intellinetpdu export --mqtt mqtt://broker.lan:1883     # or mqtts://
```

It can run next to, or instead of, the collector and `--listen` outputs.

| Variable | Meaning |
| --- | --- |
| `INTELLINETPDU_MQTT_URL` | `mqtt://host[:1883]` or `mqtts://host[:8883]`; `--mqtt` overrides it |
| `INTELLINETPDU_MQTT_USERNAME` | broker user; needs a password too |
| `INTELLINETPDU_MQTT_PASSWORD`, `INTELLINETPDU_MQTT_PASSWORD_FILE` | the password, preferably from a file |
| `INTELLINETPDU_MQTT_DISCOVERY_PREFIX` | default `homeassistant` |
| `INTELLINETPDU_MQTT_TOPIC_PREFIX` | default `intellinetpdu` |

The URL must not contain credentials. `mqtts://` checks the broker's certificate
against the system CAs only: a broker with a self-signed certificate cannot be
used yet. These settings are read from the environment or `.env`,
not from the `--config` file.

Each PDU becomes one device, named after its `name` in the config (or its host
and port), with these entities. Characters other than letters, digits, `_` and
`-` become `_` in Home Assistant's IDs, and names that would end up the same
(`rack.1` and `rack_1`) are refused at start:

- `Outlet 1` to `Outlet 8`: binary sensors, on or off. With the PDU password they are
  named after the outlet names set on the device; entity IDs stay numbered
- `Current`: total load in amps. The PDU reports nothing else about power: no
  voltage, no per-outlet current and no energy, so this does not feed the Energy
  dashboard.
- `Temperature` and `Humidity`
- `Alarm`: the PDU's alarm state, for example `normal` or `curwarning`
- With the PDU password, diagnostic sensors: MAC address, firmware, and the current,
  voltage, temperature and humidity limits configured on the device

Outlet names are re-read every 5 minutes, the MAC address, firmware and limits hourly.

Readings go to `<prefix>/<name>/state` as one retained JSON message. Entities
become unavailable when the PDU cannot be read (`<prefix>/<name>/availability`)
or when the exporter stops or loses the broker (`<prefix>/bridge/status`). At
start the exporter waits up to 3 seconds for the broker, then keeps trying in
the background; a failure is logged once. With `--once`, it exits 1 if a reading
could not be published.

#### Switching outlets from Home Assistant

Add `control = true` to a PDU in the [config file](#config-file). It needs that PDU's
username and password, and cannot be set for a PDU given only by URL.

```toml
[[pdu]]
name = "rack1"
url = "http://pdu1.example.com"
username = "admin"
password_file = "rack1-password"
control = true
```

Each outlet then also has a switch. It shows what the PDU reports, so it changes only
after the PDU does: the outlet is read again about a second after a command and again
after its on or off delay.

**Anyone who can publish to your broker can then cut power.** Restrict
`<prefix>/+/outlet/+/set` with broker ACLs so that only Home Assistant may publish
there. The exporter ignores retained commands, drops a command it could not send within
30 seconds, and never retries one. `--once` does not listen for commands.

With `control = true` anywhere, the exporter connects with MQTT 5 (Mosquitto 1.6 or later),
which it needs to tell retained commands apart. A broker without MQTT 5 cannot be used then.

Switching has only been tested against a fake PDU. Try an outlet with nothing important
plugged in first.

A card for the dashboard:

```yaml
type: entities
title: Rack PDU
entities:
  - sensor.rack1_current
  - sensor.rack1_temperature
  - sensor.rack1_humidity
  - sensor.rack1_alarm
  - binary_sensor.rack1_outlet_1
  - binary_sensor.rack1_outlet_2
```

The entity IDs follow the PDU's `name`; check yours under Settings, Devices.

### Running under systemd

`contrib/systemd/` has a long-running service, and a oneshot service with a
timer as the alternative. Both run as a throwaway unprivileged user in a tight
sandbox. They need Python 3.12+ as `python3`.

Each release has `intellinetpdu-<version>-linux-systemd.tar.gz` with the
executable, the units, an example `config.toml` and [install, upgrade and uninstall
steps](contrib/systemd/INSTALL.md). Unpack it and follow `INSTALL.md`. From a
checkout, `make systemd-tarball` builds the same file in `dist/`.

`make verify-units` checks the units and their `systemd-analyze security` score.

Both services score 1.1 ("OK", lower is better). The exporter has been run under
the sandbox as a user unit, which cannot apply `ProtectHome`, `DynamicUser` or
`SocketBindDeny` in the same way. It has not been run as a system service. After
installing, check that it still reaches PDUs and collectors over IPv6 if you use
it, since `SocketBindDeny=any` is untested there.

With a PDU password set, `/metrics` also shows the PDU's MAC and IP address and
location (`intellinetpdu_info`).

## Container

```sh
make image                    # or: make image CONTAINER=podman
```

The image runs as UID 1000 and by default does
`export --config /etc/intellinetpdu/config.toml --listen 0.0.0.0:16368`. It is
`healthy` while `/health` answers 200; if you change the port, change the health
check too. Mount a [config file](#config-file) there:

```sh
docker run -v ./examples/config.toml:/etc/intellinetpdu/config.toml:ro \
  -p 127.0.0.1:16368:16368 intellinetpdu:local
```

With rootless podman you can run the container as your own user and mount your own
config file, even one with mode 0600 and inline passwords. `keep-id` maps your user to
the image's UID 1000:

```sh
podman run --userns=keep-id:uid=1000,gid=1000 --http-proxy=false \
  -v ~/.config/intellinetpdu/config.toml:/etc/intellinetpdu/config.toml:ro,Z \
  -p 127.0.0.1:16368:16368 ghcr.io/kad/intellinetpdu:latest
```

`:Z` relabels the file for SELinux. `--http-proxy=false` stops podman passing your
shell's proxy variables in, which would also apply to requests to the PDU; drop it if the
container needs the proxy. Files named by a relative `password_file` or `token_file`
need their own `-v` into `/etc/intellinetpdu/`.

`compose.yaml` is a locked-down example. Edit `examples/config.toml`, which holds the
PDUs and, if you want them, `[otlp]` and `[mqtt]`, then:

```sh
docker compose up -d
```

A collector is optional (`/metrics` is served either way). `compose.yaml` has a commented
`collector` service that prints what it receives, for debugging. Environment variables
still override the file, for example `-e OTEL_EXPORTER_OTLP_ENDPOINT=...`.

Keep passwords out of the config file in a container: use `password_file` and `token_file`
with `/run/secrets/...` paths, and uncomment the secrets in `compose.yaml` with the files in
`examples/secrets/` (ignored by git). The file then holds no inline secret, so it triggers
no permission warning and can be mode 0644. File secrets keep their host permissions, so
UID 1000 must be able to read them, which is the usual host user, or mode 0444 inside a
directory only you can enter.

On SELinux systems, `compose.yaml` labels the example files it mounts as shared container
content (`:z`). Secret files are not labelled for you; run
`chcon -t container_file_t examples/secrets/*` once.

### Podman as a systemd user service (Quadlet)

With podman 4.4 or newer, systemd can run the container for your user without root. Put
your settings in `~/.config/intellinetpdu/config.toml` (the file must exist), then create
`~/.config/containers/systemd/intellinetpdu.container`:

```ini
[Unit]
Description=Intellinet PDU metrics exporter

[Container]
Image=ghcr.io/kad/intellinetpdu:latest
UserNS=keep-id:uid=1000,gid=1000
Volume=%h/.config/intellinetpdu/config.toml:/etc/intellinetpdu/config.toml:ro,Z
PublishPort=127.0.0.1:16368:16368
ReadOnly=true
DropCapability=all
NoNewPrivileges=true
# Keeps proxy variables away from PDU requests; remove if the container needs the proxy.
PodmanArgs=--http-proxy=false

[Service]
Restart=on-failure
# Exit status 2 is a configuration error.
RestartPreventExitStatus=2
# The first start pulls the image.
TimeoutStartSec=300

[Install]
WantedBy=default.target
```

systemd generates `intellinetpdu.service` from that file:

```sh
systemctl --user daemon-reload
systemctl --user start intellinetpdu.service
systemctl --user status intellinetpdu.service
journalctl --user -u intellinetpdu.service
```

Don't run `systemctl --user enable`: generated units can't be enabled, and the
`[Install]` section already starts it with your user session. To start it at boot and keep
it running after you log out, run `loginctl enable-linger` once. After editing the config,
`systemctl --user restart intellinetpdu.service`.

## Standalone executable

```sh
make zipapp   # writes dist/intellinetpdu-<version>.pyz
```

This is a [zipapp](https://docs.python.org/3/library/zipapp.html): one executable
file containing the CLI and its dependencies. Copy it anywhere that has Python
3.12 or newer as `python3`; nothing needs to be installed.

```sh
./intellinetpdu-<version>.pyz sensors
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

## Releasing

1. Run `make release-prep BUMP=patch` (or `minor`, `major`). It needs a tree with no
   uncommitted changes, runs `make check`, then updates the version in `pyproject.toml`
   and `uv.lock`. It does not commit, tag or push.
2. Commit, get the change into `main`, tag that commit `v<version>` and push the tag. The
   command prints these steps.

The release workflow checks that the tag matches the version, runs CI, creates a
GitHub release with the wheel, sdist, zipapp, systemd bundle and `SHA256SUMS`,
and pushes a `linux/amd64` image to `ghcr.io/<owner>/<repository>`.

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
