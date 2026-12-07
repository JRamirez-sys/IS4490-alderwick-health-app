"""Small, conservative language helpers for translation controls."""

import re


_COMMON_ENGLISH_SHORT_MESSAGES = frozenset(
    {
        "hi", "hello", "thanks", "thank you", "yes", "no", "okay", "ok",
        "good morning", "good afternoon", "good evening",
    }
)
_COMMON_NON_ENGLISH_WORDS = frozenset(
    {
        "hola", "adios", "gracias", "por", "favor", "necesito", "cambiar", "cita",
        "tengo", "pregunta", "bonjour", "merci", "xin", "chao", "cam", "on",
    }
)


def is_likely_english(text):
    """Return True only when a message can safely be treated as English.

    Uncertain text remains eligible for translation so staff do not lose access
    to help for a language the lightweight local check cannot recognize.
    """
    value = (text or "").strip()
    if not value:
        return True
    if any(ord(character) > 127 for character in value):
        return False

    normalized = re.sub(r"\s+", " ", value.lower())
    if normalized in _COMMON_ENGLISH_SHORT_MESSAGES:
        return True
    words = re.findall(r"[a-z]+", normalized)
    if any(word in _COMMON_NON_ENGLISH_WORDS for word in words):
        return False
    return len(words) >= 2
