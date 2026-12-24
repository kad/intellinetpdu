# Continuous PDU monitoring with systemd

For Linux hosts with systemd and Python 3.12+ as `python3`. Nothing else needs
to be installed. Run these commands in the directory holding this file.

There are two ways to run the exporter; enable one:

- **exporter service**: runs all the time, pushes to an OTLP collector at an
  interval and serves `/metrics` and `/health` on `127.0.0.1:16368`;
- **push timer**: starts once a minute, pushes to the collector and exits.

Both run as a throwaway unprivileged user in a tight sandbox.

## Install

```sh
sudo install -m 755 intellinetpdu-*.pyz /usr/local/bin/intellinetpdu
sudo install -d /etc/intellinetpdu
sudo install -m 600 config.toml.example /etc/intellinetpdu/config.toml
sudo cp intellinetpdu-*.service intellinetpdu-push.timer /etc/systemd/system/
```

Set your PDUs and the collector in `config.toml`, one `[[pdu]]` table per PDU. For
Prometheus scraping only, remove the `[otlp]` table. The file may hold passwords: keep it
owned by root with mode 0600. The units load it as a credential, so the service sees a
private copy and can use inline passwords without a permission warning.

```sh
sudoedit /etc/intellinetpdu/config.toml
sudo systemctl daemon-reload
sudo systemctl enable --now intellinetpdu-exporter.service    # continuous
# or: sudo systemctl enable --now intellinetpdu-push.timer    # every minute
```

Check that it reaches the PDU:

```sh
journalctl -u 'intellinetpdu-*' -n 20
curl http://127.0.0.1:16368/health    # exporter service only
```

## Settings

Everything about PDUs, the collector and MQTT is in `config.toml`; see
`config.toml.example` for the options. A secret may also live in its own file: name it with
`password_file` or `token_file` (a relative name is read from the credentials directory),
create it as root with mode 0600, and add a drop-in, which upgrades do not overwrite, with
`sudo systemctl edit intellinetpdu-exporter.service`:

```ini
[Service]
LoadCredential=rack2-password:/etc/intellinetpdu/rack2-password
```

For the timer, edit `intellinetpdu-push.service` the same way. Restart the service
afterwards.

To change the port, add `ExecStart=` and `SocketBindAllow=` lines to the drop-in; the unit
only lets the exporter bind `tcp:16368`.

Settings for the process itself (a proxy, `INTELLINETPDU_LOG_LEVEL=debug`) go in the
optional `/etc/intellinetpdu/export.env`; install `export.env.example` for them. The
units' `[Service]` options such as an IP allow list are described in comments in the unit
files; put those in a drop-in too.

The units run as a dynamic user without a home directory, so they never read a per-user
config file, only the one passed with `--config`.

## Upgrade

Unpack the new release, then:

```sh
sudo install -m 755 intellinetpdu-*.pyz /usr/local/bin/intellinetpdu
sudo cp intellinetpdu-*.service intellinetpdu-push.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl try-restart intellinetpdu-exporter.service
```

## Uninstall

```sh
sudo systemctl disable --now intellinetpdu-exporter.service intellinetpdu-push.timer
sudo rm -r /etc/systemd/system/intellinetpdu-* /usr/local/bin/intellinetpdu
sudo rm -r /etc/intellinetpdu    # your settings and passwords
sudo systemctl daemon-reload
```
