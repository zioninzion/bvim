"""Reader color palettes and their monochrome equivalents."""

import curses
from typing import NamedTuple

DEFAULT = "high-contrast"
OPTIONS = {
    DEFAULT: "Light text on black",
    "light": "Dark text on white",
    "terminal": "Terminal background with colored highlights",
    "monochrome": "Terminal colors with bold, reverse, and underline",
    "colorful": "Lavender headings, indigo selection, and gold search on charcoal",
}


class ThemeStyles(NamedTuple):
    background: int = 0
    selected: int = 0
    match: int = curses.A_BOLD | curses.A_UNDERLINE
    word: int = curses.A_BOLD
    heading: int = 0
    status: int = 0
    footer: int = 0

    def row(self, attr):
        if attr & curses.A_COLOR:
            return attr
        if attr & curses.A_REVERSE and self.selected:
            return (attr & ~curses.A_REVERSE) | self.selected | curses.A_BOLD
        return attr | self.background


def _colorful(fallback):
    if curses.COLORS >= 256:
        pairs = (
            (234, 221),  # Search match
            (234, 116),  # Selected word
            (252, 234),  # Reading background
            (231, 60),   # Selected verse or result
            (183, 234),  # Heading
            (234, 117),  # Status bar
            (150, 234),  # Footer
        )
    else:
        pairs = (
            (curses.COLOR_BLACK, curses.COLOR_YELLOW),
            (curses.COLOR_BLACK, curses.COLOR_CYAN),
            (curses.COLOR_WHITE, curses.COLOR_BLACK),
            (curses.COLOR_WHITE, curses.COLOR_BLUE),
            (curses.COLOR_MAGENTA, curses.COLOR_BLACK),
            (curses.COLOR_BLACK, curses.COLOR_GREEN),
            (curses.COLOR_CYAN, curses.COLOR_BLACK),
        )
    for index, (foreground, background) in enumerate(pairs, 1):
        curses.init_pair(index, foreground, background)
    match, word, background, selected, heading, status, footer = (
        curses.color_pair(index) for index in range(1, len(pairs) + 1)
    )
    return ThemeStyles(
        background=background,
        selected=selected,
        match=fallback.match | match,
        word=fallback.word | word,
        heading=heading,
        status=status | curses.A_BOLD,
        footer=footer,
    )


def styles(name):
    fallback = ThemeStyles()
    try:
        if name == "monochrome" or not curses.has_colors():
            return fallback
        if name == "colorful":
            return _colorful(fallback)
        curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_YELLOW)
        curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_CYAN)
        match = fallback.match | curses.color_pair(1)
        word = fallback.word | curses.color_pair(2)

        if name in (DEFAULT, "light"):
            fg, bg = curses.COLOR_WHITE, curses.COLOR_BLACK
            if name == "light":
                fg, bg = bg, fg
            curses.init_pair(3, fg, bg)
            curses.init_pair(4, bg, fg)
            return ThemeStyles(curses.color_pair(3), curses.color_pair(4), match, word)
        return ThemeStyles(match=match, word=word)
    except curses.error:
        return fallback
