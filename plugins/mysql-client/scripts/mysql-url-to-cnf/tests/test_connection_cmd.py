# SPDX-License-Identifier: AGPL-3.0-only
"""What the assistant gets to see of a settings file: the command to run, never a password written into it."""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from mysql_url_to_cnf import connection_cmd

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


def test_a_setting_that_is_there_twice_is_refused(settings):
    # YAML takes the last one. Going by the other one without a word would query another database.
    code, out, err = run(settings("---\nconnection_cmd: make dev\nconnection_cmd: make prod\n---\n"))
    assert (code, out) == (2, "") and "more than once" in err


def output(settings, command):
    """The same as `run`, without a new process for each of many commands. None: refused."""
    block = "".join(f"  {line}\n" if line else "\n" for line in command.split("\n"))
    path = settings(f"---\nconnection_cmd: |\n{block}---\n")
    try:
        return connection_cmd.main([str(path)])
    except connection_cmd.Refused as exc:
        assert SECRET not in str(exc)
        return None


WITHOUT_A_PASSWORD = r"""
kubectl -n shop get secret db -o jsonpath='mysql://{.data.username}:{.data.password}@db/shop'
kubectl get secret db -o go-template='mysql://{{.data.username|base64decode}}:{{.data.password|base64decode}}@127.0.0.1:3307/shop{{"\n"}}'
kubectl get secret db --template='mysql://app:{{ index .data "db-password" | base64decode }}@db/shop'
gomplate -i 'mysql://app:{{ (ds "vault" "secret/db").password }}@db/shop'
consul-template -once -dry -template <(echo 'mysql://app:{{with secret "secret/db"}}{{.Data.password}}{{end}}@db/shop')
echo 'mysql://{{ op://Eng/db/username }}:{{ op://Eng/db/password }}@db.internal/shop' | op inject
echo "mysql://reader:op://Eng/db/password@db.internal/shop" | op inject
DB_PASSWORD="op://Eng/db/password" op run --no-masking -- sh -c 'echo "mysql://app:$DB_PASSWORD@h/db"'
envsubst <<< 'mysql://$DB_USER:$DB_PASSWORD@db/shop'
echo 'mysql://${DB_USER}:${DB_PASSWORD}@db/shop' | envsubst
grep ^DB_PASSWORD .env | cut -d= -f2 | xargs printf 'mysql://app:%s@127.0.0.1:3307/shop\n'
pass show shop/db | head -1 | xargs -I{} echo 'mysql://reader:{}@db.internal/shop'
security find-generic-password -s shop-db -w | xargs -I % echo mysql://reader:%@db.internal/shop
printf -v url 'mysql://app:%s@h/db' "$DB_PASSWORD"; echo "$url"
printf -- 'mysql://app:%s@h/db' "$DB_PASSWORD"
echo '{"pw":"'"$PW"'"}' | jq -r '"mysql://app:\(.pw|@uri)@h/db"'
HOST=127.0.0.1; PORT=3307; jq -r "\"mysql://app:\(.password)@$HOST:$PORT/shop\"" db.json
HOST=127.0.0.1; python3 -c "import json; c=json.load(open('db.json')); print(f\"mysql://app:{c['password']}@$HOST/shop\")"
HOST=localhost; PORT=3307; echo "mysql://$HOST:$PORT/shop"
echo "mysql://[::1]:3306/shop" | cat
curl -s "http://localhost:${CONFIG_PORT:-8080}/db-url"
PORT=8200; curl -s "https://vault.internal:$PORT/v1/db" | jq -r .url
sed 's|^|mysql://app:|; s|$|@db/shop|' ~/.pw
pass show db | sed 's|^|mysql://app:|;s|$|@db/shop|'
pass show db | sed -e 's/%/%25/g' -e 's/@/%40/g' -e 's#^#mysql://reader:#' -e 's#$#@db.internal/shop#'
sed -nE 's|^DATABASE_URL=(mysql://[^:]+:[^@]+)@db(:[0-9]+)?/(.*)$|\1@127.0.0.1:3307/\3|p' .env
sed -E 's#^(mysql://[^:]+:.+)@db:3306/#\1@localhost:3307/#' ~/.db.url
sed 's/^/mysql:\/\/app:/; s/$/@db\/shop/' ~/.pw
sed "s|__PASSWORD__|$(cat ~/.pw)|" <<< 'mysql://app:__PASSWORD__@db/shop'
grep ^DB_PASSWORD= .env | sed 's/^DB_PASSWORD=//'
perl -pe 's#(mysql://\w+:[^@]+)@db#$1\@localhost#' ~/.db.url
perl -lne 'print "mysql://app:$1\@127.0.0.1/shop" if /^DB_PASSWORD=(.+)$/' .env
perl -e 'print "mysql://app:".$ENV{DB_PASSWORD}."\@db/shop"'
perl -MJSON::PP -0777 -ne '$c=decode_json($_); print "mysql://$c->{user}:$c->{password}\@$c->{host}/shop\n"' db.json
php -r '$e=parse_ini_file(".env"); echo "mysql://app:".rawurlencode($e["DB_PASSWORD"])."@db/shop";'
php -r 'require "wp-config.php"; echo "mysql://".DB_USER.":".rawurlencode(DB_PASSWORD)."@".DB_HOST."/".DB_NAME;'
python3 -c 'import os; password=os.environ["PW"]; print(f"mysql://app:{password}@h/db")'
python3 -c 'password=open("/run/pw").read(); print(f"mysql://app:{password}@h/db")'
ssh bastion 'grep ^DB_PASSWORD= /srv/.env | cut -d= -f2-'
awk -F= '/USER/{u=$2}/PASS/{p=$2}END{print "mysql://"u":"p"@127.0.0.1/shop"}' .env
PW=$(case $ENV in dev) pass show dev;; *) pass show db;; esac); echo "mysql://app:$PW@h/db"
cd "$PWD/infra" && make url PWD=/srv
ssh bastion 'PW=$(cat /srv/pw); echo "mysql://app:$PW@h/db"'
ssh bastion "echo \"mysql://app:\$(cat /srv/pw)@h/db\""
aws secretsmanager get-secret-value --secret-id db --query '{password: password}'
docker run --rm --env=DB_PASSWORD shop print-url
docker run --rm mysql:8@sha256:0a1b2c print-url
get-url --password-file=/run/secrets/db
get-url --password="$(cat /run/secrets/db)"
get-url --password=file:/run/secrets/db
get-url --password=env:DB_PASSWORD
get-url --password=- < ~/.pw
get-url --show-password true --env dev
lpass show --password shop-db | xargs printf 'mysql://app:%s@db/shop'
SUDO_ASKPASS=/usr/bin/ssh-askpass sudo -A cat /etc/shop/db.url
TOKEN=/var/run/secrets/kubernetes.io/serviceaccount/token get-url
PW=$(pass show db || { echo "no password" >&2; exit 1; }); echo "mysql://app:$PW@db/shop"
PW=$(case $ENV in dev) pass show dev;; *) echo "unknown env: $ENV" >&2; exit 1;; esac); echo "mysql://app:$PW@db/shop"
PASSWORD=$(echo shop/dev/db | xargs pass show); echo "mysql://app:$PASSWORD@db/shop"
psql -At ops <<< "select usr, pw, host from connections where env = 'dev'" | awk -F'|' '{print "mysql://"$1":"$2"@"$3"/shop"}'
terraform console <<< var.db_password | xargs printf 'mysql://app:%s@db.internal/shop'
ssh dev 'PW="$(grep "^DB_PASSWORD=" .env | cut -d= -f2-)"; echo "mysql://app:$PW@h/db"'
bash -c 'read -rs -p "Password: " p < /dev/tty; echo "mysql://app:$p@db/shop"'
bash -c 'password=""; read -r password < /run/secrets/db; echo "mysql://app:$password@db/shop"'
docker compose exec -T app sh -c 'PASS="$(cat "$DB_PASSWORD_FILE")"; echo "mysql://$DB_USER:$PASS@127.0.0.1:3307/$DB_NAME"'
perl -ne 'print "mysql://app:$1\@db/shop" if /password="([^"]+)"/' settings.xml
case $url in mysql://*:*@*) echo "$url" ;; *) echo "not a mysql:// URL" >&2; exit 1 ;; esac
uvx --from git+ssh://git@gitlab.internal:2222/tools/db-url.git@main db-url dev
curl -s "https://vault.internal:8200/v1/secret/data/users/jane@corp.com/db" | jq -r .data.data.url
curl -s "http://localhost:8080/db-url?owner=jane@corp.com"
php -r 'require "configuration.php"; $c = new JConfig; echo "mysql://$c->user:$c->password@$c->host/$c->db";'
node -p '`mysql://app:${process.env.PW.replace("@", "%40")}@db/shop`'
ruby -e 'puts "mysql://app:#{ENV["PW"].gsub("@", "%40")}@db/shop"'
tomlq -r '.database | "mysql://\(.user):\(.password)@\(.server)/\(.name)"' config.toml
mysql --login-path=ops -Ne "select concat('mysql://',user,':',password,'@',host,'/',db) from ops.connections where name='dev'"
make url | sed 's#@db:3306#@127.0.0.1:3307#'
envsubst <<< 'mysql://$DB_USER:$DB_PASSWORD_URLENCODED@$DB_HOST/shop'
make url  # the password: from vault
make url  # password: see 1Password
""".strip().split("\n") + [
    "PW=$(\n  pass show db  # the app's password\n)\necho \"mysql://app:$PW@db/shop\"",
    "PW=$(\n  # don't print this\n  pass show db\n)\necho \"mysql://app:$PW@db/shop\"",
    "url=$(python3 - <<'EOF'\n# doesn't need more :)\nc = json.load(open(\"db.json\"))\nprint(\"mysql://app:%s@h/shop\" % c[\"password\"])\nEOF\n)\necho \"$url\"",
    "url=$(cat <<-'EOF' | sh\n\techo it\\'s\n\tEOF\n)\necho \"$url\"",
    'python3 - <<\'EOF\'\npassword = None\nfor line in open(".env"):\n    if line.startswith("DB_PASSWORD="):\n        password = line.split("=", 1)[1].strip()\nprint(f"mysql://app:{password}@127.0.0.1:3307/shop")\nEOF',
    'python3 - <<\'EOF\'\nimport getpass\npw = getpass.getpass("DB password: ")\nprint(f"mysql://app:{pw}@h/db")\nEOF',
    'python3 - <<\'EOF\'\n"""Print mysql://user:password@host/db."""\nimport keyring\nprint("mysql://app:" + keyring.get_password("shop", "app") + "@db/shop")\nEOF',
    "python3 - <<'EOF'\npw = open(\"db.json\").read().split('\"')[7]\nprint(f\"mysql://app:{pw.replace('@', '%40')}@h/db\")\nEOF",
    'url=$(make -s db-url)\n[[ $url == mysql://* ]] || { echo "expected mysql://user:password@host/db" >&2; exit 1; }\necho "$url"',
    "# prints mysql://user:pass@host/db\nmake db-url",
    "ssh dev sh <<'EOF' | sed 's#.*#mysql://app:&@127.0.0.1:3307/shop#'\ngrep ^DB_PASSWORD= .env | cut -d= -f2-\nEOF",
    "python3 - <<'EOF'\nimport json\nc = json.load(open(\"db.json\"))\nprint(f\"mysql://{c['user']}:{c['password']}@{c['host']}/shop\")\nEOF",
    "python3 - <<'EOF'\nimport json\nc = json.load(open(\"db.json\"))\nprint(\"mysql://%s:%s@%s/shop\" % (c[\"user\"], c[\"password\"], c[\"host\"]))\nEOF",
    'ruby - <<\'EOF\'\nc = YAML.load_file("database.yml")["dev"]\nputs "mysql://#{c["username"]}:#{c["password"]}@#{c["host"]}/shop"\nEOF',
    'cat <<EOF\nmysql://app:$(pass show db)@h/db?program_name=bob\'s\nEOF',
    "bash <<'EOF'\n. ./.env\necho \"mysql://app:$PW@h/db\"\nEOF",
    "# prints mysql://user:password@host/db\nmake db-url",
    "cat ~/.db.url  # mysql://app:***@db:3306/shop",
    "# don't change: DB_PASSWORD comes from the vault\nmake db-url",
]  # fmt: skip


@pytest.mark.parametrize("command", WITHOUT_A_PASSWORD)
def test_the_usual_ways_to_fetch_a_password_are_not_taken_for_one(settings, command):
    assert output(settings, command) == command


WITH_A_PASSWORD = r"""
awk -F= '/^DB_HOST=/{print "mysql://app:s3cr3t@" $2 "/shop"}' .env
docker compose port db 3306 | awk -F: '{print "mysql://root:s3cr3t@127.0.0.1:" $2 "/shop"}'
awk '{print "mysql://"$1":s3cr3t@h/db"}' users
node -p '`mysql://app:s3cr3t@${require("./config").host}/shop`'
node -e 'if (process.env.CI) { console.log("mysql://app:s3cr3t@h/db") }'
python3 -c 'print(["mysql://app:s3cr3t@h/db"][0])'
python3 -c 'print({"dev": "mysql://app:s3cr3t@h/db"}["dev"])'
python3 -c 'print("mysql://app:" + '"'s3cr3t'"' + "@h/db")'
python3 -c 'pw="s3cr3t"; print(f"mysql://app:{pw}@h/db")'
php -r '$c=["url"=>"mysql://app:s3cr3t@h/db"]; echo $c["url"];'
php -r 'echo "mysql://app:"."s3cr3t"."@h/db";'
perl -ne 'if (/^HOST=(.*)/) { print "mysql://app:s3cr3t\@$1/db" }' .env
jq -r '.host | "mysql://app:s3cr3t@\(.)/db"' x.json
sed 's/^/mysql:\/\/app:s3cr3t@/' hosts
docker inspect -f '{{range .NetworkSettings.Networks}}mysql://root:s3cr3t@{{.IPAddress}}/shop{{end}}' db
docker inspect -f '{{.NetworkSettings.IPAddress}}' db | xargs -I{} echo 'mysql://root:s3cr3t@{}/shop'
ssh bastion 'f() { echo "mysql://app:s3cr3t@h/db"; }; f'
ssh bastion 'PW=s3cr3t; echo "mysql://app:$PW@h/db"'
ssh bastion "cd /srv/shop && DB_PASSWORD=s3cr3t ./print-url"
CREDS=app:s3cr3t; echo "mysql://$CREDS@h/db"
DB_PASSWORD=${DB_PASSWORD:-s3cr3t}; echo "mysql://app:$DB_PASSWORD@h/db"
PW=$(case $ENV in dev) echo s3cr3t;; *) pass show db;; esac); echo "mysql://app:$PW@h/db"
PW='a s3cr3t' make url
printf '%s' 'mysql://app:' s3cr3t '@h/db'
echo '{"p":"s3cr3t"}' | jq -r '"mysql://app:\(.p)@h/db"'
awk '{print "mysql://" $1 ":" "s3cr3t" "@h/db"}' users
./conn2url "Server=h;Uid=app;Pwd=s3cr3t;"
BASE=mysql://app:s3cr3t; echo "$BASE@h/db"
REST=s3cr3t@h/db; echo "mysql://app:$REST"
PW=s3; PW+=s3cr3t; echo "mysql://app:$PW@h/db"
echo "mysql://root:${MYSQL_ROOT_PASSWORD:-${DB_PASSWORD:-s3cr3t}}@127.0.0.1:3306/shop"
. ./.env; : "${PW:=s3cr3t}"; echo "mysql://app:$PW@h/db"
: ${DB_PASSWORD:=s3cr3t}; ./print-url
echo "mysql://app:$(if [ "$ENV" = dev ]; then echo s3cr3t; else pass show db; fi)@h/db"
echo "mysql://app:$(case $ENV in dev) echo s3cr3t;; esac)@h/db"
echo "mysql://app:$(pass show db || echo s3cr3t)@h/db"
printf %s 's3cr3t' | jq -sRr '"mysql://app:\(@uri)@h/db"'
echo '{"password":"s3cr3t"}' | jq -r '"mysql://app:\(.password)@h/db"'
echo s3cr3t | sed 's#.*#mysql://app:&@h/db#'
xargs -I{} echo 'mysql://app:{}@h/db' <<< s3cr3t
echo app:s3cr3t@h/db | sed 's#^#mysql://#'
printf -v url 'mysql://app:%s@h/db' s3cr3t; echo "$url"
printf '%s%s%s' 'mysql://app:' s3cr3t '@h/db'
P=s3cr3t; jq -r "\"mysql://\(.user):$P@\(.host)/db\"" db.json
P=s3cr3t; python3 -c "import os; print(f'mysql://{os.environ[\"USER\"]}:$P@h/db')"
echo "$DB_CONNECTION://root:s3cr3t@$DB_HOST/$DB_DATABASE"
echo "mysql://app:${DB_PASSWORD:-it's3cr3t}@db/shop"
echo "${DB_CONNECTION}://$DB_USERNAME:${DB_PASSWORD:-s3cr3t}@$DB_HOST/$DB_DATABASE"
curl -s "$CONFIG_PROTO://root:s3cr3t@config.internal/url"
python3 -c 'pw="s3cr3tpass"; print(f"mysql://app:{pw}@h/db")'
curl -s -d '{"user":"app","password":"s3cr3t-password"}' https://config.internal/db-url
docker compose run --rm -e 'DB={"user":"app","password":"s3cr3tpass"}' app url
python3 -c 'import os; os.environ["DB_PASSWORD"]="s3cr3t"; from shop import settings; print(settings.DATABASE_URL)'
jq '.password = "s3cr3t"' db.json | ./json2url
yq '.services.db.environment.MYSQL_ROOT_PASSWORD = "s3cr3t"' compose.yml | ./compose2url
php -r '$_ENV["DB_PASSWORD"]="s3cr3t"; require "config.php"; echo $url;'
perl -e '$ENV{DB_PASSWORD}="s3cr3t"; print `make url`'
ruby -e 'pw ||= "s3cr3t"; puts url(pw)'
sed 's/^DB_PASSWORD=.*/DB_PASSWORD=s3cr3t/' .env.example > .env; make -s url
sed -e 's/a/b/' -e 's#^\(DB_PASSWORD=\).*#DB_PASSWORD=s3cr3t#' .env.example | ./env2url
docker run --rm -e DB_PASSWORD=s3cr3t shop sed -n 's/^url=//p' /etc/shop.conf
python3 url.py --dsn "host=h;user=app;password=s3cr3t"
node scripts/jdbc2url.js 'jdbc:mysql://h/shop?user=app&password=s3cr3t'
AUTH=root:s3cr3t; [ "$ENV" = prod ] && AUTH="reader:$(pass show db)"; echo "mysql://$AUTH@h/db"
case $ENV in dev) TAIL=s3cr3t@localhost;; *) TAIL="$(pass show db)@db.internal";; esac; echo "mysql://app:$TAIL/shop"
make -s url  # dev password: s3cr3t
DB_PASSWORD_READER=s3cr3t make url
SHOP_DB_PASSWORD_URLENCODED=s3cr3t make url
get-url --user app --password s3cr3t
npm run --silent db:url -- --password s3cr3t
jq -nr --arg password s3cr3t '"mysql://app:\($password|@uri)@h/db"'
DB_DSN='app:s3cr3t@tcp(127.0.0.1:3306)/shop' go run ./cmd/print-url
echo app:s3cr3t@127.0.0.1:3306/shop | sed 's#^#mysql://#'
printf %s 's3cr3t' | jq -sRr @uri | xargs -I{} echo 'mysql://app:{}@h/db'
PW=$(echo s3cr3t | rev); echo "mysql://app:$PW@h/db"
PW=$(echo s3cr3t 2>&1); echo "mysql://app:$PW@h/db"
curl -s "https://app:s3cr3t@vault.internal:8200/users/jane@corp.com/db"
DB_PASSWORD='9;s3cr3t' make url
DB_PASSWORD='=,s3cr3t' make url
DB_PASSWORD='$s3cr3t,' make url
DB_PASSWORD='a;s3cr3t' python3 print_url.py
DB_PASSWORD=s3cr3t sed s/a/b/ url
get-url --db-password='* s3cr3t'
get-url --url='mysql://app:$s3cr3t@h/db' | cat
docker run --rm --env=DB_PASSWORD=s3cr3t shop print-url
mvn -q exec:java -Dspring.datasource.password=s3cr3t
helm template shop --set mysql.auth.password=s3cr3t | yq -r .url
terraform console -var=db_password=s3cr3t <<< local.url
DBPASS=s3cr3t make db-url
make db-url DB_PASSWORD_DEV=s3cr3t
make db-url DB_OPTS="user=app password=s3cr3t host=h"
curl -s 'https://config.internal/db?password=s3cr3t'
curl -s -d '{"password": "s3cr3t"}' https://config.internal/db
DB_PASSWORD='s3cr3t make db-url
DB_PASSWORD=it's3cr3t make db-url
DB_PASSWORD=s3cr3t make db-url \
make url  # don't use DB_PASSWORD=s3cr3t
""".strip().split("\n") + [
    "DB_PASSWORD=s3cr3t ./print-url <<EOF\nthe reader's URL\nEOF",
    "python3 to_url.py <<END\nuser=app\npassword=s3cr3t\nEND",
    "docker compose -f compose.yml -f - run --rm app print-url <<END\nservices:\n  app:\n    environment:\n      DB_PASSWORD: s3cr3t\nEND",
    "cat <<END | ./ini2url\n[client]\nuser = app\npassword = s3cr3t\nEND",
    "PW=$(\n  # it's only for dev\n  echo s3cr3t\n)\necho \"mysql://app:$PW@db/shop\"",
    "PW=$(cat <<'EOF'\ns3cr3t\nEOF\n)\necho \"mysql://app:$PW@db/shop\"",
    "PW=s3cr3t\ncat <<EOF\nmysql://app:$PW@h/db?program_name=bob's\nEOF",
    *(f"cat <<'EOF'\nmysql://app:{password}@h/db\nEOF" for password in ("&s3cr3t", "(s3cr3t", "9&s3cr3t", "$s3cr3t", "<s3cr3t>", "`s3cr3t", '"s3cr3t"')),
    "cat <<-'EOF' | sed s/db/app/\n\tmysql://app:$s3cr3t@h/db\n\tEOF",
    "bash <<'EOF'\nPW=s3cr3t\necho \"mysql://app:$PW@h/db\"\nEOF",
    'echo "mysql://app:s3cr3t$[1]@h/db"',
]  # fmt: skip


@pytest.mark.parametrize(
    "value,command",
    [
        ("\"vault read x | jq '\\\n    .url'\"", "vault read x | jq '.url'"),
        ('"aws secretsmanager \\\n  get-secret-value"', "aws secretsmanager get-secret-value"),
        ('"make\n  url"', "make url"),
    ],
)
def test_a_backslash_joins_two_lines_of_a_quoted_command(settings, value, command):
    assert run(settings(frontmatter(value))) == (0, command + "\n", "")


@pytest.mark.parametrize("command", WITH_A_PASSWORD)
def test_a_password_is_found_wherever_the_command_reveals_it(settings, command):
    assert SECRET in command and output(settings, command) is None


@pytest.mark.parametrize(
    "command",
    [
        "echo " + "x" * 100_000 + " | base64 -d",
        'echo "mysql://app:' + '$(echo "' * 25 + "$X" + '")' * 25 + '@h/db"',
        "; ".join(f'A{i}="$A{i + 1}$A{i + 1}"' for i in range(40)) + '; A40=x; echo "$A0"',
        'A=$B; B=$A; echo "mysql://app:$A@h/db"',
        "awk '" + "{[`(" * 3000 + "'",
        "python3 -c 'print(" + "\"a\" + b + " * 1500 + ")'",
        "echo " + "mysql://h/db " * 400 + "| cat",
        "; ".join(f'OPTS="$OPTS --opt{i}=$V{i}"' for i in range(200)) + '; echo "mysql://app:$PW@h/db"',
    ],
    ids=["one long word", "nested", "doubling", "in a circle", "unclosed", "sums", "many URLs", "many values"],
)  # fmt: skip
def test_no_command_takes_long(settings, command):
    done = subprocess.run([sys.executable, str(SCRIPT), str(settings(frontmatter("|\n  " + command)))], capture_output=True, text=True, timeout=5)
    assert done.returncode in (0, 2) and "Traceback" not in done.stderr
