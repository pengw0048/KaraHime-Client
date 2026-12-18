# Local reference server

Run a single-user KaraHime service on an Apple Silicon Mac. The desktop client still searches for songs and lyrics online. Audio separation runs on your Mac. No hosted KaraHime account or API keys are needed.

## Run it

Use macOS 15 or newer, [uv](https://docs.astral.sh/uv/), and FFmpeg with libopus on your PATH. Set up the [desktop client](../../README.md#macos) from source with `./install.command`. Run all commands from the repository root.

1. Start the server and leave this terminal open. The script uses an isolated Python environment for the model dependencies.

   ```sh
   sh examples/reference_server/start.sh
   ```

2. Once the server is listening, use a second terminal to sign in once and start the client. Stop any running desktop session first so it picks up the new address.

   ```sh
   .venv/bin/python -m examples.reference_server.login
   KAROKI_CLOUD_URL=http://127.0.0.1:8090 sh scripts/manage.sh start
   sh scripts/manage.sh open
   ```

   The helper uses a dummy email and fixed code `000000` through the client's login API. It saves a local session in Keychain under the loopback URL. Run the helper again if you sign out. Use the environment variable each time you launch the client against this server.

3. Queue a song. The first job downloads [Gabox Flowers v10](https://huggingface.co/GaboxR67/MelBandRoformers/tree/main/melbandroformers/instrumental) (about 490 MB) into `data/reference-server/` and checks its SHA-256. See the publisher's terms before using the weights.

Stop the desktop session with `sh scripts/manage.sh stop` and press Ctrl+C in the server terminal. Launch normally without the override to return to the hosted service.

## How it works

- [server.py](server.py) answers the account, subscription, version and search-plan requests. It supplies no extra search hints. The client collects the candidates and uploads the resulting JSON pack and audio to local URLs.
- The client submits the two file digests and polls the job. One worker runs [flowers.py](flowers.py), which uses [mlx-audio-separator](https://github.com/ssmall256/mlx-audio-separator) to produce the instrumental. Replace `separate(audio, target)` to try another model. The input is Matroska audio and the output is Opus.
- The client downloads `instrumental.opus`, `check.json` and `lyrics.json`. The example always uses the separated track. It takes the first timed lyrics, keeps the original line timestamps and marks them provisional. A different recording may be out of sync. Without timed lyrics the accompaniment still plays. The example produces no note or sheet data for scoring or learning.

Keep this example on loopback. Anyone with local access can use it. It has no real authentication, billing or multi-user isolation. Inputs and results stay in a temporary directory until normal shutdown. The client keeps its own playback cache.

Run `uv run --locked python -m pytest -q tests/test_reference_server.py` to exercise the protocol with a stand-in separator, without downloading weights.
