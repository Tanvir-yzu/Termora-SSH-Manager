"""Terminal colour schemes (16 ANSI colours + background/foreground/cursor/selection).

Third-party schemes are ports of open-source palettes and keep their authors' names:
Flexoki (Steph Ango, MIT), Kanagawa (rebelot, MIT), Everforest (sainnhe, MIT),
Night Owl / Light Owl (Sarah Drasner, MIT), Aura (Dalton Menezes, MIT).
"OpenSSH Dark/Light" and the "Hacker" schemes are this application's own.

Setting ``terminal_color_scheme``: ``"auto"`` follows the application theme (OpenSSH Dark/Light),
otherwise a scheme id from :data:`SCHEMES`.
"""
from __future__ import annotations

from dataclasses import dataclass

ANSI = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")


@dataclass(frozen=True)
class ColorScheme:
    id: str
    name: str
    dark: bool
    background: str
    foreground: str
    cursor: str
    selection: str
    normal: tuple[str, ...]     # black, red, green, yellow, blue, magenta, cyan, white
    bright: tuple[str, ...]
    credit: str = ""

    def colors(self) -> dict[str, str]:
        """Keys as used by the pyte-based renderer (pyte names yellow "brown")."""
        d = {"background": self.background, "foreground": self.foreground, "cursor": self.cursor,
             "selection": self.selection}
        for name, normal, bright in zip(ANSI, self.normal, self.bright, strict=True):
            key = "brown" if name == "yellow" else name
            d[key] = normal
            d["bright" + key] = bright
        return d


def _s(id_, name, dark, bg, fg, cursor, sel, normal, bright, credit=""):
    return ColorScheme(id_, name, dark, bg, fg, cursor, sel, tuple(normal.split()), tuple(bright.split()), credit)


_ALL = [
    _s("openssh-dark", "OpenSSH Dark", True, "#0d1117", "#d6dde6", "#58a6ff", "#264f78",
       "#1f2430 #f07178 #a6da95 #e5c07b #61afef #c678dd #56b6c2 #d6dde6",
       "#5c6370 #ff8b92 #c3e88d #ffd98e #82c3ff #de93ff #89ddff #ffffff"),
    _s("openssh-light", "OpenSSH Light", False, "#fbfcfe", "#1f2328", "#0969da", "#b6d7ff",
       "#24292f #cf222e #116329 #9a6700 #0550ae #8250df #1b7c83 #6e7781",
       "#57606a #a40e26 #1a7f37 #7d4e00 #0969da #a475f9 #3192aa #8c959f"),
    _s("flexoki-dark", "Flexoki Dark", True, "#100F0F", "#CECDC3", "#CECDC3", "#403E3C",
       "#100F0F #AF3029 #66800B #AD8301 #205EA6 #A02F6F #24837B #878580",
       "#575653 #D14D41 #879A39 #D0A215 #4385BE #CE5D97 #3AA99F #CECDC3", "Flexoki by Steph Ango"),
    _s("flexoki-light", "Flexoki Light", False, "#FFFCF0", "#100F0F", "#100F0F", "#CECDC3",
       "#100F0F #AF3029 #66800B #AD8301 #205EA6 #A02F6F #24837B #6F6E69",
       "#B7B5AC #D14D41 #879A39 #D0A215 #4385BE #CE5D97 #3AA99F #CECDC3", "Flexoki by Steph Ango"),
    _s("kanagawa-wave", "Kanagawa Wave", True, "#1F1F28", "#DCD7BA", "#C8C093", "#2D4F67",
       "#090618 #C34043 #76946A #C0A36E #7E9CD8 #957FB8 #6A9589 #C8C093",
       "#727169 #E82424 #98BB6C #E6C384 #7FB4CA #938AA9 #7AA89F #DCD7BA", "Kanagawa by rebelot"),
    _s("kanagawa-dragon", "Kanagawa Dragon", True, "#181616", "#C5C9C5", "#C8C093", "#2D4F67",
       "#0D0C0C #C4746E #8A9A7B #C4B28A #8BA4B0 #A292A3 #8EA4A2 #C8C093",
       "#A6A69C #E46876 #87A987 #E6C384 #7FB4CA #938AA9 #7AA89F #C5C9C5", "Kanagawa by rebelot"),
    _s("kanagawa-lotus", "Kanagawa Lotus", False, "#F2ECBC", "#545464", "#43436C", "#C9CBD1",
       "#1F1F28 #C84053 #6F894E #77713F #4D699B #B35B79 #597B75 #545464",
       "#8A8980 #D7474B #6E915F #836F4A #6693BF #624C83 #5E857A #43436C", "Kanagawa by rebelot"),
    _s("hacker-blue", "Hacker Blue", True, "#03080F", "#3FB8FF", "#3FB8FF", "#0B3A5E",
       "#03080F #FF5F6D #3FE0C5 #7FD4FF #1E90FF #5FA8FF #3FD0FF #9BD8FF",
       "#24506E #FF8A94 #7FF0DC #B8E8FF #5FB2FF #8CC2FF #8AE4FF #E6F6FF"),
    _s("hacker-green", "Hacker Green", True, "#020A04", "#33FF66", "#33FF66", "#0F4A22",
       "#020A04 #FF5F5F #33FF66 #C6FF4D #2ED7A0 #6CFF9E #3DFFD0 #A6FFBF",
       "#1F5C33 #FF8A8A #7DFF9E #DFFF8A #6EE8C0 #A3FFC2 #8AFFE4 #E6FFEC"),
    _s("hacker-red", "Hacker Red", True, "#0D0203", "#FF4D4D", "#FF4D4D", "#5A1218",
       "#0D0203 #FF2E2E #FF9E5E #FFD25E #FF6E8A #FF5EB0 #FF8E8E #FFB3B3",
       "#6B2228 #FF6B6B #FFBE8C #FFE38C #FF9BB0 #FF8CC8 #FFB8B8 #FFE6E6"),
    _s("everforest-dark", "Everforest Dark", True, "#2D353B", "#D3C6AA", "#D3C6AA", "#475258",
       "#475258 #E67E80 #A7C080 #DBBC7F #7FBBB3 #D699B6 #83C092 #D3C6AA",
       "#859289 #E67E80 #A7C080 #DBBC7F #7FBBB3 #D699B6 #83C092 #D3C6AA", "Everforest by sainnhe"),
    _s("everforest-light", "Everforest Light", False, "#FDF6E3", "#5C6A72", "#5C6A72", "#E6E2CC",
       "#5C6A72 #F85552 #8DA101 #DFA000 #3A94C5 #DF69BA #35A77C #DFDDC8",
       "#939F91 #F85552 #8DA101 #DFA000 #3A94C5 #DF69BA #35A77C #A6B0A0", "Everforest by sainnhe"),
    _s("night-owl", "Night Owl", True, "#011627", "#D6DEEB", "#80A4C2", "#1D3B53",
       "#011627 #EF5350 #22DA6E #ADDB67 #82AAFF #C792EA #21C7A8 #FFFFFF",
       "#575656 #EF5350 #22DA6E #FFEB95 #82AAFF #C792EA #7FDBCA #FFFFFF", "Night Owl by Sarah Drasner"),
    _s("light-owl", "Light Owl", False, "#FBFBFB", "#403F53", "#90A7B2", "#E0E0E0",
       "#403F53 #DE3D3B #08916A #E0AF02 #288ED7 #D6438A #2AA298 #F0F0F0",
       "#989FB1 #DE3D3B #08916A #DAAA01 #4876D6 #403F53 #2AA298 #F0F0F0", "Light Owl by Sarah Drasner"),
    _s("aura", "Aura", True, "#15141B", "#EDECEE", "#A277FF", "#3D375E",
       "#110F18 #FF6767 #61FFCA #FFCA85 #A277FF #A277FF #61FFCA #EDECEE",
       "#4D4D4D #FF6767 #61FFCA #FFCA85 #A277FF #A277FF #61FFCA #EDECEE", "Aura by Dalton Menezes"),
]

SCHEMES: dict[str, ColorScheme] = {s.id: s for s in _ALL}
DEFAULT_DARK = "openssh-dark"
DEFAULT_LIGHT = "openssh-light"
ALIASES = {"dark": DEFAULT_DARK, "light": DEFAULT_LIGHT}


def get_scheme(scheme_id: str) -> ColorScheme:
    return SCHEMES.get(ALIASES.get(scheme_id, scheme_id)) or SCHEMES[DEFAULT_DARK]


def resolve(setting: str | None, app_theme: str) -> str:
    """Scheme id to use: the saved one, or for "auto" the default matching the app theme."""
    if setting and setting != "auto" and ALIASES.get(setting, setting) in SCHEMES:
        return ALIASES.get(setting, setting)
    return DEFAULT_LIGHT if app_theme == "light" else DEFAULT_DARK
