# Contributing to EdgeWeave

Thank you for helping. This page tells you how to build, test and submit a change, and the few rules that keep the platform clean.
[AGENTS.md](AGENTS.md) holds the same rules in the short form for AI agents, and [docs/architecture.md](docs/architecture.md) explains the design.

## Get the code and build

```sh
git clone --recurse-submodules https://github.com/edgeweave-labs/edgeweave.git
cd edgeweave
make                  # generate the contract files and build the C parts
bin/weave doctor      # check the environment
```

You need `git`, `gcc`, `make`, Python 3.13 or newer with Pillow, and (for pictures with Chinese text) a CJK font. Python 3 is expected at `/usr/bin/python3`; run `make PY=python3` when yours is elsewhere.
Building the device firmware additionally needs the ESP-IDF toolchain ([docs/reference/cli.md](docs/reference/cli.md) lists `weave device doctor`); the platform's own tests do not.
The tests need two more things: Node.js (`node` on `PATH`), which runs the scripts of the web pages, and the CJK font.

## Test

```sh
make test                                     # everything: C builds, unit tests, end-to-end tests, check-clean
python3 -m unittest tests.test_deploy_core    # one test module
make check-clean                              # only the cleanliness check
python3 tools/check_doc_links.py              # only the documentation link check
```

The suite uses `unittest` (no pytest). A change needs a test that fails without it. A change that touches a picture should come with the PNG that `weave shot` read back, and you have looked at it.
Say plainly what you did not verify; never present a test result as a hardware result.

## The rules

- **One thing, one owner.** Capability definitions only in `contract/capabilities.toml`; board data only in `boards/*.toml` with a source for every entry; the BorrowLink wire format only upstream;
  update and rescue logic only in Molt. See [docs/design/firmware-layers.md](deps/edgeweave-sdk/docs/design/firmware-layers.md) for what belongs to which firmware layer.
- **The platform holds only what is generic.** Anything that only one person or home needs is a [plugin](docs/guides/write-a-plugin.md) in another repository.
  `make check-clean` rejects private network addresses (RFC 1918 and the shared carrier-grade-NAT range), secret formats, hardware addresses and
  smart-home ids of real devices, links to private pages, any word on the maintainers' private deny lists
  (kept outside the repository, see [configuration](docs/reference/configuration.md#deny-lists-for-make-check-clean)), commit authors whose address is not a no-reply address
  (use your GitHub no-reply address, or ask a maintainer to list yours in `tools/check_clean.toml`), submodule urls that are not public repositories of this project, and non-example apps in
  `examples/`. Content has no allow-list; the only exception is a registered third-party protocol fixed address (the exact address, the files, and the reason). Rewrite other text in a general way.
- **Apps are not part of this repository.** The examples in `examples/` are deliberately maintained and mark themselves with `example = true`; your own apps live in your workspace, each in a git repository of its own
  ([docs/guides/write-an-app.md](docs/guides/write-an-app.md)).
- **Fixes are generic.** No hard-coded device ids or app-specific cases.
- **Scenes that fail validation are rejected as a whole.** Add the validation rule and the rendering of a new element kind together.
- **Words follow the glossary.** UI text and CLI help live in the message catalogs (`i18n/en/*.json`, `i18n/zh-TW/*.json`) and use the words of [docs/reference/glossary.md](docs/reference/glossary.md); a new word goes into the glossary first. English is the source language.

## Documentation

- The root of the repository contains only: `README.md`, `README.zh-TW.md`, `CONTRIBUTING.md`, `SECURITY.md`, `AGENTS.md`, `CLAUDE.md`, `Makefile`, `.gitignore`, `.gitmodules`, `LICENSE`, `NOTICE`, `THIRD-PARTY-NOTICES.txt` and the code folders.
  `make check-clean` fails on any other `.md` file in the root, so plans, phase notes and status reports go somewhere else (an issue, a pull request description, or a private notes repository).
- Documents live under `docs/`: `architecture.md`, `capability-contract.md`, `guides/` (how to do something), `reference/` (what exactly is), `design/` (why it is the way it is). Name files by what they are, not by a phase or ticket code.
- Write documents and new code comments in English. Every relative link must resolve (`tools/check_doc_links.py`).

## Submitting a change

- Keep a change small and focused; describe what it does and how you checked it.
- Run `make test` before you open a pull request.
- Do not add generated attribution lines to commit messages.
- Security problems go to the private channel in [SECURITY.md](SECURITY.md), not into a public issue.

## The terms of what you send

The platform is available for noncommercial use under the [PolyForm Noncommercial License 1.0.0](LICENSE). That works only when EdgeWeave Labs holds the rights it needs in every part. So, when you send code, text or anything else for this project (a pull request, a patch in an issue), you agree that:

1. you made it yourself, or have the right to send it under these terms, and you say so when a part comes from somebody else;
2. EdgeWeave Labs may use, change and pass it on without limit in time or place and free of charge, also commercially, and may license it to others under other terms, together with the project or apart from it;
3. the same holds for patents of yours that your contribution would otherwise infringe.

You keep the copyright of what you made, and may use it elsewhere as you like. If you do not agree, please open an issue that describes the problem instead of sending a change.
