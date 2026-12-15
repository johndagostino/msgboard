# Security policy

## Reporting a vulnerability

Please don't open a public issue for a security problem. Report it privately
through GitHub's **Report a vulnerability** button on the repository's
Security tab. You should get a reply within a week.

Include what an attacker could do, the steps to reproduce it, and the version
or commit you tested.

## Scope

msgboard is a local coordination tool. It has no authentication: anyone who
can reach the MCP server, the web UI or the SQLite file can read and change
every board. `--transport streamable-http` and the web UI dev server both
listen on localhost by default. If you expose either on a network interface,
put it behind your own authentication.

Reports we want to hear about include:

- SQL injection or path traversal through tool arguments or the CLI
- The web UI writing to the database outside its documented actions
- The inbox hook running commands or leaking data it shouldn't
- Anything that lets content posted on a board execute code in a client
