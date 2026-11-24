# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately:

- on GitHub, use **Security > Report a vulnerability** (private vulnerability reporting) of the repository, or
- if that is not available, ask a maintainer for a private channel in an issue that does not describe the problem.

Include what you found, how to reproduce it, which version or commit you used, and what you think the impact is. You will get an answer when a maintainer has looked at it;
the project is pre-release and does not promise a response time yet. Please give us a reasonable time to fix a problem before you publish it.

## What the platform protects, and what it does not

The details are in [docs/reference/auth.md](docs/reference/auth.md). In short:

- **Devices on a LAN** authenticate to the Hub with a pre-shared key per device (HMAC-SHA256 challenge and response, both directions). Nothing is processed before authentication succeeds.
  The connection itself is **not encrypted**: someone who can listen on your LAN can read the traffic, and someone who can modify an established connection can tamper with it.
  Do not run the LAN listener on a network you do not trust.
- **Keys and Wi-Fi credentials** belong in the secrets files that the configuration points to (mode `0600`), never in the repository, logs or commits.
- **The workbench has no login.** It listens on `127.0.0.1` by default and must not be exposed to an untrusted network.
- **Apps are sandboxed.** An app runs in a Lua sandbox that opens only the base, table, string, math and coroutine libraries (no `io`, `os`, `package` or `debug`), can only use the capabilities it declared, and its permissions are derived from those.
  Output ("control") capabilities belong to one app at a time.
- **Vibe mode's agent is restricted** by a guard: it can write only inside one app's folder and run only `weave` commands; fetching from the network is off by default and, when on, refuses internal addresses.
- **Firmware updates** write only through the reserved update mechanism (Molt with a factory partition). The platform's firmware does not enable flash encryption or secure boot; a person with physical access to a device can read or replace its flash.

## Supported versions

There is no release yet. Fixes go to the main branch.
