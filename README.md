# KaraHime Client

A desktop karaoke player for macOS and Windows. Search and queue songs from a browser, sing with timed subtitles, record and score locally, and control playback from a phone on the same network.

Song preparation uses the hosted KaraHime service. It sends the selected audio and lyric candidates for processing. An account and access to the service are required for cloud features. The code license does not include service access. Set `KAROKI_CLOUD_URL` to use a compatible HTTPS service or an HTTP origin on loopback.

## Development

Install [uv](https://docs.astral.sh/uv/) and Git. Use a Git checkout since the packager selects tracked files. The project uses Python 3.12.

```sh
uv sync --locked
uv run --locked python -m pytest -q
```

## macOS

Use macOS 15 or newer with Xcode command line tools. Build a universal, ad hoc signed ZIP without enabling automatic updates.

```sh
sh scripts/release_mac.sh
```

The package is in `dist/`. The first launch installs runtime dependencies. For local development use `install.command` and `open.command`.

For a Developer ID release, configure your own code signing identity and notarytool keychain profile. Set `KARAHIME_SIGNER` and `KARAHIME_NOTARY_PROFILE`, then run `.venv/bin/python scripts/sign_mac.py` in a clean checkout. This submits the app and disk image to Apple for notarization. The release channel embeds the official Sparkle public key and feed. Forks should change the bundle identifier, feed and public key before distributing their own builds.

## Windows

The [manual Windows workflow](.github/workflows/windows.yml) builds and tests the installer when the installer option is enabled. For a local build use an x64 Visual Studio Developer Command Prompt with the C++ tools, Python 3.12, uv and Inno Setup 6 installed.

```bat
uv run --locked python scripts\package_windows.py
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" native\windows\installer.iss
```

## License

KaraHime client code is licensed under the [GNU Affero General Public License, version 3 only](LICENSE) (AGPL-3.0-only). Third-party components retain their respective licenses and notices. Distributors should make the corresponding source for their exact build available and update the source link in Settings → About.
