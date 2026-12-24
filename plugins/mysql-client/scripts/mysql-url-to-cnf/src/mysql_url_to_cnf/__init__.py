# SPDX-License-Identifier: AGPL-3.0-only
"""Convert a mysql:// URL into a MySQL [client] option-file block.

`url_to_cnf()` parses a mysql:// or mariadb:// URL and returns the option-file
body `mysql --defaults-file` consumes; it raises ValueError on anything that
isn't a usable URL. `main()` wraps it as a stdin->stdout filter for the
mysql-client plugin's connection-discovery flow, writing the TLS settings the
way the installed `mysql` client (MySQL's or MariaDB's) spells them. Pure
standard library — no runtime dependencies, runnable with plain python3.
"""

import subprocess
import sys
from urllib.parse import unquote

SSL_MODES = {
    "disable": "DISABLED",
    "disabled": "DISABLED",
    "prefer": "PREFERRED",
    "preferred": "PREFERRED",
    "require": "REQUIRED",
    "required": "REQUIRED",
    "verify-ca": "VERIFY_CA",
    "verify-full": "VERIFY_IDENTITY",
    "verify-identity": "VERIFY_IDENTITY",
}

# MariaDB's client has no ssl-mode option and stops on it ("unknown variable"); these are its own options for each mode.
# `ssl` alone uses TLS when the server offers it and logs in unencrypted when it does not, which is what PREFERRED means.
# Only ssl-verify-server-cert makes this client refuse a server without TLS, and it checks the certificate chain and the
# host name together. So REQUIRED and VERIFY_CA have no exact counterpart, and both get the stricter pair: a mode is
# never written as something weaker than what was asked for.
MARIADB_TLS_OPTIONS = {
    "DISABLED": ["skip-ssl"],
    "PREFERRED": ["ssl"],
    "REQUIRED": ["ssl", "ssl-verify-server-cert"],
    "VERIFY_CA": ["ssl", "ssl-verify-server-cert"],
    "VERIFY_IDENTITY": ["ssl", "ssl-verify-server-cert"],
}


def client_flavor(version_text):
    """Which client printed this `mysql --version` line: "mariadb", or "mysql" for anything else."""
    return "mariadb" if "mariadb" in version_text.lower() else "mysql"


def installed_client():
    """Flavor of the `mysql` on PATH, the program that will read the option file; "mysql" when there is none."""
    try:
        version = subprocess.run(["mysql", "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return "mysql"
    return client_flavor(version)


def tls_rows(ssl_mode, client):
    """Option-file lines that ask `client` for `ssl_mode`."""
    if client != "mariadb":
        return ["ssl-mode=" + ssl_mode]
    if ssl_mode not in MARIADB_TLS_OPTIONS:
        # Leaving the line out would turn a request for TLS into none at all. The value is not echoed.
        raise ValueError("sslmode is not one the MariaDB client can express; use disable, prefer, require, verify-ca or verify-full")
    return MARIADB_TLS_OPTIONS[ssl_mode]


def reject_control_characters(value):
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        # Do not include the value: it may contain credentials.
        raise ValueError("URL contains unsupported control characters")


def ini_value(value):
    # Newlines must never become option-file lines after URL decoding.
    reject_control_characters(value)
    # MySQL option files: '#' starts a comment, surrounding space is trimmed,
    # '\' escapes. Double-quote + backslash-escape keeps any value intact.
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def url_to_cnf(raw, client="mysql"):
    """Parse a mysql:// URL; return a [client] INI block for `client` ("mysql" or "mariadb").

    Raises ValueError on anything that isn't a usable mysql:// / mariadb:// URL.
    The userinfo is split on the last '@' and first ':', so a raw '@', ':' or
    '/' in the password is tolerated; user/password/database are percent-decoded.
    The two clients spell TLS settings differently, so `client` decides how `sslmode` is written.
    """
    raw = raw.strip()
    if not raw:
        raise ValueError("empty input — connection_cmd produced nothing")
    reject_control_characters(raw)
    if raw.split() != [raw]:
        # A URL never contains whitespace, so anything here is extra output (a `make` banner,
        # a log line). Fail loudly rather than embed it in the option file.
        raise ValueError("input is not a bare URL — it carries extra output; make connection_cmd print only the URL")
    scheme, sep, after = raw.partition("://")
    if not sep or scheme.lower() not in ("mysql", "mariadb"):
        raise ValueError("input is not a mysql:// or mariadb:// URL")

    userinfo, at, hostpart = after.rpartition("@")
    if not at:
        raise ValueError("URL has no '<user>[:<password>]@' part")
    user, _, password = userinfo.partition(":")
    if not user:
        raise ValueError("URL has no user")

    hostport = hostpart.split("/", 1)[0].split("?", 1)[0]
    if hostport.startswith("["):
        # mysql option files take the address unbracketed (host=::1).
        host, sep, port = hostport[1:].partition("]")
        if not sep or (port and not port.startswith(":")):
            raise ValueError("malformed bracketed IPv6 host")
        port = port.removeprefix(":")
    else:
        host, _, port = hostport.partition(":")
    if not host:
        raise ValueError("URL has no host")

    tail = hostpart[len(hostport) :]
    database = tail.split("?", 1)[0].lstrip("/")
    query = tail.split("?", 1)[1] if "?" in tail else ""

    ssl_mode = ""
    for pair in query.split("&"):
        key, _, value = pair.partition("=")
        if key.lower() in ("sslmode", "ssl-mode") and value:
            ssl_mode = SSL_MODES.get(value.lower(), value.upper())

    rows = [
        "[client]",
        "host=" + host,
        "port=" + (port or "3306"),
        # Both clients take host=localhost to mean the local Unix socket and then ignore the port: another server's, or none.
        *(["protocol=TCP"] if port and host == "localhost" else []),
        "user=" + ini_value(unquote(user)),
        "password=" + ini_value(unquote(password)),
    ]
    if database:
        rows.append("database=" + ini_value(unquote(database)))
    if ssl_mode:
        rows.extend(tls_rows(ssl_mode, client))
    return "\n".join(rows) + "\n"


def main():
    try:
        sys.stdout.write(url_to_cnf(sys.stdin.read(), installed_client()))
    except ValueError as exc:
        sys.exit("mysql-url-to-cnf: " + str(exc))


if __name__ == "__main__":
    main()
