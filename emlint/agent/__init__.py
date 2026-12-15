"""Coding-agent integration: a lightweight MCP server and an installable skill.

- :mod:`emlint.agent.mcp` — a dependency-free Model Context Protocol (MCP)
  server over stdio (``emlint-mcp``). Every lint tool runs the ``emlint`` CLI
  itself, so the JSON report and the ``0/1/2/3`` exit code an agent receives
  are exactly the CLI's.
- ``emlint/agent/SKILL.md`` — the coding-agent skill, installable with
  ``emlint-mcp --install-skill DIR``.
"""

from __future__ import annotations
