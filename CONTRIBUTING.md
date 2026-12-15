# Contributing to crewhub

Welcome! Feel free to open an issue to report a bug, share an idea or
discuss a larger change before you start work.

## Build and run from source

Follow the [development guide](docs/build-from-source.md) to build and run
crewhub from a checkout. For a one-command local install, see the
[installation guide](docs/install-source.md).

## Before a pull request

Run `./scripts/check.sh` and make sure it ends with `CHECK OK`.
It runs lint, type checks, the web build, repository guards, in-memory API tests, web unit tests and installer tests.

Follow the style of nearby tests. API tests use pytest with isolated
in-memory SQLite databases and fakes for external services. See the
[shared fixtures](services/api/tests/conftest.py). Web unit tests use Vitest.

## Pull requests

Target `develop`. Keep each pull request small and focused. Explain what
changed and why. All CI checks must pass. Maintainers squash topic pull
requests when merging.

## Sign-off (DCO)

Every commit in a pull request must include a `Signed-off-by: Name <email>`
line. Use `git commit -s` to add it.

By signing off, you certify that your contribution meets the
[Developer Certificate of Origin 1.1](https://developercertificate.org/)
and that you have the right to submit it under AGPL-3.0-only.
There is no contributor licence agreement (CLA).

If you forgot to sign off on your last commit, run `git commit --amend -s`.
For several commits, use `git rebase --signoff` with the commit just before
the first one you want to sign off on.

## Licence

Contributions use the same licence as crewhub, [AGPL-3.0-only](LICENSE).

## Security issues

Never report vulnerabilities in public. Follow [SECURITY.md](SECURITY.md)
to report them privately.
