# SPDX-License-Identifier: AGPL-3.0-only
"""What the assistant gets to see of a settings file: the command to run, never a password written into it."""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "src" / "mysql_url_to_cnf"
SCRIPT = SOURCE / "connection_cmd.py"
SECRET = "s3cr3t"


@pytest.fixture
def settings(tmp_path):
    def write(text):
        path = tmp_path / "it's here" / ".claude" / "mysql-client.local.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    return write


def run(*args, cwd=None):
    done = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], cwd=cwd, capture_output=True, text=True)
    return done.returncode, done.stdout, done.stderr


def frontmatter(value):
    return f"---\n# a comment\nconnection_cmd: {value}\n---\n\n# Notes\nconnection_cmd: not this one\n"


@pytest.mark.parametrize(
    "value,command",
    [
        ("make db-url ENV=dev", "make db-url ENV=dev"),
        ("  vault read -field=url secret/db   ", "vault read -field=url secret/db"),
        ("vault read x  # the reader", "vault read x"),
        ("echo 'a #b'", "echo 'a #b'"),
        ('"op read \\"op://Eng/db/url\\""', 'op read "op://Eng/db/url"'),
        ("'printf ''%s'' x'  # quoted", "printf '%s' x"),
        ('|\n  set -a; . ./.env\n\n  echo "$DB_URL"', 'set -a; . ./.env\n\necho "$DB_URL"'),
        ("|-\n    if x; then\n      y\n    fi", "if x; then\n  y\nfi"),
        (">-\n  aws secretsmanager\n  get-secret-value", "aws secretsmanager get-secret-value"),
        (">-\n  aws x \\\n    --secret-id db \\\n    --output text\n  | cat", "aws x \\\n  --secret-id db \\\n  --output text\n| cat"),
        (">\n  if x; then\n    . ./.env\n  fi;\n  y\n\n  z", "if x; then\n  . ./.env\nfi; y\nz"),
        ("|2\n    x\n  y", "x\ny"),
        ("make url\n\n  ENV=dev", "make url\nENV=dev"),
        ("aws secretsmanager\n  get-secret-value", "aws secretsmanager get-secret-value"),
        # The password comes from somewhere else, so there is nothing to hide.
        ('echo "mysql://app:$DB_PW@h/db"', 'echo "mysql://app:$DB_PW@h/db"'),
        ('echo "mysql://app:${DB_PW}@h/db"', 'echo "mysql://app:${DB_PW}@h/db"'),
        ('echo "mysql://app:$(pass show db)@h/db"', 'echo "mysql://app:$(pass show db)@h/db"'),
        ("printf 'mysql://app:%s@h/db' \"$(pass show db)\"", "printf 'mysql://app:%s@h/db' \"$(pass show db)\""),
        ("echo 'mysql://app:'\"$PW\"'@h/db'", "echo 'mysql://app:'\"$PW\"'@h/db'"),
        ('echo "$(vault read -field=url db)&ssl-ca=/etc/ca.pem"', 'echo "$(vault read -field=url db)&ssl-ca=/etc/ca.pem"'),
        ('echo "mysql://app@$HOST/db"', 'echo "mysql://app@$HOST/db"'),
    ],
)
def test_a_command_is_printed_as_it_is(settings, value, command):
    assert run(settings(frontmatter(value))) == (0, command + "\n", "")


@pytest.mark.parametrize(
    "command",
    [
        # URLs put together from a secret that is JSON, from .env, from the environment: a template has the password's place
        r"""aws secretsmanager get-secret-value --secret-id rds | jq -r '"mysql://\(.username):\(.password|@uri)@\(.host):\(.port)/\(.dbname)"'""",
        r"""vault kv get -format=json db | jq -r '.data | "mysql://" + .user + ":" + (.password|@uri) + "@" + .host + "/shop"'""",
        r"sed -nE 's#^DB_PASSWORD=(.*)#mysql://app:\1@localhost:3306/shop#p' .env",
        r"pass show db | sed 's#.*#mysql://app:&@h/db#'",
        """python3 -c "import os; print(f'mysql://app:{os.environ[\\"PW\\"]}@h/db')" """.strip(),
        """python3 -c 'import os; print("mysql://app:" + os.environ["PW"] + "@h/db")'""",
        """ruby -e 'puts "mysql://app:#{ENV["PW"]}@h/db"'""",
        """awk -F: '{print "mysql://"$1":"$2"@h/db"}' login""",
        """sh -c 'echo "mysql://app:$PW@h/db"'""",
        'echo "mysql://${DB_USER:-app}:$DB_PW@db/shop"',
        'echo "mysql://app:${DB_PW//@/%40}@db/shop"',
        'echo "mysql://app:${DB_PW:?set it}@db/shop"',
        'echo "mysql://app:$(printf %s "$PW" | jq -sRr @uri)@db/shop"',
        """printf 'mysql://%s:%s@%s/db' app "$PW" db.internal""",
        'PW=$(pass show db); echo "mysql://app:$PW@h/db"',
        # A host, a port and a file name are no password
        "make url | sed 's#mysql://db:3306#mysql://app@localhost:3307#'",
        "grep -oE 'mysql://[^:]+:[^@]+@[^ ]+' .env",
        "echo mysql://localhost:3306/db | cat",
        "curl -s https://vault.internal:8200/v1/db | jq -r .data.url",
        "PASSWORD_STORE_DIR=/srv/pass pass show db/url",
        "make mysql-url SHOW_PASSWORD=1",
        "bw get password db-url",
    ],
)
def test_a_command_without_a_password_is_not_refused(settings, command):
    assert run(settings(frontmatter("|\n  " + command))) == (0, command + "\n", "")


LITERALS = [
    (f"echo 'mysql://app:{SECRET}@h/db'", f"mysql://app:{SECRET}@h/db"),
    (f'echo "mysql://app:{SECRET}@h/db?a=1&b=2"', f"mysql://app:{SECRET}@h/db?a=1&b=2"),
    (f"echo mysql://app:{SECRET}@h/db", f"mysql://app:{SECRET}@h/db"),
    (f"echo -n 'MariaDB://app:{SECRET}@h/db'", f"MariaDB://app:{SECRET}@h/db"),
    (f"echo 'mysql://app:{SECRET}$x`y;z@h/db'", f"mysql://app:{SECRET}$x`y;z@h/db"),
    (f"echo 'mysql://app:{SECRET} two words@h/db'", f"mysql://app:{SECRET} two words@h/db"),
    (f"echo 'mysql://app:{SECRET} #3@h/db'  # dev", f"mysql://app:{SECRET} #3@h/db"),
    (f"printf '%s' 'mysql://app:{SECRET}%40@h/db'", f"mysql://app:{SECRET}%40@h/db"),
    (f"printf '%s\\n' 'mysql://app:{SECRET}@h/db'", f"mysql://app:{SECRET}@h/db"),
    (f"printf 'mysql://app:{SECRET}%%40@h/db\\n'", f"mysql://app:{SECRET}%40@h/db"),
    (f"mysql://app:{SECRET}@h/db", f"mysql://app:{SECRET}@h/db"),  # no command at all, the likeliest slip
    (f'"mysql://app:{SECRET}@h/db"', f"mysql://app:{SECRET}@h/db"),
    (f"|\n  echo 'mysql://app:{SECRET}@h/db'", f"mysql://app:{SECRET}@h/db"),
    (f"|\n  echo 'mysql://app:{SECRET}@h/db'  # dev", f"mysql://app:{SECRET}@h/db"),
    (f"echo 'mysql://app:${SECRET}@h/db';", f"mysql://app:${SECRET}@h/db"),
    (f'echo "mysql://app:{SECRET}\\$\\$\\\\x@h/db"', f"mysql://app:{SECRET}$$\\x@h/db"),
    (f"echo -e 'mysql://app:{SECRET}@h/db'", f"mysql://app:{SECRET}@h/db"),
    # A bare URL isn't shell: nothing in it means anything
    (f"mysql://app:${SECRET}@h/db", f"mysql://app:${SECRET}@h/db"),
    (f"mysql://app:{SECRET} two\\w'x@h/db?a=1&b=2", f"mysql://app:{SECRET} two\\w'x@h/db?a=1&b=2"),
    (f"mysql://app@server:{SECRET}@h/db?a=1&b=2", f"mysql://app@server:{SECRET}@h/db?a=1&b=2"),
    # The converter turns these down; it must not take the password to find that out
    (f"mysql2://app:{SECRET}@h/db", f"mysql2://app:{SECRET}@h/db"),
    (f"echo 'mysql+mysqldb://app:{SECRET}@h/db'", f"mysql+mysqldb://app:{SECRET}@h/db"),
]


@pytest.mark.parametrize("value,url", LITERALS)
def test_a_literal_url_stays_out_of_sight(settings, value, url):
    # Up to 0.7.0 the assistant read the file and typed the command, so the password was in the transcript and, while it
    # ran, in the process list. Now it gets a command that fetches the URL from the file.
    path = settings(frontmatter(value))
    code, command, err = run(path)
    assert (code, err) == (0, "") and SECRET not in command
    assert shlex.split(command) == ["python3", str(SCRIPT), "--url", str(path)]
    assert run(*shlex.split(command)[2:]) == (0, url + "\n", "")


def test_the_printed_command_feeds_the_converter_from_any_folder(settings, tmp_path):
    path = settings(frontmatter(f"echo 'mysql://app:{SECRET}@h/db'"))
    _, command, _ = run(path.name, cwd=path.parent)  # named by a relative path, run from elsewhere
    done = subprocess.run(["sh", "-c", f'{command.strip()} | python3 "$0"', str(SOURCE / "__init__.py")], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 0 and f'password="{SECRET}"' in done.stdout


@pytest.mark.parametrize(
    "value",
    [
        f"echo 'mysql://app:{SECRET}@h/db' | sed s/db/app/",
        f'echo "mysql://app:{SECRET}@$HOST/db"',
        f'echo "mysql://app:{SECRET}$X@h/db"',
        f'echo "mysql://app:${{PW:-{SECRET}}}@h/db"',
        f"FOO=1 echo mysql://app:{SECRET}@h/db",
        f"echo 'mysql://app:{SECRET}@h/db",
        f"|\n  . ./.env\n  echo 'mysql://app:{SECRET}@h/db'",
        # a user with an @, a password that looks like a variable or has a space, another scheme
        f"echo 'mysql://app@server:{SECRET}@h/db' | head -1",
        f'echo "mysql://$(id -un):{SECRET}@h/db"',
        f"cat ca.txt; echo 'mysql://app:${SECRET}@h/db'",
        f"echo 'mysql://app:{SECRET} two@h/db' | cat",
        f"echo mysql://app:{SECRET} two@h/db",
        f"echo 'mysql2://app:{SECRET}@h/db' | sed s/mysql2/mysql/",
        f"curl -s https://app:{SECRET}@vault.internal/db",
        # the password beside the URL
        f"PW='{SECRET}'; echo \"mysql://app:$PW@h/db\"",
        f'|\n  export X={SECRET}\n  echo "mysql://app:${{X}}@h/db"',
        f"PW={SECRET} make db-url",
        f"make db-url DB_PASSWORD={SECRET}",
        f"get-url --password={SECRET}",
        f"printf 'mysql://%s:%s@%s/%s' app {SECRET} h db",
        f"printf 'mysql://app:%s@h/db' '{SECRET}'",
        f"echo \"mysql://app:$(printf %s '{SECRET}' | jq -sRr @uri)@h/db\"",
        f'echo "mysql://app:$(jq -sRr @uri <<< {SECRET})@h/db"',
        f'echo "mysql://app:`echo {SECRET}`@h/db"',
        # inside something else
        f"sh -c 'X={SECRET}; echo \"mysql://app:$X@h/db\"'",
        f"sh -c \"echo mysql://app:'{SECRET}'@h/db\"",
        f"""python3 -c 'print("mysql://app:{SECRET}@h/db")'""",
        f"""python3 -c 'print("mysql://app:" + "{SECRET}" + "@h/db")'""",
        f"sed 's#mysql://db:3306#mysql://app:{SECRET}@h#' url",
        f"echo $(echo 'mysql://app:{SECRET}@h/db')",
        f"|\n  cat <<EOF\n  mysql://app:{SECRET}@h/db\n  EOF",
        f"|\n  make url  # was mysql://app:{SECRET}@h/db",
        f"|\n  make url  # was echo 'mysql://app:$k {SECRET}@h/db'",
        f"|\n  # don't use mysql://app:{SECRET}@h/db\n  make url",
        # what the shell would turn into another URL than the one written there
        f"echo -e 'mysql://app:{SECRET}\\x41@h/db'",
        f"printf 'mysql://app:{SECRET}\\x41@h/db'",
        f"echo $'mysql://app:{SECRET}\\x41@h/db'",
        f"echo mysql://app:{SECRET}{{a,b}}@h/db",
    ],
)
def test_a_password_inside_a_longer_command_is_refused(settings, value):
    # Neither shown nor run behind the user's back: the permission prompt has to show whatever gets executed.
    path = settings(frontmatter(value))
    for args in ((path,), ("--url", path)):
        code, out, err = run(*args)
        assert (code, out) == (2, "") and SECRET not in err
        assert ("password" if args == (path,) else "no literal URL") in err


def test_a_bare_url_with_a_command_in_it_is_refused(settings):
    # Without an echo it is no command, and as a URL its password would be the text `$(pass show db)`.
    code, out, err = run(settings(frontmatter("mysql://app:$(pass show db)@h/db")))
    assert (code, out) == (2, "") and "echo" in err


@pytest.mark.parametrize(
    "text",
    [
        "",
        "connection_cmd: x\n",
        "---\n---\n",
        "---\nconnection_cmd:\n---\n",
        "---\nconnection_cmd: ''\n---\n",
        "---\nconnection_cmd: # todo\n---\n",
        "---\nother: x\n---\nconnection_cmd: x\n",
    ],
)
def test_no_command(settings, text):
    code, out, err = run(settings(text))
    assert (code, out) == (1, "") and "no connection_cmd" in err


def test_a_file_saved_on_windows(settings):
    assert run(settings("\ufeff---\r\nconnection_cmd: make url\r\n---\r\n")) == (0, "make url\n", "")


def test_what_it_cannot_read_it_does_not_quote(settings, tmp_path):
    for value in (f'"echo mysql://app:{SECRET}@h/db', f"'echo {SECRET}' and more", f'"echo \\q{SECRET}"'):
        code, out, err = run(settings(frontmatter(value)))
        assert (code, out) == (2, "") and SECRET not in err and "Traceback" not in err
    code, out, err = run(tmp_path / "gone.md")
    assert (code, out) == (2, "") and "gone.md" in err and "Traceback" not in err
    assert run()[0] == run("--url")[0] == run("a", "b")[0] == 2
