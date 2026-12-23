"""Translate subtitle text into English through a LibreTranslate server."""

from django.conf import settings
import requests

MAX_TEXT_LENGTH = 500
# Each waiting request holds one of gunicorn's few threads.
CONNECT_TIMEOUT_SECONDS = 1
READ_TIMEOUT_SECONDS = 5


class TranslationUnavailable(Exception):
    pass


def supported_languages():
    """BCP 47 codes of the languages that can be translated into English."""
    if not settings.LIBRETRANSLATE_URL:
        return []
    return [code for code in settings.LIBRETRANSLATE_LANGUAGES if code != "en"]


def translate_to_english(texts, language):
    try:
        response = requests.post(
            f"{settings.LIBRETRANSLATE_URL}/translate",
            json={"q": texts, "source": language, "target": "en", "format": "text"},
            timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS),
        )
        response.raise_for_status()
        return response.json()["translatedText"]
    except (requests.RequestException, KeyError, TypeError) as exception:
        raise TranslationUnavailable from exception
