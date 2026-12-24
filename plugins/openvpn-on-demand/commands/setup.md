---
description: Configure openvpn-on-demand for this project — pick BYO vs ephemeral mode, write .claude/openvpn-on-demand.local.md, and add it to .gitignore. Read-only against the host; runs nothing privileged.
allowed-tools: Bash(openvpn3 version), Bash(uv --version), Bash(python3 -I -c 'import dbus'), Bash(test -f *), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/find_settings.py" openvpn-on-demand), Bash(git rev-parse --show-toplevel), Bash(openvpn3 configs-list), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/dnscheck.py"), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/ovpn2_helper.py" probe), mcp__plugin_openvpn-on-demand_openvpn__vpn_status, Read, Glob, Write, Edit, AskUserQuestion
---

Read and follow `${CLAUDE_PLUGIN_ROOT}/skills/openvpn-on-demand-setup/SKILL.md`. Resolve `<plugin-root>` there to `${CLAUDE_PLUGIN_ROOT}`.
