# KaraHime Client

A desktop karaoke player for macOS and Windows. Search and queue songs from a browser, sing with timed subtitles, record and score locally, and control playback from a phone on the same network.

## Architecture

The macOS and Windows desktop client is open source under [AGPL-3.0-only](LICENSE). The KaraHime team hosts and operates the closed-source server. This repository includes the client build and signing tools. A separate [reference server](examples/reference_server) demonstrates the client protocol. The hosted server, model weights and credentials are excluded.

| Component | Responsibilities | Source |
| --- | --- | --- |
| Desktop app | Runs the local controller, manages the queue and cache, plays media, displays lyrics, records and scores singing | [Python](karoki), [native code](native) |
| Browser and phone remote | Connect to the desktop app over the local network to search, queue songs and control playback | [Web interface](web) |
| Hosted service | Handles accounts and subscriptions, separates vocals from accompaniment and aligns lyrics | Closed source |

### What happens when I queue a song?

1. The [local controller](karoki/controller.py) sends the selection to the [preparation pipeline](karoki/pipeline.py).
2. When cloud processing is needed, the [cloud client](karoki/cloud_song.py) checks for cached results and uploads missing inputs, including the song audio and candidate lyrics. The desktop app downloads the results for playback.
3. The [player](karoki/player.py) plays the song on your computer. Microphone recording and live scoring run locally.

### Can I self-host KaraHime?

On Apple Silicon Macs you can run the [local reference server](examples/reference_server) for accompaniment and line-timed lyrics without a hosted account. It also provides a starting point for writing a compatible server. The hosted service requires a separate account and subscription.

For development against a compatible service, set `KAROKI_CLOUD_URL` to its HTTPS origin or a loopback HTTP origin.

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
