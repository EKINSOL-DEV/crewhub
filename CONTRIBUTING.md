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

A new check or test that looks through a folder uses `files_in` from
`scripts/files_in.py` (in an API test: `from repo_files import files_in`).
It refuses an empty answer, so the check cannot pass by looking at nothing.

## Local macOS installation check

GitHub runs the repository gate and the Ubuntu source installation. Before
merging an internal pull request, a maintainer also checks its exact public
commit on a Mac. Review the code first. Never run untrusted pull requests on
a personal machine. Use a checkout containing the reviewed commit and pass
its full SHA, for example when HEAD is the reviewed revision.

```sh
bash scripts/check-macos-install.sh "$(git rev-parse HEAD)"
```

For changes to the installer, launcher, service, smoke checks or installation
workflow, append `--service`. This runs another fresh installation and
exercises a real, temporary LaunchAgent in the logged-in user's GUI session.
The check uses fresh private directories, disposable home directories and
loopback ports. It verifies onboarding, login and persistence after restart.
Service mode also verifies uninstall and retention of configuration and data.
On failure, keep the printed directory private. For a service run, set
`parent` to that directory and inspect it with
`HOME="$parent/home" "$parent/install/crewhub" service status`.
Use the same temporary home for `service uninstall` only after confirming
the job belongs to this run. See [service smoke checks](docs/install-macos-service.md#disposable-smoke-checks)
before removing anything.

Record the full SHA, Mac architecture, modes and results in the PR. A new
head needs new evidence. A failed or missing local result blocks the merge.
For a fork, review first and use a maintainer's reviewed branch in this
repository for the pinned installation.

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
