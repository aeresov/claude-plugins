# SPDX-License-Identifier: AGPL-3.0-only
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mysql_url_to_cnf import client_flavor, ini_value, url_to_cnf

MODULE = Path(__file__).resolve().parent.parent / "src" / "mysql_url_to_cnf" / "__init__.py"


# What every generated file ends with: the group only the `mysql` CLI reads, making the server refuse writes.
READ_ONLY_GROUP = ["[mysql]", 'init-command="SET SESSION TRANSACTION READ ONLY"']


def client_lines(ini):
    """The lines of the [client] group, having checked that the read-only group follows it."""
    assert ini.endswith("\n")
    lines = ini.splitlines()
    assert lines[-2:] == READ_ONLY_GROUP
    assert lines[0] == "[client]"
    return lines[:-2]


def parse(ini):
    """Turn the [client] group into a dict of its key=value lines."""
    return dict(line.partition("=")[::2] for line in client_lines(ini)[1:])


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
        ("VERIFY_IDENTITY", "VERIFY_IDENTITY"),
    ],
)
def test_sslmode_mapping(mode, expected):
    assert parse(url_to_cnf("mysql://u:pw@h/db?ssl-ca=/ca.pem&sslmode=" + mode))["ssl-mode"] == expected


@pytest.mark.parametrize("name", ["sslmode", "ssl-mode", "ssl_mode", "sslMode"])
def test_sslmode_is_read_however_it_is_spelled(name):
    assert parse(url_to_cnf(f"mysql://u:pw@h/db?{name}=REQUIRED"))["ssl-mode"] == "REQUIRED"


CONNECTION_LINES = ["[client]", "host=h", "port=3306", 'user="u"', 'password="pw"', 'database="db"']


@pytest.mark.parametrize(
    "mode,tls_lines",
    [
        ("disable", ["skip-ssl"]),
        # From 11.4 `ssl` alone insists on TLS and a valid certificate, which `prefer` does not ask for.
        ("prefer", ["ssl", "skip-ssl-verify-server-cert"]),
        # MariaDB's client cannot insist on TLS without also checking the certificate, so `require` gets the stricter pair.
        ("require", ["ssl", "ssl-verify-server-cert"]),
        ("verify-ca", ["ssl", "ssl-verify-server-cert"]),
        ("verify-full", ["ssl", "ssl-verify-server-cert"]),
        ("verify-identity", ["ssl", "ssl-verify-server-cert"]),
    ],
)
def test_mariadb_client_gets_its_own_tls_options(mode, tls_lines):
    lines = client_lines(url_to_cnf("mysql://u:pw@h/db?sslmode=" + mode, client="mariadb"))
    assert lines == CONNECTION_LINES + tls_lines


def test_mariadb_client_accepts_the_mysql_spelling_of_a_mode():
    lines = client_lines(url_to_cnf("mysql://u:pw@h/db?ssl-mode=VERIFY_IDENTITY", client="mariadb"))
    assert lines == CONNECTION_LINES + ["ssl", "ssl-verify-server-cert"]


def test_mariadb_client_without_sslmode_gets_no_tls_line():
    assert client_lines(url_to_cnf("mysql://u:pw@h/db", client="mariadb")) == CONNECTION_LINES


def test_mysql_client_still_gets_ssl_mode():
    lines = client_lines(url_to_cnf("mysql://u:pw@h/db?sslmode=verify-full&ssl-ca=/ca.pem", client="mysql"))
    assert lines == CONNECTION_LINES + ["ssl-mode=VERIFY_IDENTITY", 'ssl-ca="/ca.pem"']


@pytest.mark.parametrize("name", ["ssl-ca", "ssl_ca", "sslca", "sslrootcert"])
@pytest.mark.parametrize("client,tls_lines", [("mysql", ["ssl-mode=VERIFY_CA"]), ("mariadb", ["ssl", "ssl-verify-server-cert"])])
def test_a_ca_file_alone_asks_for_verification(name, client, tls_lines):
    # MySQL's client reads it that way too. MariaDB's before 11.4 would still log in unencrypted to a server without TLS.
    lines = client_lines(url_to_cnf(f"mysql://u:pw@h/db?{name}=/etc/my%20certs/ca%23.pem", client=client))
    assert lines == CONNECTION_LINES + tls_lines + ['ssl-ca="/etc/my certs/ca#.pem"']


def test_ca_directory_and_client_certificate_are_passed_on():
    cnf = parse(url_to_cnf("mysql://u:pw@h/db?sslmode=verify-full&ssl-capath=/cas&sslcert=/c.pem&ssl_key=/k.pem"))
    assert (cnf["ssl-mode"], cnf["ssl-capath"], cnf["ssl-cert"], cnf["ssl-key"]) == ("VERIFY_IDENTITY", '"/cas"', '"/c.pem"', '"/k.pem"')


def test_a_ca_directory_alone_asks_for_verification():
    assert client_lines(url_to_cnf("mysql://u:pw@h/db?ssl-capath=/cas")) == CONNECTION_LINES + ["ssl-mode=VERIFY_CA", 'ssl-capath="/cas"']


@pytest.mark.parametrize("client,tls_lines", [("mysql", ["ssl-mode=REQUIRED"]), ("mariadb", ["ssl", "ssl-verify-server-cert"])])
def test_a_client_certificate_alone_asks_for_tls(client, tls_lines):
    # An account that requires a certificate cannot log in when these lines are dropped.
    lines = client_lines(url_to_cnf("mysql://u:pw@h/db?ssl-cert=/c.pem&ssl-key=/k.pem", client=client))
    assert lines == CONNECTION_LINES + tls_lines + ['ssl-cert="/c.pem"', 'ssl-key="/k.pem"']


@pytest.mark.parametrize("client", ["mysql", "mariadb"])
def test_a_client_certificate_without_a_key_is_refused(client):
    # Prisma calls the CA file `sslcert`. Read as a client certificate, it makes the client complain about a private key.
    with pytest.raises(ValueError, match="'sslcert'.*ssl-ca=.*ssl-key="):
        url_to_cnf("mysql://u:pw@h/db?sslcert=/ca.pem", client=client)


def test_a_client_certificate_without_a_key_is_no_matter_when_tls_is_off():
    assert client_lines(url_to_cnf("mysql://u:pw@h/db?sslmode=disable&sslcert=/ca.pem")) == CONNECTION_LINES + ["ssl-mode=DISABLED"]


@pytest.mark.parametrize("client,tls_lines", [("mysql", ["ssl-mode=DISABLED"]), ("mariadb", ["skip-ssl"])])
def test_disabled_tls_carries_no_certificate_files(client, tls_lines):
    # MariaDB's client turns TLS back on when an ssl-ca, ssl-cert or ssl-key line follows skip-ssl.
    lines = client_lines(url_to_cnf("mysql://u:pw@h/db?sslmode=disable&ssl-ca=/ca.pem&ssl-cert=/c.pem&ssl-key=/k.pem", client=client))
    assert lines == CONNECTION_LINES + tls_lines


def test_a_mode_that_does_not_verify_leaves_the_ca_out():
    # MySQL's REQUIRED never looks at the CA. A path valid only where the app runs must not break a connection that ignores it.
    assert "ssl-ca" not in parse(url_to_cnf("mysql://u:pw@h/db?ssl-mode=REQUIRED&ssl-ca=/app/ca.pem"))


def test_mariadb_client_keeps_the_ca_for_require():
    # There `require` has to verify, so it needs the CA the URL names.
    lines = client_lines(url_to_cnf("mysql://u:pw@h/db?ssl-mode=REQUIRED&ssl-ca=/ca.pem", client="mariadb"))
    assert lines == CONNECTION_LINES + ["ssl", "ssl-verify-server-cert", 'ssl-ca="/ca.pem"']


@pytest.mark.parametrize(
    "query,expected",
    [
        ("ssl=true", "REQUIRED"),
        ("ssl", "REQUIRED"),
        ("ssl=1", "REQUIRED"),
        ("ssl=True", "REQUIRED"),
        ("ssl=require", "REQUIRED"),
        ("useSSL=true", "REQUIRED"),
        ("requireSSL=true", "REQUIRED"),
        ("require_ssl=true", "REQUIRED"),
        ("tls=skip-verify", "REQUIRED"),
        ("tls=preferred", "PREFERRED"),
        ("tls=true&ssl-ca=/ca.pem", "VERIFY_IDENTITY"),
        # Only an sslmode says what a CA file is for. Beside a plain switch it still asks for verification.
        ("ssl=true&ssl_ca=/ca.pem", "VERIFY_CA"),
        ("tls=skip-verify&ssl_ca=/ca.pem", "VERIFY_CA"),
        ("ssl_ca=/ca.pem&ssl_verify_cert=true", "VERIFY_CA"),
        ("ssl_ca=/ca.pem&ssl_verify_cert=true&ssl_verify_identity=true", "VERIFY_IDENTITY"),
        ("ssl_ca=/ca.pem&verify_ca=true", "VERIFY_CA"),
        ("ssl_ca=/ca.pem&verify_identity=true", "VERIFY_IDENTITY"),
        ("useSSL=true&requireSSL=true&verifyServerCertificate=true&ssl-ca=/ca.pem", "VERIFY_CA"),
        # The strictest request wins, in either order.
        ("sslmode=verify-full&ssl=true&ssl-ca=/ca.pem", "VERIFY_IDENTITY"),
        ("ssl=true&sslmode=disable", "REQUIRED"),
        ("sslmode=require&sslmode=disable", "REQUIRED"),
    ],
)
def test_other_libraries_tls_switches_become_a_mode(query, expected):
    assert parse(url_to_cnf("mysql://u:pw@h/db?" + query))["ssl-mode"] == expected


@pytest.mark.parametrize(
    "query",
    ["ssl=false", "ssl=False", "tls=false", "useSSL=false&allowPublicKeyRetrieval=true", "requireSSL=0", "ssl=", "ssl_verify_cert=false", "ssl-ca=", "sslmode="],
)
@pytest.mark.parametrize("client", ["mysql", "mariadb"])
def test_a_tls_switch_turned_off_asks_for_nothing(query, client):
    # Left at the client's default: using TLS after all is never less than was asked for.
    assert client_lines(url_to_cnf("mysql://u:pw@h/db?" + query, client=client)) == CONNECTION_LINES


@pytest.mark.parametrize("query", ["charset=utf8mb4", "connection_limit=5&pool_timeout=10", "serverTimezone=UTC"])
def test_parameters_unrelated_to_tls_are_ignored(query):
    assert client_lines(url_to_cnf("mysql://u:pw@h/db?" + query)) == CONNECTION_LINES


@pytest.mark.parametrize("separator", ["?", ";"])
def test_a_tls_setting_after_another_separator_is_not_lost(separator):
    # Someone who appends to a URL they cannot see may write a second '?'.
    lines = client_lines(url_to_cnf(f"mysql://u:pw@h/db?charset=utf8mb4{separator}sslmode=verify-full&ssl-ca=/ca.pem"))
    assert lines == CONNECTION_LINES + ["ssl-mode=VERIFY_IDENTITY", 'ssl-ca="/ca.pem"']


def test_the_refusal_also_names_the_way_to_switch_tls_off():
    # MySQL Connector/Python's ssl_disabled=true: sslmode=require would be the opposite of what the URL says.
    with pytest.raises(ValueError, match="'ssl_disabled'.*sslmode=disable"):
        url_to_cnf("mysql://u:pw@h/db?ssl_disabled=true")


@pytest.mark.parametrize("client", ["mysql", "mariadb"])
@pytest.mark.parametrize(
    "name,value",
    [
        ("sslmode", "SENTINEL"),
        ("ssl", "%7B%22rejectUnauthorized%22%3Atrue%2C%22SENTINEL%22%3A1%7D"),
        ("tls", "SENTINEL"),
        ("sslaccept", "SENTINEL"),
        ("sslpassword", "SENTINEL"),
        ("tls-version", "SENTINEL"),
        ("enabledTLSProtocols", "SENTINEL"),
        ("verify_ca", "SENTINEL"),
    ],
)
def test_a_tls_setting_it_cannot_pass_on_stops_the_connection(client, name, value):
    # Dropping it would connect with less protection than the URL asks for. The message names the setting, never its value.
    with pytest.raises(ValueError, match=f"'{name}'") as caught:
        url_to_cnf(f"mysql://u:pw@h/db?{name}={value}", client=client)
    assert "SENTINEL" not in str(caught.value)


@pytest.mark.parametrize("client", ["mysql", "mariadb"])
@pytest.mark.parametrize("name", ["ssl_verify_cert", "ssl_verify_identity", "verify_ca", "verify_identity", "verifyServerCertificate"])
@pytest.mark.parametrize("value", ["required", "prefer", "disable"])
def test_a_mode_name_on_a_verification_switch_is_refused(client, name, value):
    # PyMySQL reads ssl_verify_cert=required as "verify". Taken for the mode REQUIRED, it would verify nothing.
    with pytest.raises(ValueError, match=f"'{name}'"):
        url_to_cnf(f"mysql://u:pw@h/db?ssl-ca=/ca.pem&{name}={value}", client=client)


@pytest.mark.parametrize("query", ["sslmode=verify-ca", "sslmode=verify-full", "tls=true", "ssl_verify_cert=true", "verify_ca=true", "verifyServerCertificate=true"])
def test_mysql_client_needs_a_ca_to_verify(query):
    # The client refuses on its own, but its message names an option the user never sees.
    with pytest.raises(ValueError, match="ssl-ca="):
        url_to_cnf("mysql://u:pw@h/db?" + query)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:3307", "[::1]", "[::1]:3307"])
@pytest.mark.parametrize("mode", ["verify-ca", "verify-full"])
def test_mariadb_client_needs_a_ca_to_verify_on_a_loopback_address(host, mode):
    # From 11.4 it drops ssl-verify-server-cert there, without a word, unless it is given a CA.
    with pytest.raises(ValueError, match="ssl-ca="):
        url_to_cnf(f"mysql://u:pw@{host}/db?sslmode={mode}", client="mariadb")
    assert "ssl-verify-server-cert" in client_lines(url_to_cnf(f"mysql://u:pw@{host}/db?sslmode={mode}&ssl-ca=/ca.pem", client="mariadb"))
    assert "ssl-verify-server-cert" in client_lines(url_to_cnf(f"mysql://u:pw@{host}/db?sslmode={mode}&ssl-capath=/cas", client="mariadb"))


def test_mariadb_client_may_use_tls_without_a_ca_on_a_loopback_address():
    # `require` promises encryption, not verification.
    assert client_lines(url_to_cnf("mysql://u:pw@127.0.0.1/db?sslmode=require", client="mariadb"))[-2:] == ["ssl", "ssl-verify-server-cert"]


@pytest.mark.parametrize("database", ["/db", "/", ""])
@pytest.mark.parametrize("query", ["ssl-ca=/home/me@corp.example/ca.pem", "charset=utf8mb4&ssl-ca=/home/me@corp.example/ca.pem", "x=a@b&sslmode=require"])
def test_a_raw_at_sign_in_a_parameter_is_refused(database, query):
    # The split on the last '@' would take the rest of the path for the host, and drop the TLS setting with the parameters.
    with pytest.raises(ValueError, match="%40") as caught:
        url_to_cnf(f"mysql://u:SENTINEL@h{database}?{query}")
    assert "SENTINEL" not in str(caught.value)


def test_an_encoded_at_sign_in_a_parameter_is_kept():
    assert parse(url_to_cnf("mysql://u:pw@h/db?ssl-ca=/home/me%40corp.example/ca.pem"))["ssl-ca"] == '"/home/me@corp.example/ca.pem"'


@pytest.mark.parametrize("password", ["p@x?y", "p@x=y?z", "p?y=z@x", "p@x/y=z"])
def test_a_raw_password_that_only_resembles_a_url_still_works(password):
    cnf = parse(url_to_cnf(f"mysql://u:{password}@h/db"))
    assert (cnf["host"], cnf["password"]) == ("h", f'"{password}"')


LONG = "a" * 4086


@pytest.mark.parametrize("client", ["mysql", "mariadb"])
@pytest.mark.parametrize(
    "url",
    [
        f"mysql://u:pw@h/db?sslmode=verify-full&ssl-ca={LONG}skip-ssl%23",
        f"mysql://u:{LONG}SENTINEL@h/db",
        f"mysql://u:pw@h/{LONG}SENTINEL",
        f"mysql://u:pw@{LONG}SENTINEL/db",
        f"mysql://u:pw@h:3306{LONG}SENTINEL/db",
        "mysql://u:" + "%C3%A9" * 2100 + "@h/db",  # bytes count, not characters
        "mysql://u:" + "%22" * 2100 + "@h/db",  # and so do the backslashes added in front of quotes
    ],
)
def test_a_value_too_long_for_an_option_file_line_is_refused(client, url):
    # MariaDB's clients and MySQL's before 8.0 read a line of 4 KB as two, so the end of a long value becomes an option.
    with pytest.raises(ValueError, match="too long") as caught:
        url_to_cnf(url, client=client)
    assert "SENTINEL" not in str(caught.value)
    assert "aaa" not in str(caught.value)


@pytest.mark.parametrize("client", ["mysql", "mariadb"])
def test_a_certificate_path_cannot_add_option_lines(client):
    with pytest.raises(ValueError, match="unsupported control characters"):
        url_to_cnf("mysql://u:pw@h/db?ssl-ca=/ca.pem%0Ainit-command%3DSELECT%201", client=client)


def test_the_read_only_command_reaches_the_cli_group_only():
    # In [client] it would stop mysqldump and the other tools, which do not know the option.
    ini = url_to_cnf("mysql://u:pw@h/db")
    assert ini.splitlines() == CONNECTION_LINES + READ_ONLY_GROUP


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
        input="mysql://u:pw@h/db?sslmode=require",
        capture_output=True,
        text=True,
        env={"PATH": str(tmp_path)},
        check=True,
    ).stdout


def test_cli_writes_mariadb_options_when_the_installed_client_is_mariadb(tmp_path):
    ini = convert_with_client_on_path(tmp_path, "mysql  Ver 15.1 Distrib 10.5.29-MariaDB, for Linux (aarch64) using  EditLine wrapper")
    assert client_lines(ini) == CONNECTION_LINES + ["ssl", "ssl-verify-server-cert"]


def test_cli_writes_ssl_mode_when_the_installed_client_is_mysql(tmp_path):
    ini = convert_with_client_on_path(tmp_path, "mysql  Ver 8.0.36 for Linux on x86_64 (MySQL Community Server - GPL)")
    assert client_lines(ini) == CONNECTION_LINES + ["ssl-mode=REQUIRED"]


def test_cli_writes_ssl_mode_when_no_client_is_installed(tmp_path):
    ini = convert_with_client_on_path(tmp_path, None)
    assert client_lines(ini) == CONNECTION_LINES + ["ssl-mode=REQUIRED"]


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
        pytest.skip("mysql client not installed")  # ty: ignore[too-many-positional-arguments]  -- ty misreads pytest 8.x's decorated skip()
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
            pytest.skip("client does not support isolated --no-login-paths parsing")  # ty: ignore[too-many-positional-arguments]  -- ty misreads pytest 8.x's decorated skip()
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
    # Exactly the converter's own command: nothing in the URL could add one.
    assert result.stdout.count("--init-command=") == 1
    assert "--init-command=SET SESSION TRANSACTION READ ONLY" in result.stdout


@pytest.mark.parametrize("mode", ["disable", "prefer", "require", "verify-ca", "verify-full"])
def test_installed_client_knows_every_option_the_cli_writes(tmp_path, mode):
    mysql = shutil.which("mysql")
    if mysql is None:
        pytest.skip("mysql client not installed")  # ty: ignore[too-many-positional-arguments]  -- ty misreads pytest 8.x's decorated skip()
    converted = subprocess.run(
        [sys.executable, str(MODULE)],
        input="mysql://reader:secret@h/db?ssl-ca=/ca.pem&ssl-capath=/cas&ssl-cert=/c.pem&ssl-key=/k.pem&sslmode=" + mode,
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
