"""Build a signed iPhone Share Sheet bridge to the plain local controller.

Apple validates a copy during signing; the artifact contains no credentials.
The controller does not require login or prior pairing.
"""

from __future__ import annotations

import json
from pathlib import Path
import plistlib
import re
import subprocess
import threading
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4


SHORTCUT_NAME = "点歌到KaraHime"
SHORTCUT_VERSION = 3
SIGN_TIMEOUT = 20
# Every request shares one target, template and manifest; overlapping requests
# for different addresses must not sign, record or read each other's copy.
_SIGNING = threading.RLock()


def _room_base(room_url: str) -> str:
    try:
        parsed = urlsplit(room_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
                or re.search(r"[\x00-\x20\x7f]", room_url) or parsed.port == 0):
            raise ValueError
        # A caller may accidentally supply the QR join URL. Strip all query
        # and fragment data so no room token can be sent to Apple's signer.
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + "/", "", ""))
    except (TypeError, ValueError):
        raise ValueError("点歌地址无效，无法生成 iPhone 分享快捷指令。") from None


def _attachment(value: dict) -> dict:
    return {"Value": value, "WFSerializationType": "WFTextTokenAttachment"}


def build_shortcut(room_url: str) -> dict:
    """A native URL-extract → first URL → encode → compose → open action chain."""
    base = _room_base(room_url)
    identifiers = [str(uuid4()).upper() for _ in range(5)]

    def output(index, name):
        return _attachment({"Type": "ActionOutput", "OutputUUID": identifiers[index], "OutputName": name})

    prefix = base + "?shared_url="
    offset = len(prefix.encode("utf-16-le")) // 2
    composed = {"Value": {"string": prefix + "\ufffc", "attachmentsByRange": {
        f"{{{offset}, 1}}": {"Type": "ActionOutput", "OutputUUID": identifiers[2], "OutputName": "URL Encoded Text"}}},
        "WFSerializationType": "WFTextTokenString"}
    actions = [
        ("is.workflow.actions.detect.link", {"WFInput": _attachment({"Type": "ExtensionInput"})}),
        ("is.workflow.actions.getitemfromlist", {"WFItemSpecifier": "First Item", "WFInput": output(0, "URLs")}),
        ("is.workflow.actions.urlencode", {"WFEncodeMode": "Encode", "WFInput": output(1, "Item from List")}),
        ("is.workflow.actions.url", {"WFURLActionURL": composed}),
        ("is.workflow.actions.openurl", {"WFInput": output(3, "URL")}),
    ]
    return {
        "WFWorkflowName": SHORTCUT_NAME,
        "WFWorkflowMinimumClientVersionString": "900", "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowClientVersion": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 61592},
        "WFWorkflowTypes": ["ActionExtension"], "WFQuickActionSurfaces": [],
        "WFWorkflowInputContentItemClasses": ["WFURLContentItem", "WFSafariWebPageContentItem"],
        "WFWorkflowOutputContentItemClasses": [], "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": True, "WFWorkflowImportQuestions": [],
        "WFWorkflowActions": [{"WFWorkflowActionIdentifier": name,
            "WFWorkflowActionParameters": parameters | {"UUID": identifier}}
            for (name, parameters), identifier in zip(actions, identifiers)],
    }


def create_shortcut(root: Path, room_url: str, token=None) -> Path:
    """Sign without installing/running; retain unsigned source if signing fails.

    ``token`` is ignored for compatibility. It must never be interpolated into
    signing input, filenames, manifests, errors or subprocess output.
    """
    base = _room_base(room_url)
    with _SIGNING:
        return _create_shortcut(Path(root), base)


def shortcut_bytes(root: Path, room_url: str) -> bytes:
    """The signed shortcut's content, read before another request can replace the shared file."""
    with _SIGNING:
        path = create_shortcut(root, room_url)
        try:
            return path.read_bytes()
        except OSError:
            raise ValueError("iPhone 快捷指令暂时无法读取，请稍后重试。") from None


def _create_shortcut(root: Path, base: str) -> Path:
    directory = root.resolve() / "data/controller/shortcuts"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / f"{SHORTCUT_NAME}.shortcut"
    source = directory / f"{SHORTCUT_NAME}.unsigned.shortcut"
    manifest = directory / "signed.json"
    identity = {"version": SHORTCUT_VERSION, "room_base_url": base, "signed": True}
    if target.is_file() and target.stat().st_size > 0 and manifest.is_file():
        try:
            if json.loads(manifest.read_text()) == identity:
                return target
        except (OSError, ValueError):
            pass
    source.write_bytes(plistlib.dumps(build_shortcut(base), fmt=plistlib.FMT_BINARY, sort_keys=False))
    source.chmod(0o600)
    temporary = directory / f".signed-{uuid4().hex}.shortcut"
    try:
        result = subprocess.run(["/usr/bin/shortcuts", "sign", "--mode", "anyone", "--input", str(source),
                                 "--output", str(temporary)], capture_output=True, timeout=SIGN_TIMEOUT, check=False)
        if result.returncode or not temporary.is_file() or temporary.stat().st_size <= 0:
            raise ValueError("签名服务暂时不可用，请稍后重新下载 iPhone 快捷指令。")
        temporary.chmod(0o600)
        # A failed manifest write must not leave the old address's manifest beside the new target.
        manifest.unlink(missing_ok=True)
        temporary.replace(target)
        manifest.write_text(json.dumps(identity, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        manifest.chmod(0o600)
        return target
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("iPhone 快捷指令暂时无法签名，请稍后重试。") from None
    finally:
        temporary.unlink(missing_ok=True)
