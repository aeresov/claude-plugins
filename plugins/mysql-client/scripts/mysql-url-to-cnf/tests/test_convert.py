# SPDX-License-Identifier: AGPL-3.0-only
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mysql_url_to_cnf import client_flavor, ini_value, url_to_cnf

MODULE = Path(__file__).resolve().parent.parent / "src" / "mysql_url_to_cnf" / "__init__.py"


def parse(ini):
    """Turn a [client] INI block into a dict of its key=value lines."""
    assert ini.startswith("[client]\n")
    assert ini.endswith("\n")
    return dict(line.partition("=")[::2] for line in ini.splitlines()[1:])


def test_basic_url():
    cnf = parse(url_to_cnf("mysql://reader:pw@db.local:3306/app?sslmode=require"))
    assert cnf == {
        "host": "db.local",
        "port": "3306",
        "user": '"reader"',
        "password": '"pw"',
        "database": '"app"',
        "ssl-mode": "REQUIRED",
    }


def test_percent_encoded_password():
    cnf = parse(url_to_cnf("mysql://u:p%40ss%2Fword@h/db"))
    assert cnf["password"] == '"p@ss/word"'


def test_raw_slash_in_password():
    cnf = parse(url_to_cnf("mysql://u:pa/ss@h/db"))
    assert cnf["password"] == '"pa/ss"'
    assert cnf["host"] == "h"


def test_raw_at_in_password():
    cnf = parse(url_to_cnf("mysql://u:p@ss@h/db"))
    assert cnf["password"] == '"p@ss"'
    assert cnf["host"] == "h"


def test_ipv6_host_with_port():
    cnf = parse(url_to_cnf("mysql://u:pw@[::1]:3307/db"))
    assert cnf["host"] == "::1"
    assert cnf["port"] == "3307"


def test_ipv6_host_default_port():
    cnf = parse(url_to_cnf("mysql://u:pw@[2001:db8::5]/db"))
    assert cnf["host"] == "2001:db8::5"
    assert cnf["port"] == "3306"


def test_mariadb_scheme():
    assert parse(url_to_cnf("mariadb://u:pw@10.0.0.5/db"))["host"] == "10.0.0.5"


def test_default_port():
    assert parse(url_to_cnf("mysql://u:pw@h/db"))["port"] == "3306"


def test_localhost_with_a_port_forces_tcp():
    # Both clients read host=localhost as "use the local socket" and ignore the port, whatever server owns that socket.
    cnf = parse(url_to_cnf("mysql://u:pw@localhost:3307/db"))
    assert (cnf["host"], cnf["port"], cnf["protocol"]) == ("localhost", "3307", "TCP")


@pytest.mark.parametrize("host", ["localhost", "db.local:3307", "127.0.0.1:3307", "[::1]:3307"])
def test_no_protocol_line_when_the_client_picks_the_right_one(host):
    # `localhost` without a port keeps meaning the local socket; any other host is TCP already.
    assert "protocol" not in parse(url_to_cnf(f"mysql://u:pw@{host}/db"))


def test_no_database_line():
    assert "database" not in parse(url_to_cnf("mysql://u:pw@h:3306"))


def test_empty_password():
    assert parse(url_to_cnf("mysql://u@h/db"))["password"] == '""'


def test_no_sslmode_line():
    assert "ssl-mode" not in parse(url_to_cnf("mysql://u:pw@h/db"))


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("disable", "DISABLED"),
        ("prefer", "PREFERRED"),
        ("require", "REQUIRED"),
        ("verify-ca", "VERIFY_CA"),
        ("verify-full", "VERIFY_IDENTITY"),
        ("verify-identity", "VERIFY_IDENTITY"),
    ],
)
def test_sslmode_mapping(mode, expected):
    assert parse(url_to_cnf("mysql://u:pw@h/db?sslmode=" + mode))["ssl-mode"] == expected


def test_sslmode_already_mysql_form_passes_through():
    cnf = parse(url_to_cnf("mysql://u:pw@h/db?ssl-mode=VERIFY_IDENTITY"))
    assert cnf["ssl-mode"] == "VERIFY_IDENTITY"


CONNECTION_LINES = ["[client]", "host=h", "port=3306", 'user="u"', 'password="pw"', 'database="db"']


@pytest.mark.parametrize(
    "mode,tls_lines",
    [
        ("disable", ["skip-ssl"]),
        ("prefer", ["ssl"]),
        # MariaDB's client cannot insist on TLS without also checking the certificate, so `require` gets the stricter pair.
        ("require", ["ssl", "ssl-verify-server-cert"]),
        ("verify-ca", ["ssl", "ssl-verify-server-cert"]),
        ("verify-full", ["ssl", "ssl-verify-server-cert"]),
        ("verify-identity", ["ssl", "ssl-verify-server-cert"]),
    ],
)
def test_mariadb_client_gets_its_own_tls_options(mode, tls_lines):
    lines = url_to_cnf("mysql://u:pw@h/db?sslmode=" + mode, client="mariadb").splitlines()
    assert lines == CONNECTION_LINES + tls_lines


def test_mariadb_client_accepts_the_mysql_spelling_of_a_mode():
    lines = url_to_cnf("mysql://u:pw@h/db?ssl-mode=VERIFY_IDENTITY", client="mariadb").splitlines()
    assert lines == CONNECTION_LINES + ["ssl", "ssl-verify-server-cert"]


def test_mariadb_client_without_sslmode_gets_no_tls_line():
    assert url_to_cnf("mysql://u:pw@h/db", client="mariadb").splitlines() == CONNECTION_LINES


def test_mariadb_client_rejects_a_mode_it_cannot_express():
    # Dropping the line would silently turn a request for TLS into none at all.
    with pytest.raises(ValueError, match="sslmode"):
        url_to_cnf("mysql://u:pw@h/db?sslmode=bogus", client="mariadb")


def test_mysql_client_still_gets_ssl_mode():
    lines = url_to_cnf("mysql://u:pw@h/db?sslmode=verify-full", client="mysql").splitlines()
    assert lines == CONNECTION_LINES + ["ssl-mode=VERIFY_IDENTITY"]


@pytest.mark.parametrize(
    "version_text,flavor",
    [
        ("mysql  Ver 15.1 Distrib 10.5.29-MariaDB, for Linux (aarch64) using  EditLine wrapper", "mariadb"),
        ("mariadb from 11.4.2-MariaDB, client 15.2 for Linux (x86_64) using  EditLine wrapper", "mariadb"),
        ("mysql  Ver 8.0.36 for Linux on x86_64 (MySQL Community Server - GPL)", "mysql"),
        ("", "mysql"),
    ],
)
def test_client_flavor_from_version_text(version_text, flavor):
    assert client_flavor(version_text) == flavor


def convert_with_client_on_path(tmp_path, version_line):
    """Run the converter CLI with `mysql` on PATH replaced by a stub that prints `version_line` (None: no client at all)."""
    if version_line is not None:
        stub = tmp_path / "mysql"
        stub.write_text("#!/bin/sh\necho '" + version_line + "'\n")
        stub.chmod(0o755)
    return subprocess.run(
        [sys.executable, str(MODULE)],
        input="mysql://u:pw@h/db?sslmode=verify-full",
        capture_output=True,
        text=True,
        env={"PATH": str(tmp_path)},
        check=True,
    ).stdout.splitlines()


def test_cli_writes_mariadb_options_when_the_installed_client_is_mariadb(tmp_path):
    lines = convert_with_client_on_path(tmp_path, "mysql  Ver 15.1 Distrib 10.5.29-MariaDB, for Linux (aarch64) using  EditLine wrapper")
    assert lines == CONNECTION_LINES + ["ssl", "ssl-verify-server-cert"]


def test_cli_writes_ssl_mode_when_the_installed_client_is_mysql(tmp_path):
    lines = convert_with_client_on_path(tmp_path, "mysql  Ver 8.0.36 for Linux on x86_64 (MySQL Community Server - GPL)")
    assert lines == CONNECTION_LINES + ["ssl-mode=VERIFY_IDENTITY"]


def test_cli_writes_ssl_mode_when_no_client_is_installed(tmp_path):
    lines = convert_with_client_on_path(tmp_path, None)
    assert lines == CONNECTION_LINES + ["ssl-mode=VERIFY_IDENTITY"]


def test_surrounding_whitespace_stripped():
    assert parse(url_to_cnf("  mysql://u:pw@h/db\n"))["host"] == "h"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "make[1]: Entering directory",
        # trailing output after a valid URL — the `make` recipe case local-settings.md warns about
        "mysql://u:pw@h/db\nmake[1]: Leaving directory",
        "mysql://u:pw@h/db extra",
        "https://example.com/",
        "mysql://h/db",
        "mysql://u:pw@/db",
        "mysql://:pw@h/db",
        "mysql://u:pw@[::1/db",
        "mysql://u:pw@[::1]3306/db",
        "mysql://u:pw@[]/db",
    ],
)
def test_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        url_to_cnf(bad)


def test_ini_value_quotes_hash():
    assert ini_value("pa#ss") == '"pa#ss"'


def test_ini_value_escapes_backslash():
    assert ini_value("pa\\ss") == '"pa\\\\ss"'


def test_ini_value_escapes_double_quote():
    assert ini_value('pa"ss') == '"pa\\"ss"'


def test_hash_password_is_quoted():
    assert parse(url_to_cnf("mysql://u:pa%23ss@h/db"))["password"] == '"pa#ss"'


@pytest.mark.parametrize("control", [*range(32), 127])
@pytest.mark.parametrize("component", ["user", "password", "database"])
def test_rejects_percent_encoded_control_characters(control, component):
    values = {"user": "reader", "password": "secret", "database": "app"}
    values[component] += f"%{control:02X}"
    with pytest.raises(ValueError, match="unsupported control characters"):
        url_to_cnf("mysql://{user}:{password}@h/{database}".format(**values))


def test_client_option_parser_preserves_escaped_values(tmp_path):
    mysql = shutil.which("mysql")
    if mysql is None:
        pytest.skip("mysql client not installed")
    version = subprocess.run([mysql, "--version"], capture_output=True, text=True).stdout
    if client_flavor(version) == "mariadb":
        # MariaDB's client has no login-path file and no flag for one (it reports the flag as unknown yet still exits 0
        # for --version, so the exit status can't tell the clients apart). --defaults-file alone isolates the parse.
        isolation = []
    else:
        isolation = ["--no-login-paths"]
        isolated_parser = subprocess.run([mysql, "--no-defaults", *isolation, "--version"], capture_output=True, text=True)
        if isolated_parser.returncode != 0:
            # An older MySQL client without --no-login-paths; keep login-file isolation.
            pytest.skip("client does not support isolated --no-login-paths parsing")
    config = tmp_path / "client.cnf"
    config.write_text(url_to_cnf("mysql://reader:secret@h/db%23name%5Cpath%22tail"))
    result = subprocess.run(
        [mysql, f"--defaults-file={config}", *isolation, "--print-defaults"],
        capture_output=True,
        text=True,
        check=True,
    )
    # --print-defaults only parses the synthetic config; it never connects.
    assert '--database=db#name\\path"tail' in result.stdout
    assert "--init-command=" not in result.stdout


@pytest.mark.parametrize("mode", ["disable", "prefer", "require", "verify-ca", "verify-full"])
def test_installed_client_knows_every_option_the_cli_writes(tmp_path, mode):
    mysql = shutil.which("mysql")
    if mysql is None:
        pytest.skip("mysql client not installed")
    converted = subprocess.run(
        [sys.executable, str(MODULE)],
        input="mysql://reader:secret@h/db?sslmode=" + mode,
        capture_output=True,
        text=True,
        check=True,
    )
    config = tmp_path / "client.cnf"
    config.write_text(converted.stdout)
    # --help only parses the option file; it never connects. An option this client lacks is reported as "unknown variable".
    result = subprocess.run([mysql, f"--defaults-file={config}", "--help"], capture_output=True, text=True)
    assert "unknown variable" not in result.stderr
    assert result.returncode == 0


def test_main_cli_success():
    result = subprocess.run(
        [sys.executable, str(MODULE)],
        input="mysql://u:pw@h/db?sslmode=require",
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert result.stdout.startswith("[client]\n")
    assert 'password="pw"' in result.stdout


def test_main_cli_rejects_garbage_without_echo():
    result = subprocess.run(
        [sys.executable, str(MODULE)],
        input="not a url",
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "mysql-url-to-cnf:" in result.stderr
    assert "not a url" not in result.stderr


def test_main_cli_rejects_option_injection_without_output():
    url = "mysql://reader:secret@h/db%0Ainit-command%3DSELECT%201%0A%23"
    result = subprocess.run([sys.executable, str(MODULE)], input=url, capture_output=True, text=True)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "unsupported control characters" in result.stderr
    assert "secret" not in result.stderr
    assert "init-command" not in result.stderr
