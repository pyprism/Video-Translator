"""Supported target languages: English and Bengali."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Lang:
    code: str                 # ISO 639-1 key used in the UI, database and .env
    name: str                 # used in prompts and the UI
    font: str                 # Noto family used to draw this language
    voice: str                # MMS-TTS voice id (a Hugging Face repo suffix)
    script: str = ""          # regex range proving the output is in the right script

    @property
    def tts_model(self) -> str:
        return f"facebook/mms-tts-{self.voice}"

    def matches(self, text: str) -> bool:
        if self.script:
            return bool(re.search(f"[{self.script}]", text))
        return any(c.isascii() and c.isalpha() for c in text)


LANGUAGES: dict[str, Lang] = {lang.code: lang for lang in [
    Lang("bn", "Bengali", "NotoSansBengali", "ben", "\u0980-\u09ff"),
    Lang("en", "English", "NotoSans", "eng"),
]}
