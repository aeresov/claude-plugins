# mysql-url-to-cnf

Converts a `mysql://` (or `mariadb://`) URL into a MySQL option file: a `[client]` group with the connection, and a `[mysql]` group that opens every session read-only. Part of the [`mysql-client`](../../) Claude Code plugin: its connection-discovery flow pipes a project's `connection_cmd` output through this converter into the file `mysql --defaults-file` reads.

Pure standard library, no runtime dependencies — the plugin runs it as `python3 src/mysql_url_to_cnf/__init__.py`, reading the URL on stdin and writing the INI on stdout. Non-URL input exits non-zero, and so does a TLS setting in the URL that it can't pass on. The TLS settings (`sslmode`, `ssl-ca`, `ssl-cert`, `ssl-key` and the switches other libraries use) are written the way the installed `mysql` client spells them: MySQL's `ssl-mode=…`, or MariaDB's `skip-ssl` / `ssl` / `ssl-verify-server-cert`.

## Development

```bash
uv sync --group dev
uv run pytest -q
```
