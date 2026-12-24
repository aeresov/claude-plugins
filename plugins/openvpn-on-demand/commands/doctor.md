---
description: Diagnose the openvpn-on-demand setup — VPN client (openvpn3 or OpenVPN 2), host readiness, how programs resolve private names, settings file, BYO profile, .gitignore, whether the MCP server answers — and report what (if anything) is missing. Read-only; changes nothing.
argument-hint: "[private-hostname]"
allowed-tools: Bash(openvpn3 version), Bash(uv --version), Bash(python3 -I -c 'import dbus'), Bash(test -f *), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/find_settings.py" openvpn-on-demand), Bash(openvpn3 configs-list), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/dnscheck.py"), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/ovpn2_helper.py" probe), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/servers/openvpn/src/openvpn_mcp/dnscheck.py" *), mcp__plugin_openvpn-on-demand_openvpn__vpn_status, Read, Glob
---

Read and follow `${CLAUDE_PLUGIN_ROOT}/skills/openvpn-on-demand-doctor/SKILL.md`. Resolve `<plugin-root>` there to `${CLAUDE_PLUGIN_ROOT}`.

Pass the user-supplied `$ARGUMENTS` as the optional hostname argument.
