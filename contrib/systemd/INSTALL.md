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
sudo install -m 600 export.env.example /etc/intellinetpdu/export.env
sudo cp intellinetpdu-*.service intellinetpdu-push.timer /etc/systemd/system/
```

Set the PDU address and the collector in `export.env`. For Prometheus scraping
only, remove the `OTEL_EXPORTER_OTLP_ENDPOINT` line.

```sh
sudoedit /etc/intellinetpdu/export.env
sudo systemctl daemon-reload
sudo systemctl enable --now intellinetpdu-exporter.service    # continuous
# or: sudo systemctl enable --now intellinetpdu-push.timer    # every minute
```

Check that it reaches the PDU:

```sh
journalctl -u 'intellinetpdu-*' -n 20
curl http://127.0.0.1:16368/health    # exporter service only
```

## Several PDUs

```sh
sudo install -m 644 pdus.toml.example /etc/intellinetpdu/pdus.toml
sudoedit /etc/intellinetpdu/pdus.toml
```

Create each `password_file` named there as `/etc/intellinetpdu/<name>`, owned by
root with mode 0600. Then add a drop-in, which upgrades do not overwrite, with
`sudo systemctl edit intellinetpdu-exporter.service`:

```ini
[Service]
ExecStart=
ExecStart=/usr/local/bin/intellinetpdu export --listen 127.0.0.1:16368 --config /etc/intellinetpdu/pdus.toml
LoadCredential=rack2-password:/etc/intellinetpdu/rack2-password
```

For the timer, edit `intellinetpdu-push.service` the same way, with
`export --once --config /etc/intellinetpdu/pdus.toml`. Restart the service
afterwards.

The comments in the unit files show how to add a collector token and an IP allow
list. Put those in a drop-in too.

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
