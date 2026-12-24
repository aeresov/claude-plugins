# SPDX-License-Identifier: AGPL-3.0-only
"""Convert a mysql:// URL into a MySQL option file for a read-only session.

`url_to_cnf()` parses a mysql:// or mariadb:// URL and returns the option-file
body `mysql --defaults-file` consumes: a [client] group with the connection and
a [mysql] group that makes every session read-only. It raises ValueError on
anything that isn't a usable URL, or that asks for a TLS setting it cannot pass
on. `main()` wraps it as a stdin->stdout filter for the mysql-client plugin's
connection-discovery flow, writing the TLS settings the way the installed
`mysql` client (MySQL's or MariaDB's) spells them. Pure standard library — no
runtime dependencies, runnable with plain python3.
"""

import re
import subprocess
import sys
from urllib.parse import unquote

# MySQL's TLS modes, weakest first. A URL that asks more than once gets the strictest.
STRICTNESS = ["DISABLED", "PREFERRED", "REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY"]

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
    "skip-verify": "REQUIRED",  # Go's driver: tls=skip-verify
}

# Database libraries name their TLS parameters differently, and ignoring one would connect with less protection than the
# URL asks for. Names are compared without case, "-" and "_": ssl-ca, ssl_ca and sslCa are one name.

# On/off switches, and the mode each one asks for when it is on.
TLS_SWITCHES = {
    "ssl": "REQUIRED",
    "usessl": "REQUIRED",
    "requiressl": "REQUIRED",
    "tls": "VERIFY_IDENTITY",  # Go's driver verifies the certificate and the host name for tls=true
    "verifyca": "VERIFY_CA",
    "sslverifycert": "VERIFY_CA",
    "verifyservercertificate": "VERIFY_CA",
    "verifyidentity": "VERIFY_IDENTITY",
    "sslverifyidentity": "VERIFY_IDENTITY",
}

# Certificate files: the option both clients call them by, and the mode a file asks for when the URL has no sslmode.
TLS_FILES = {
    "sslca": ("ssl-ca", "VERIFY_CA"),
    "sslrootcert": ("ssl-ca", "VERIFY_CA"),
    "sslcapath": ("ssl-capath", "VERIFY_CA"),
    "sslcert": ("ssl-cert", "REQUIRED"),
    "sslkey": ("ssl-key", "REQUIRED"),
}

ON = ("true", "1", "yes", "on")
OFF = ("", "false", "0", "no", "off")

# MariaDB's client has no ssl-mode option and stops on it ("unknown variable"); these are its own options for each mode.
# `ssl` without verification uses TLS when the server offers it and logs in unencrypted when it does not, which is what
# PREFERRED means; from 11.4 the client verifies unless told not to. Only ssl-verify-server-cert makes it refuse a server
# without TLS, and it checks the certificate chain and the host name together. So REQUIRED and VERIFY_CA have no exact
# counterpart, and both get the stricter pair: a mode is never written as something weaker than what was asked for.
MARIADB_TLS_OPTIONS = {
    "DISABLED": ["skip-ssl"],
    "PREFERRED": ["ssl", "skip-ssl-verify-server-cert"],
    "REQUIRED": ["ssl", "ssl-verify-server-cert"],
    "VERIFY_CA": ["ssl", "ssl-verify-server-cert"],
    "VERIFY_IDENTITY": ["ssl", "ssl-verify-server-cert"],
}

# From 11.4 that client drops ssl-verify-server-cert, without a word, for these hosts unless it is given a CA.
LOOPBACK = ("127.0.0.1", "::1")

# Longest option-file line, in bytes. MariaDB's clients, and MySQL's before 8.0, read a line of 4 KB as two lines, so the
# end of a long value would become an option of its own.
MAX_LINE = 4000

# Sent on every connect, so the server itself refuses writes (ERROR 1792). Standard syntax that MySQL and MariaDB share.
# [mysql] is the group only the CLI reads: mysqldump and the other tools stop on options they do not know.
READ_ONLY_GROUP = ["[mysql]", 'init-command="SET SESSION TRANSACTION READ ONLY"']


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


def tls_request(query):
    """What a URL's query string asks of TLS: (mode, {option: certificate path}). The mode is "" when it asks for nothing."""
    modes, file_modes, files, has_sslmode = [], [], {}, False
    # '&' separates parameters. A stray '?' or ';' must not hide a TLS setting in the value before it.
    for pair in re.split("[&;?]", query):
        name, sep, value = pair.partition("=")
        value = unquote(value) if sep else "true"
        key = name.lower().replace("-", "").replace("_", "")
        if value.lower() in OFF:
            continue
        if key in TLS_FILES:
            option, mode = TLS_FILES[key]
            files[option] = value
            file_modes.append(mode)
            continue
        mode = TLS_SWITCHES.get(key) if value.lower() in ON else None
        # Other libraries put a mode in `ssl` or `tls`. On a verification switch, `required` does not mean the mode REQUIRED.
        if mode is None and (key == "sslmode" or (key in TLS_SWITCHES and "verify" not in key)):
            mode = SSL_MODES.get(value.lower().replace("_", "-"))
        if mode:
            modes.append(mode)
            has_sslmode = has_sslmode or key == "sslmode"
        elif key in TLS_SWITCHES or "ssl" in key or "tls" in key:
            # The value is not echoed.
            raise ValueError(
                f"the URL's '{name}' is a TLS setting this converter cannot pass on; replace it with sslmode=require, verify-ca or verify-full "
                "(and ssl-ca=<CA file>), or with sslmode=disable for no TLS"
            )
    if not has_sslmode:
        modes += file_modes
    return max(modes, key=STRICTNESS.index, default=""), files


def tls_rows(mode, files, client, host):
    """Option-file lines that ask `client` for `mode` with these certificate files."""
    rows = list(MARIADB_TLS_OPTIONS[mode]) if client == "mariadb" else ["ssl-mode=" + mode]
    if mode == "DISABLED":
        # MariaDB's client takes any of the file options as "use TLS", even after skip-ssl.
        return rows
    verifies = mode in ("VERIFY_CA", "VERIFY_IDENTITY")
    if verifies and not ("ssl-ca" in files or "ssl-capath" in files) and (client != "mariadb" or host in LOOPBACK):
        reason = "MariaDB's client skips that on a loopback address" if client == "mariadb" else "MySQL's client cannot do that"
        raise ValueError(
            f"the URL asks to verify the server's certificate, and {reason} without a CA file; add ssl-ca=<CA file> "
            "to the URL (for a publicly trusted certificate the system bundle, such as /etc/ssl/certs/ca-certificates.crt)"
        )
    if "ssl-cert" in files and "ssl-key" not in files:
        raise ValueError(
            "the URL's 'sslcert' is read as a client certificate, and it has no ssl-key beside it; write a CA file as ssl-ca=<file>, "
            "and for a certificate whose file also holds the key add ssl-key=<the same file>"
        )
    # MySQL's client ignores a CA it does not verify with. A path valid only where the app runs must not break the connection.
    uses_ca = verifies or "ssl-verify-server-cert" in rows
    return rows + [f"{option}={ini_value(path)}" for option, path in files.items() if uses_ca or option in ("ssl-cert", "ssl-key")]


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
    """Parse a mysql:// URL; return the option file for `client` ("mysql" or "mariadb").

    Raises ValueError on anything that isn't a usable mysql:// / mariadb:// URL.
    The userinfo is split on the last '@' and first ':', so a raw '@', ':' or
    '/' in the password is tolerated; user/password/database are percent-decoded.
    The two clients spell TLS settings differently, so `client` decides how they are written.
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
    if re.search(r"@[^@/?]+(/[^@/?]*)?\?[^@]*=", userinfo):
        # A whole '@host/db?name=' came before the last '@': splitting there would connect to some other host.
        raise ValueError("the URL has an '@' after its '?'; write it as %40 there (and as %40, with ? as %3F, in a password)")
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

    tls_mode, tls_files = tls_request(query)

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
    if tls_mode:
        rows.extend(tls_rows(tls_mode, tls_files, client, host))
    if any(len(row.encode(errors="replace")) > MAX_LINE for row in rows):
        raise ValueError("a value in the URL is too long for a line of the client's option file")
    rows.extend(READ_ONLY_GROUP)
    return "\n".join(rows) + "\n"


def main():
    try:
        sys.stdout.write(url_to_cnf(sys.stdin.read(), installed_client()))
    except ValueError as exc:
        sys.exit("mysql-url-to-cnf: " + str(exc))


if __name__ == "__main__":
    main()
