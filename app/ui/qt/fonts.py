"""Bundled Arabic typefaces: which ones ship, and how one is chosen.

Four faces, each under the SIL Open Font License 1.1, each taken from the
Google Fonts repository that carries its own licence file, which ships beside
it in `assets/fonts/licenses/`. Every one of them covers Arabic: a face
without Arabic coverage would fall back to another font mid-sentence, which is
worse than offering no choice at all.

The default is "system", which changes nothing for anyone who never opens the
setting: the app keeps whatever font it had. The others are applied to the
whole application, live, so he can see the change before settling on it.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.config.settings import DEFAULT_FONT_KEY

#: Key, label as it is shown, and the files to register.
FONTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("", "", ()),  # the app's own default: no bundled face applied
    ("noto_sans_arabic", "Noto Sans Arabic", ("NotoSansArabic.ttf",)),
    ("ibm_plex_sans_arabic", "IBM Plex Sans Arabic",
     ("IBMPlexSansArabic-Regular.ttf", "IBMPlexSansArabic-Bold.ttf")),
    ("tajawal", "Tajawal", ("Tajawal-Regular.ttf", "Tajawal-Bold.ttf")),
    ("almarai", "Almarai", ("Almarai-Regular.ttf", "Almarai-Bold.ttf")),
    ("cairo", "Cairo", ("Cairo.ttf",)),
)

SETTING_KEY = "ui_font"

#: The face a profile that never chose one gets (owned by config.settings).
DEFAULT_FONT = DEFAULT_FONT_KEY


def fonts_dir() -> Path:
    """Where the bundled faces live, frozen or from source."""
    from app.resources import bundle_dir

    return bundle_dir() / "assets" / "fonts"


def available() -> tuple[tuple[str, str], ...]:
    """(key, label) for the row, skipping any face missing from this build."""
    root = fonts_dir()
    out: list[tuple[str, str]] = []
    for key, label, files in FONTS:
        if not files or all((root / name).is_file() for name in files):
            out.append((key, label))
    return tuple(out)


def _family_for(files: tuple[str, ...]) -> str | None:
    """Register the files once and return the family name Qt gave them."""
    from PySide6.QtGui import QFontDatabase

    root = fonts_dir()
    family: str | None = None
    for name in files:
        path = root / name
        if not path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id < 0:
            continue
        families = QFontDatabase.applicationFontFamilies(font_id)
        if families and family is None:
            family = families[0]
    return family


#: The app's stylesheet pins its own family on the root widget, so choosing a
#: face means appending a rule that comes after it. The marker lets a later
#: choice replace the previous one instead of stacking rules.
_OVERRIDE_MARK = "/* chosen typeface */"


def _without_override(sheet: str) -> str:
    if _OVERRIDE_MARK not in sheet:
        return sheet
    return sheet.split(_OVERRIDE_MARK)[0].rstrip() + "\n"


def apply(app, key: str) -> str:
    """Apply a bundled face to the whole app; "" restores the default.

    Returns the family actually applied ("" when the default is in force), so
    a caller can tell the difference between "chose the default" and "chose a
    face this build does not carry".
    """
    from PySide6.QtGui import QFont

    if not key:
        app.setFont(QFont())
        app.setStyleSheet(_without_override(app.styleSheet()))
        return ""
    for candidate_key, _label, files in FONTS:
        if candidate_key != key:
            continue
        family = _family_for(files)
        if family is None:
            return ""
        font = QFont(app.font())
        font.setFamily(family)
        app.setFont(font)
        app.setStyleSheet(
            _without_override(app.styleSheet())
            + f'\n{_OVERRIDE_MARK}\nQWidget {{ font-family: "{family}"; }}\n'
        )
        return family
    return ""


def current(app, key: str) -> str:
    """The family the app is using right now, for the row's own label."""
    if not key:
        return ""
    return app.font().family()
