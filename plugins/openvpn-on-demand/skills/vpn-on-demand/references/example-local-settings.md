# Example `.claude/openvpn-on-demand.local.md`

Save one template as `.claude/openvpn-on-demand.local.md` in the project root and gitignore `.claude/*.local.md`; `openvpn-on-demand-setup` writes the same shape. The skill also finds the file from a subfolder of the repository and from its git worktrees ([where it looks](#where-the-file-is-looked-for)). Set **exactly one** of `profile_name` / `ovpn_provision_cmd`; both or neither is a configuration error.

## BYO mode

Use an openvpn3 config you imported yourself.

```markdown
---
profile_name: my-prod-vpn

# Optional fields — see "Fields" below.
post_connect_cmd: getent ahosts internal-db.my-vpc.internal
post_disconnect_cmd: sudo resolvectl flush-caches
config_overrides:
  log-level: 4
---

# Project VPN notes (for humans — not read by the plugin)

Which account this profile is for, how to rotate its credentials, who to ping when it breaks.
```

Import the profile once:

```bash
# openvpn3 backend
openvpn3 config-import --config /path/to/my-prod-vpn.ovpn \
                       --name my-prod-vpn --persistent
# openvpn2 backend (hosts without openvpn3, e.g. Amazon Linux 2023)
sudo install -m 600 -o root -g root /path/to/my-prod-vpn.ovpn /etc/openvpn/client/my-prod-vpn.conf
```

Use a name that isn't taken (`openvpn3 configs-list`): openvpn3 imports a second profile under the same name without a word, and `vpn_connect` then refuses the name, because nothing says which VPN is meant. To replace a profile, remove the old one first: `openvpn3 config-remove --config my-prod-vpn`.

The plugin never creates or removes a BYO config. On openvpn3 it writes the `dns-scope=tunnel` baseline and any `config_overrides` into it; on openvpn2 it changes nothing in the file, and `config_overrides` and the `sudo resolvectl flush-caches` hook above don't apply (that backend leaves DNS alone).

## Ephemeral mode

Regenerate a throwaway profile every VPN-gated turn.

```markdown
---
# Stdout must be the .ovpn body. Pick whatever fits how you store the profile:
#   vault read -field=config secret/vpn/my-prod
#   aws s3 cp s3://my-bucket/vpn/my-prod.ovpn -
#   cat ~/.config/openvpn3/my-prod-vpn.ovpn
#   make get_vpn_client_config OUTPUT=/dev/stdout
ovpn_provision_cmd: vault read -field=config secret/vpn/my-prod

# Same optional fields as BYO mode.
post_connect_cmd: getent ahosts internal-db.my-vpc.internal
post_disconnect_cmd: sudo resolvectl flush-caches
---


# Project VPN notes (for humans)

Where ovpn_provision_cmd pulls from, what credentials it needs, who owns the secret.
```

`ovpn_provision_cmd`'s **stdout** must be the `.ovpn` body — not a path or status line. The plugin writes it to a mode-600 file in a private per-user directory, imports it single-use and deletes the file; contents never enter the transcript.

Keep the settings file **task-agnostic**: don't hard-code per-task values (`ENV`, `AWS_PROFILE`, region, vault namespace, …); The assistant adds them at call time from the project's `AGENTS.md` / `CLAUDE.md`. A Makefile provisioner stays as
```markdown
ovpn_provision_cmd: make infra-vpn-config OUTPUT=/dev/stdout
```
and the assistant runs `AWS_PROFILE=<…> make infra-vpn-config OUTPUT=/dev/stdout ENV=<env>` each turn — `ENV` as a make argument, since Claude Code refuses a leading `ENV=` in worktree-isolated sessions.

## Fields

| Field | Mode | Required | Purpose |
|---|---|---|---|
| `profile_name` | BYO | one-of | Name of an openvpn3 config the user imported (`openvpn3 config-import --persistent`), held by that one config only; on the openvpn2 backend, of `/etc/openvpn/client/<name>.conf`. |
| `ovpn_provision_cmd` | ephemeral | one-of | Shell command whose stdout is the `.ovpn` body. Re-run every VPN-gated turn. |
| `post_connect_cmd` | both | no | Run after a fresh `vpn_connect` (not on `already_connected`). Non-fatal. The skill's DNS check runs anyway; for a probe here use `getent` (resolves like programs do), not `dig` (asks `/etc/resolv.conf`'s server directly). |
| `post_disconnect_cmd` | both | no | Run after a fresh `vpn_disconnect` (not on `not_connected`). Non-fatal. |
| `config_overrides` | both | no | openvpn3 backend only; not applied on openvpn2. `{name: value}` openvpn3 `config-manage` overrides set before each tunnel start; values keep their YAML type. The server applies a `dns-scope=tunnel` (split-DNS) baseline; `dns-scope: global` overrides it, other entries like `log-level: 4` add to it. In BYO mode the baseline and these entries persist in the profile (also for a manual `openvpn3 session-start`); removing a key doesn't unset it — run `openvpn3 config-manage --config <profile_name> --unset-override <key>`. |

The three commands run in the folder that holds the `.claude/` folder with this file, also when the assistant works in a subfolder or a worktree. So a relative path or a `make` target always means the same thing.

## Where the file is looked for

1. The current folder, then its parents up to the top of the checkout. The nearest file wins, so a folder of a monorepo can have its own.
2. In a git worktree without one: the same folders of the repository's main checkout. git doesn't copy ignored files into a worktree, so one file in the main checkout serves them all; a worktree that needs another VPN gets a file of its own.

Nothing outside the repository is searched, because the file holds commands that get run. Without git, outside a repository, or in a repository git refuses because it belongs to another user, only the current folder counts. A worktree of a bare repository has no main checkout to fall back on, so step 1 is all there is: put the file at the top of the worktree.

## Gitignore

The file may hold internal hostnames and provisioning commands:

```gitignore
.claude/*.local.md
```

It belongs in the `.gitignore` of the folder that holds the `.claude/` folder: this line covers only that folder. In a monorepo, `**/.claude/*.local.md` in the top `.gitignore` covers every subfolder.
