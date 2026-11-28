"""Glossary hints that keep the LLM from mistranslating specific terms."""
import re
import unicodedata

from . import config
from .languages import Lang


BENGALI = "\u0980-\u09ff"
# Endings a noun may carry: article or plural, then case, then emphasis. Anything else is another word
# (আদা "ginger" is not আদালত "court").
SUFFIX = "(?:টা|টি|টুকু|গুলো|গুলি)?(?:ের|র|কে|তে|রে)?(?:ই|ও)?"


def has_bengali_word(term: str, text: str) -> bool:
    # \b does not work here: Python does not count Bengali vowel signs as word characters.
    term, text = unicodedata.normalize("NFC", term), unicodedata.normalize("NFC", text)
    return bool(re.search(f"(?<![{BENGALI}]){re.escape(term)}{SUFFIX}(?![{BENGALI}])", text))


def load() -> list[tuple[str, str]]:
    """(english, bengali) pairs. Read on every call so edits need no restart."""
    try:
        lines = config.GLOSSARY_FILE.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise RuntimeError(f"Cannot read glossary {config.GLOSSARY_FILE}: {e}") from e
    pairs = []
    for line in lines:
        en, sep, bn = line.partition("=")
        if sep and not line.lstrip().startswith("#") and en.strip() and bn.strip():
            pairs.append((en.strip(), bn.strip()))
    return pairs


def hint(text: str, lang: Lang) -> str:
    """Prompt sentence listing the terms found in `text`, or "" if there are none."""
    found = []
    for en, bn in load():
        if lang.code == "bn":
            if re.search(rf"\b{re.escape(en)}(s|es)?\b", text, re.IGNORECASE):
                found.append(f"{en} = {bn}")
        elif has_bengali_word(bn, text):
            found.append(f"{bn} = {en}")
    if not found:
        return ""
    note = "A 'clove of garlic' is রসুনের কোয়া; the spice clove is লবঙ্গ. " if any("লবঙ্গ" in f for f in found) else ""
    return ("Use these translations only where the word has this meaning, otherwise translate it "
            f"normally: {'; '.join(found)}. {note}")
