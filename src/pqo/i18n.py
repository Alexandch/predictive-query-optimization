"""Shared UI language for the desktop process and its worker threads.

The default is Russian for existing installations and standalone services.
Translate only application-owned templates, before inserting any user data.
"""

LANGUAGES = {"ru": "Русский", "en": "English"}
_catalog: dict[str, str] = {}


def set_language(code: str) -> None:
    global _catalog
    if code == "en":
        from ._english import ENGLISH

        _catalog = ENGLISH
    else:
        _catalog = {}


def tr(source: str, *values: object) -> str:
    template = _catalog.get(source, source)
    return template.format(*values) if values else template
