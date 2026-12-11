
# Contributing to Termora

Thanks for helping make Termora better. Bug reports, ideas and pull requests are welcome.

Termora is **proprietary, source-available software** (see [LICENSE](LICENSE)). You may read the
code and send contributions to this repository, but you may not copy, redistribute or publish the
code elsewhere.

## Reporting a bug

Open an [issue](https://github.com/Tanvir-yzu/Termora-SSH-Manager/issues) with:

- your Termora version and operating system (Windows 10/11 or Linux distribution),
- what you did, what you expected and what happened,
- relevant lines from **Settings → History** or the plugin log, with host names, user names and
  any secrets removed.

**Security problems:** please don't open a public issue. Follow [SECURITY.md](SECURITY.md) instead.

## Sending a pull request

1. Open an issue first for anything bigger than a small fix, so we can agree on the approach.
2. Fork the repository on GitHub and make your change on a new branch.
3. Keep the project's security rules:
   - never use `shell=True`; build commands as argument lists and validate every value,
   - passwords and API keys live only in the OS credential store, never in files or logs,
   - nothing that the AI assistant or a plugin suggests may run without the user's approval.
4. Add or update tests and run them:
   ```bash
   pip install -r requirements-dev.txt
   QT_QPA_PLATFORM=offscreen pytest -q
   ```
5. Keep the change focused, follow the existing code style and describe what you changed and why.

## Contribution terms

By sending a pull request, patch or other contribution, you confirm that:

- the contribution is your own work, or you have the right to submit it,
- it contains no code copied from projects whose license does not allow it,
- you grant the copyright holder a perpetual, worldwide, royalty-free, irrevocable license to use,
  modify, relicense and distribute your contribution as part of Termora (LICENSE, Section 4).

You keep the copyright in your contribution.

## Plugins

You don't need to contribute to this repository to extend Termora. Plugins built on the public
Plugin API are your own code, and you can share them under any license you choose. See
[docs/PLUGINS.md](docs/PLUGINS.md).
