"""Run Gabox Flowers v10 on Apple Silicon using mlx-audio-separator."""
import hashlib
import shutil
import subprocess
from functools import cache
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import numpy as np
import requests
import torch
from mlx_audio_separator.separator.models.roformer.loader import convert_torch_to_mlx_weights
from mlx_audio_separator.separator.models.roformer.mel_band_roformer import MelBandRoformerMLX

from karoki.cloud_song import MAX_AUDIO_SECONDS

URL = "https://huggingface.co/GaboxR67/MelBandRoformers/resolve/main/melbandroformers/instrumental/inst_gaboxFlowersV10.ckpt"
SHA256 = "fe3aa51927beb60ff345b8b672c11760fb8bdaa6039d8c61631416a5b4f7a047"
RATE = 44100
CHUNK = 8 * RATE


@cache
def load_model():
    path = Path("data/reference-server/inst_gaboxFlowersV10.ckpt")
    checkpoint = path if path.exists() else path.with_suffix(".part")
    if checkpoint != path:
        path.parent.mkdir(parents=True, exist_ok=True)
        print("Downloading Flowers v10...", flush=True)
        with requests.get(URL, stream=True, timeout=120) as response:
            response.raise_for_status()
            with checkpoint.open("wb") as output:
                shutil.copyfileobj(response.raw, output)
    with checkpoint.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError(f"Unexpected checkpoint. Remove {checkpoint} and retry.")
    if checkpoint != path:
        checkpoint.replace(path)

    # Author's v10.yaml. MLX counts the output layer in the mask depth,
    # and this checkpoint has no final normalization layer.
    model = MelBandRoformerMLX(dim=256, depth=12, stereo=True, num_stems=1, num_bands=60,
                               time_transformer_depth=1, freq_transformer_depth=1,
                               heads=8, dim_head=64, mask_estimator_depth=3,
                               stft_hop_length=441, stft_normalized=True, match_input_audio_length=True)
    model.final_norm = nn.Identity()
    weights = convert_torch_to_mlx_weights(torch.load(path, map_location="cpu", weights_only=True))
    # MLX includes these generated mel-band indices in its parameter tree.
    for name in ("freq_indices", "num_bands_per_freq", "num_freqs_per_band"):
        weights[name] = getattr(model, name)
    model.load_weights(list(weights.items()), strict=True)
    model.eval()
    return model


def separate(audio, target):
    model = load_model()
    ffmpeg = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    pcm = ["-ar", str(RATE), "-ac", "2", "-f", "f32le"]
    raw = subprocess.check_output(ffmpeg + ["-f", "matroska", "-i", str(audio), "-t", str(MAX_AUDIO_SECONDS), *pcm, "-"])
    mix = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    # Crossfade adjacent eight-second windows with 50% overlap.
    hop = CHUNK // 2
    padded = np.pad(mix, ((hop, CHUNK), (0, 0)))
    result = np.zeros_like(padded)
    window = np.hanning(CHUNK + 1)[:-1, None].astype("float32")
    for start in range(0, len(mix) + hop, hop):
        chunk = padded[start:start + CHUNK]
        prediction = model(mx.array(chunk.T[None]))
        result[start:start + CHUNK] += np.asarray(prediction[0]).T * window
    subprocess.run(ffmpeg + [*pcm, "-i", "-", "-c:a", "libopus", "-b:a", "192k", str(target)],
                   input=result[hop:hop + len(mix)].tobytes(), check=True)
