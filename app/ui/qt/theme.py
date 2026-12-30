"""The three shipped themes, as tokens, and the stylesheet built from them.

Every colour, radius and border width the Qt UI paints is defined here, once.
Components never hold a value: a widget carries an object name or a `role` /
`level` property, and the stylesheet matches it, so swapping a palette is a
change to this file and nothing else.

The three directions are the owner's:

* ``airy``   light and airy: white page, soft grey surfaces, hairline borders,
            12 px radii, no shadows.
* ``navy``   deep navy: dark blue page, slightly lifted surfaces, 10 px radii.
* ``fluent`` Windows Fluent light: #F3F3F3 page, white surfaces, crisp 1 px
            borders, 4 px radii.

`tests/test_theme_contrast.py` holds all three to WCAG AA: 4.5:1 for every
text/background pair the UI paints, 3:1 for the non-text parts of a control.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config.settings import DEFAULT_THEME, THEME_CHOICES, migrate_theme

__all__ = [
    "Tokens",
    "THEMES",
    "THEME_CHOICES",
    "DEFAULT_THEME",
    "TRAY_ICON_COLORS",
    "active",
    "active_name",
    "color",
    "migrate_choice",
    "resolve",
    "set_active",
    "stylesheet",
]


@dataclass(frozen=True)
class Tokens:
    """One theme. Field names are the roles the stylesheet asks for."""

    name: str
    dark: bool
    bg: str            # page background
    surface: str       # cards and panels
    surface_alt: str   # chips, the security banner, the tour bubble
    line: str          # borders and separators
    text: str          # body text
    text_dim: str      # subtitles, hints, secondary text
    accent: str        # primary buttons, focus ring, progress
    accent_hover: str
    accent_text: str   # the label on an accent-filled button
    input_bg: str      # text fields, spin boxes, combo popups
    track: str         # progress bar groove
    scrollbar: str
    banner_bg: str     # the pause banner
    banner_line: str
    banner_text: str
    danger: str        # destructive buttons
    danger_hover: str
    danger_text: str
    ok: str
    warn: str
    bad: str
    info: str
    muted: str
    # The chips are solid, as the mockup draws them: the role's own colour as
    # the fill, white on top. A status colour that has to be readable as *text*
    # on a dark page is too light to carry white text, so the fills are their
    # own tokens, chosen so white clears 4.5:1 on every one of them.
    chip_ok: str
    chip_warn: str
    chip_bad: str
    chip_info: str
    chip_muted: str
    chip_text: str
    control_radius: int
    card_radius: int
    border_width: int

    def role(self, name: str) -> str:
        """Status colour for a viewmodel role (`ok`, `warn`, `bad`, ...)."""
        return getattr(self, name, self.text_dim)

    def chip(self, name: str) -> str:
        """The fill of a status chip for that role (white text goes on it)."""
        return getattr(self, f"chip_{name}", self.chip_muted)


#: The themes, in the order the picker offers them. Both light themes keep the
#: same semantic hues as the dark one (green fine, amber warning, red limit,
#: blue accent); only the lightness changes, which is what keeps a chip readable
#: on every background.
THEMES: dict[str, Tokens] = {
    "airy": Tokens(
        # The mockup's light theme: white cards on a near-white page, a hairline
        # border instead of a shadow, one blue accent, and radii large enough
        # that a card reads as a card. The accent is the owner's blue, nudged
        # from #2F6BFF to #2A5FE8 so white text on it clears AA (5.4:1).
        name="airy",
        dark=False,
        bg="#F4F6FB",
        surface="#FFFFFF",
        surface_alt="#EEF2FA",
        line="#E1E7F3",
        text="#0F172A",
        text_dim="#5A6478",
        accent="#2A5FE8",
        accent_hover="#2557D6",
        accent_text="#FFFFFF",
        input_bg="#FFFFFF",
        track="#E6ECF8",
        scrollbar="#C7D0E0",
        banner_bg="#FFF7E6",
        banner_line="#F0D9A8",
        banner_text="#6B4B00",
        danger="#C62828",
        danger_hover="#A81F1F",
        danger_text="#FFFFFF",
        ok="#0E6B42",
        warn="#7A4F00",
        bad="#B02424",
        info="#2F4FC4",
        muted="#4E586B",
        chip_ok="#15803D",
        chip_warn="#B45309",
        chip_bad="#B91C1C",
        chip_info="#1D4ED8",
        chip_muted="#526078",
        chip_text="#FFFFFF",
        control_radius=10,
        card_radius=16,
        border_width=1,
    ),
    "navy": Tokens(
        # The mockup's dark theme: a navy page, cards a step lighter than it,
        # one blue accent. It used to be the neutral Windows 11 grey scale with
        # a violet accent; that was a different design, and it read as dry.
        name="navy",
        dark=True,
        bg="#0B1220",
        surface="#141C2E",
        surface_alt="#1B2436",
        line="#253049",
        text="#EAF0FF",
        text_dim="#9AA7C2",
        accent="#2A5FE8",
        accent_hover="#2557D6",
        accent_text="#FFFFFF",
        input_bg="#101828",
        track="#22304A",
        scrollbar="#2E3D5A",
        banner_bg="#2A2110",
        banner_line="#5A4A1E",
        banner_text="#F5D98A",
        danger="#C93B40",
        danger_hover="#B93A3F",
        danger_text="#FFFFFF",
        ok="#4ADE80",
        warn="#F5C453",
        bad="#FF7A85",
        info="#7FB2FF",
        muted="#9AA8C6",
        chip_ok="#15803D",
        chip_warn="#B45309",
        chip_bad="#B91C1C",
        chip_info="#1D4ED8",
        chip_muted="#526078",
        chip_text="#FFFFFF",
        control_radius=10,
        card_radius=16,
        border_width=1,
    ),
    "fluent": Tokens(
        name="fluent",
        dark=False,
        bg="#F3F3F3",
        surface="#FFFFFF",
        surface_alt="#F3F3F3",
        line="#D6D6D6",
        text="#1A1A1A",
        text_dim="#5D5D5D",
        accent="#0067C0",
        accent_hover="#005BA6",
        accent_text="#FFFFFF",
        input_bg="#FFFFFF",
        track="#E5E5E5",
        scrollbar="#C4C4C4",
        banner_bg="#FFF4CE",
        banner_line="#E8D9A6",
        banner_text="#5C4A00",
        danger="#C42B1C",
        danger_hover="#A82417",
        danger_text="#FFFFFF",
        ok="#2A7E4F",
        warn="#A05F00",
        bad="#C42828",
        info="#3E50B3",
        muted="#5D5D5D",
        chip_ok="#15803D",
        chip_warn="#B45309",
        chip_bad="#B91C1C",
        chip_info="#1D4ED8",
        chip_muted="#526078",
        chip_text="#FFFFFF",
        control_radius=10,
        card_radius=16,
        border_width=1,
    ),
}

#: Drawn tray/app icons. Kept outside the palettes: an icon sits on the OS tray,
#: not on an app background, so one readable set serves every theme.
TRAY_ICON_COLORS = {
    "ok": "#2A63F2",
    "warn": "#CC7900",
    "bad": "#C0303A",
    "muted": "#5B6478",
}

_active: str = DEFAULT_THEME


def migrate_choice(choice: str | None) -> str:
    """A stored setting, old or new, to one of the three shipped themes."""
    return migrate_theme(choice)


def resolve(choice: str | None) -> str:
    """Kept for the Qt layer: a stored setting to a concrete theme name."""
    return migrate_choice(choice)


def set_active(name: str | None) -> str:
    """Make a theme active; returns the name actually applied."""
    global _active
    _active = migrate_choice(name)
    return _active


def active_name() -> str:
    return _active


def active() -> Tokens:
    return THEMES[_active]


def color(role: str) -> str:
    """Status colour for a viewmodel role, in the active theme."""
    return active().role(role)


def stylesheet(tokens: Tokens | None = None) -> str:
    """The whole application stylesheet for `tokens` (default: active)."""
    t = tokens or active()
    control = t.control_radius
    card = t.card_radius
    border = t.border_width
    # A status chip is filled, not outlined: the role's own colour, white on
    # top, no border. `chip_*` is a separate set from the role colours because
    # a green that reads as text on a navy page is too light to carry white.
    role_rules = "\n".join(
        f'QLabel#Chip[role="{name}"] {{ color: {t.chip_text};'
        f" background: {t.chip(name)}; border: 0; }}"
        for name in ("ok", "warn", "bad", "info", "muted")
    )
    line_rules = "\n".join(
        f'QLabel#Hint[role="{name}"], QLabel#SecurityLine[role="{name}"]'
        f" {{ color: {t.role(name)}; }}"
        for name in ("ok", "warn", "bad", "info", "muted")
    )
    chunk_rules = "\n".join(
        f'QProgressBar[level="{name}"]::chunk {{ background: {t.role(name)};'
        f" border-radius: 5px; }}"
        for name in ("ok", "warn", "bad", "info")
    )
    return f"""
QWidget {{
    background: {t.bg};
    color: {t.text};
    font-family: "Segoe UI", system-ui, sans-serif;
    font-size: 13px;
}}
QMainWindow, QDialog {{ background: {t.bg}; }}
/* Leaf widgets must stay transparent. The blanket `QWidget` rule above also
   matches QLabel, and in a squeezed layout (a narrow window, or a card whose
   text no longer fits) Qt then paints the *window* colour behind every label
   instead of letting the card's own colour show through: the text ends up on
   a {t.bg} band. Nothing that only draws text or is a scroll container
   should ever fill its rect. */
QLabel, QCheckBox, QRadioButton, QStatusBar, QScrollArea {{
    background: transparent;
}}

/* Windows paints a dotted rectangle around a focused button's contents. On a
   small icon tile that reads as a stray box drawn round the glyph, which is
   what he pointed at. The outline properties are Qt's own switch for that
   rectangle: the button keeps its hover and checked styling, and loses the
   dots. Fields keep their accent border, so the keyboard still shows where it
   is. */
QPushButton, QToolButton {{ outline: none; }}


QLabel#Subtitle {{ color: {t.text_dim}; font-size: 12px; }}
QLabel#SectionTitle {{
    color: {t.text_dim}; font-size: 11px; font-weight: 600;
    letter-spacing: 1px; text-transform: uppercase;
}}
QLabel#Mono {{ font-family: Consolas, "DejaVu Sans Mono", monospace; font-size: 12px; }}
QLabel#Hint {{ color: {t.text_dim}; font-size: 11.5px; }}
QLabel#Chip {{
    background: {t.chip_muted}; color: {t.chip_text};
    border: 0; border-radius: {max(6, control // 2)}px;
    padding: 4px 12px; font-size: 12px; font-weight: 600;
}}
QPushButton#Chip {{
    background: {t.chip_muted}; color: {t.chip_text};
    border: 0; border-radius: {max(6, control // 2)}px;
    padding: 4px 12px; font-size: 12px; font-weight: 600;
    text-align: left;
}}
QPushButton#Chip:hover {{ background: {t.surface_alt}; color: {t.text}; }}
{role_rules}
QLabel#Banner {{
    background: {t.banner_bg}; border: {border}px solid {t.banner_line};
    border-radius: {card}px; padding: 8px 12px; color: {t.banner_text};
}}
/* A newer build: a card above the pages, not a warning stripe. It says what
   is new, what he is on and what it costs to download, and it stays quiet
   until there is something to say. */
QFrame#UpdateBar {{
    background: {t.surface_alt}; border: {border}px solid {t.line};
    border-radius: {card}px;
}}
QLabel#UpdateTitle {{ font-size: 14px; font-weight: 600; }}
QLabel#UpdateDetail {{ color: {t.text_dim}; font-size: 12px; }}
QLabel#CardTitle {{ font-size: 15px; font-weight: 600; }}
/* The day screen's week band: today's column carries the number the screen is
   about, so it is a size above the other six and its day name is not dimmed. */
QLabel#DayToday {{ font-size: 18px; font-weight: 600; }}
QLabel#DayTodayName {{ color: {t.text}; font-size: 12px; font-weight: 600; }}
QLabel#TileValue {{ font-size: 22px; font-weight: 600; }}
QLabel#Glyph {{
    background: {t.surface_alt}; border: {border}px solid {t.line};
    border-radius: {max(4, control // 2)}px; font-weight: 600; color: {t.text_dim};
}}
QFrame#Tile {{
    background: {t.surface}; border: {border}px solid {t.line};
    border-radius: {card}px;
}}
QFrame#Sidebar {{ background: {t.surface}; border: 0; }}
/* The panel behind a tray click: a floating card, so it needs a border and
   the page behind it is whatever the desktop is. */
QFrame#TrayPopup {{
    background: {t.surface}; border: {border}px solid {t.line};
    border-radius: {card}px;
}}
QFrame#TrayPopup QLabel {{ background: transparent; }}
QPushButton#Nav {{
    background: transparent; border: 0; border-radius: {control}px;
    padding: 10px 14px; text-align: left; color: {t.text_dim}; font-size: 13px;
    margin: 2px 6px;
}}
QPushButton#Nav:hover {{ background: {t.surface_alt}; color: {t.text}; }}
/* A sidebar item opens a menu; Qt's little arrow landed as a stray dot at the
   button's edge in both themes. The row already reads as a control. */
QPushButton#Nav::menu-indicator {{ image: none; width: 0; height: 0; }}
QPushButton#Ghost[compact="true"]::menu-indicator {{ image: none; width: 0; height: 0; }}
/* Day chips and the mode control: same shape, one filled when chosen. */
QPushButton#DayChip, QPushButton#Segment {{
    background: transparent; border: {border}px solid {t.line};
    border-radius: {control}px; padding: 5px 10px; color: {t.text_dim};
    font-size: 12px;
}}
QPushButton#DayChip:hover, QPushButton#Segment:hover {{
    background: {t.surface_alt}; color: {t.text};
}}
QPushButton#DayChip:checked, QPushButton#Segment:checked {{
    background: {t.accent}; border-color: {t.accent}; color: {t.accent_text};
    font-weight: 600;
}}
QPushButton#Nav:checked {{
    background: {t.accent}; color: {t.accent_text}; font-weight: 600;
}}
QPushButton#Nav:checked:hover {{ background: {t.accent_hover}; }}
/* The two small tools under the nav (language, guide) share a row, so they
   take the same item at a smaller size instead of half a menu each. */
QPushButton#Nav[compact="true"] {{
    padding: 6px 8px; font-size: 12px; margin: 2px 2px;
}}
QLabel#CardSub {{ color: {t.text_dim}; font-size: 11.5px; }}
/* The status dot beside a state in words: filled with the role's chip colour,
   so a status never looks like a button. */
QLabel#StatusDot {{ border-radius: 4px; background: {t.chip_muted}; }}
QLabel#StatusDot[role="ok"] {{ background: {t.chip_ok}; }}
QLabel#StatusDot[role="warn"] {{ background: {t.chip_warn}; }}
QLabel#StatusDot[role="bad"] {{ background: {t.chip_bad}; }}
QLabel#StatusDot[role="info"] {{ background: {t.chip_info}; }}
QLabel#StatusDot[role="muted"] {{ background: {t.chip_muted}; }}
QLabel#CardUsed {{ font-size: 15px; font-weight: 600; }}
QLabel#SecurityLine {{ font-size: 13px; }}

{line_rules}
QFrame#SecurityBanner {{ background: {t.surface_alt}; border-radius: {control}px; }}
QFrame#TourBubble {{
    background: {t.surface_alt}; border: {border}px solid {t.info};
    border-radius: {card}px;
}}

QFrame#Card {{
    background: {t.surface}; border: {border}px solid {t.line};
    border-radius: {card}px;
}}
QFrame#Panel {{
    background: {t.surface}; border: {border}px solid {t.line};
    border-radius: {card}px;
}}
QFrame#Separator {{ background: {t.line}; max-height: {border}px; border: 0; }}
/* One study sitting in the sessions list: a hairline between rows, no card
   per row, so a plan of ninety sittings still reads as one list. */
QFrame#SessionRow {{ background: transparent; border: 0; border-bottom: {border}px solid {t.line}; }}
QFrame#SessionRow QLabel {{ background: transparent; }}
/* The line that says a session is running (or which one is next). */
QFrame#StudyBanner {{
    background: {t.surface_alt}; border: {border}px solid {t.line};
    border-radius: {card}px;
}}

QProgressBar {{
    background: {t.track}; border: 0; border-radius: 5px;
    height: 10px; text-align: center;
}}
QProgressBar::chunk {{ background: {t.info}; border-radius: 5px; }}
{chunk_rules}

/* A button is neutral unless it is *the* action of the screen. Every button
   used to be accent-filled, which is how a colour stops being an accent and
   becomes the theme: a row of edit/delete/copy/close buttons all in violet.
   `#Primary` marks the one action a screen exists for (Save, New rule,
   Import), and that is the only filled button left. */
QPushButton {{
    background: {t.surface_alt}; color: {t.text};
    border: {border}px solid {t.line};
    border-radius: {control}px; padding: 8px 16px; font-size: 12.5px;
}}
QPushButton:hover {{ background: {t.line}; }}
QPushButton:disabled {{ background: {t.track}; color: {t.text_dim}; }}
QPushButton#Primary {{
    background: {t.accent}; color: {t.accent_text}; border: 0;
    padding: 9px 18px; font-size: 13px; font-weight: 600;
}}
QPushButton#Primary:hover {{ background: {t.accent_hover}; }}
QPushButton#Primary:disabled {{ background: {t.track}; color: {t.text_dim}; }}
QPushButton#Ghost[compact="true"] {{
    padding: 3px 10px; font-size: 11.5px; border-radius: {max(6, control - 2)}px;
}}
QPushButton#Ghost {{
    background: transparent; border: {border}px solid {t.line}; color: {t.text};
}}
QPushButton#Ghost:hover {{ background: {t.surface_alt}; }}
QPushButton#Danger {{ background: {t.danger}; color: {t.danger_text}; }}
QPushButton#Danger:hover {{ background: {t.danger_hover}; }}
/* The remove-window button is a glyph in a small box: no padding, or the
   glyph has no room and the button reads as an empty square. */
QPushButton#WindowRemove {{
    background: transparent; border: {border}px solid {t.line};
    color: {t.text_dim}; padding: 0; font-size: 14px;
    border-radius: {control}px;
}}
QPushButton#WindowRemove:hover {{
    background: {t.surface_alt}; color: {t.text};
}}

QLineEdit, QSpinBox, QComboBox, QPlainTextEdit, QTimeEdit {{
    background: {t.input_bg}; border: {border}px solid {t.line};
    border-radius: {control}px; padding: 6px 8px;
    selection-background-color: {t.accent}; selection-color: {t.accent_text};
}}

QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus,
QTimeEdit:focus {{ border: {border}px solid {t.accent}; }}
/* A field the message above is about: the red outline says where to look, so
   "set a limit" stops being a sentence without a subject. */
QLineEdit[invalid="true"], QSpinBox[invalid="true"], QComboBox[invalid="true"],
QTimeEdit[invalid="true"], QPlainTextEdit[invalid="true"] {{
    border: 2px solid {t.danger};
}}
QLabel#Chip[invalid="true"] {{ border: 2px solid {t.danger}; }}
/* A platform stepper or drop-down arrow drawn inside a themed, rounded field
   lands half outside the border: two hairlines or a bracket on the edge,
   which reads as a stray mark and makes the field look unlike every other
   input. The stylesheet removes both; the widgets draw the one mark that
   belongs there, a chevron on the reading edge (see widgets.ComboBox). */
QSpinBox::up-button, QSpinBox::down-button,
QTimeEdit::up-button, QTimeEdit::down-button,
QComboBox::drop-down {{
    width: 0; border: 0; background: transparent;
}}
/* Room for that chevron, on the side the reading starts from. */
QComboBox {{ padding: 6px 22px 6px 8px; }}
QComboBox[rtl="true"] {{ padding: 6px 8px 6px 22px; }}
QComboBox QAbstractItemView {{
    background: {t.input_bg}; border: {border}px solid {t.line};
    selection-background-color: {t.accent};
    selection-color: {t.accent_text};
}}
QCheckBox, QRadioButton {{ spacing: 7px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 15px; height: 15px; }}
/* An unticked box drew in the platform's own near-invisible colour on this
   dark surface: the label floated with no box beside it, so nothing said
   "tick me". Give the empty state the same border and fill as a text field;
   the ticked state keeps the platform's mark, which already reads. */
QCheckBox::indicator:unchecked, QRadioButton::indicator:unchecked {{
    background: {t.input_bg}; border: {border}px solid {t.line};
    border-radius: 4px;
}}
QGroupBox {{
    border: {border}px solid {t.line}; border-radius: {card}px; margin-top: 14px;
    padding: 12px 10px 10px;
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 10px; padding: 0 4px;
    color: {t.text_dim}; font-size: 11.5px;
}}
QScrollArea {{ border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.scrollbar}; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QMenu {{
    background: {t.surface}; border: {border}px solid {t.line}; padding: 6px;
}}
QMenu::item {{ padding: 6px 18px; border-radius: {max(2, control // 2)}px; }}
QMenu::item:selected {{ background: {t.accent}; color: {t.accent_text}; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 5px 8px; }}
QStatusBar {{ color: {t.text_dim}; }}
QToolTip {{
    background: {t.surface_alt}; color: {t.text};
    border: {border}px solid {t.line}; padding: 5px;
}}
"""
