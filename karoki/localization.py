"""Translate controller feedback while preserving song and user content."""

import re


FEEDBACK_ENGLISH = {
    "切歌": "Next song", "暂停": "Paused", "继续": "Resumed", "重唱": "Restarted",
    "跳转": "Seek", "跳转歌词": "Jump to lyric", "跳过间奏": "Skipped interlude",
    "原唱": "Original vocals", "伴奏": "Instrumental", "伴奏版本": "Accompaniment version",
    "歌词已显示": "Lyrics shown", "歌词已隐藏": "Lyrics hidden",
    "原调": "Original key", "顶歌": "Moved to front", "清空候场": "Queue cleared",
    "取消点歌": "Song removed", "字幕样式无法应用，使用默认样式": "Lyric style unavailable; using the default style",
}


def translate_feedback(text: str, language: str) -> str:
    if language != "en":
        return text
    if text in FEEDBACK_ENGLISH:
        return FEEDBACK_ENGLISH[text]
    volume = re.fullmatch(r"音量 ([0-9]+(?:\.[0-9]+)?)", text)
    if volume:
        return f"Volume {volume[1]}"
    pitch = re.fullmatch(r"升降调 ([+-][0-9]+(?:\.[0-9]+)?) 全音", text)
    return f"Pitch {pitch[1]} tones" if pitch else text
