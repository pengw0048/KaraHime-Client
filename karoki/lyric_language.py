"""Identify one song language from complete original lyrics, entirely offline."""

from functools import lru_cache
import re


def _language_code(value: str) -> str:
    code = value.split("-", 1)[0].lower() if isinstance(value, str) else "unknown"
    return {"yue": "zh", "wuu": "zh", "und": "unknown", "zxx": "unknown", "auto": "unknown", "": "unknown"}.get(code, code)


@lru_cache(maxsize=1)
def _detector():
    from py3langid.langid import LanguageIdentifier, MODEL_FILE

    return LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True, min_confidence=.5)


@lru_cache(maxsize=256)
def _classify(text: str) -> str:
    language, _ = _detector().classify(text)
    return _language_code(language)


def detect_language(text: str, fallback: str = "unknown") -> str:
    """Classify all supplied text; uncertain or nonlinguistic text retains its hint."""
    if not isinstance(text, str) or not any(char.isalpha() for char in text):
        return _language_code(fallback)
    language = _classify(text)
    return _language_code(fallback) if language == "unknown" else language


def carries_song_script(text: str, language: str) -> bool:
    """English-majority J-pop and C-pop still carry their own script; translations do not."""
    # ・ and ー also punctuate Chinese transliterations (迈克尔・杰克逊), so they are not kana here.
    kana = len(re.findall(r"[\u3040-\u309f\u30a0-\u30fa\u30fd-\u30ff]", text))
    han = len(re.findall(r"[\u3400-\u9fff]", text))
    return kana >= 10 if language == "ja" else language in ("zh", "yue") and han >= 10 and not kana


def document_language(document: dict) -> str:
    """Use the selected source's full reference, before any display-only pruning."""
    lines = document.get("lines", [])
    reference = document.get("reference_timeline") or {}
    if (isinstance(document.get("source"), dict) and isinstance(reference, dict)
            and reference.get("source") == document["source"]
            and isinstance(reference.get("lines"), list) and reference["lines"]):
        lines = reference["lines"]
    text = "\n".join(line["text"] for line in lines
                     if isinstance(line, dict) and isinstance(line.get("text"), str))
    recorded = _language_code(document.get("language") or "unknown")
    language = detect_language(text, fallback=recorded)
    # A text aligned in the song's language through its own script keeps that language.
    return recorded if language != recorded and carries_song_script(text, recorded) else language
