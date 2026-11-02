"""
Colour schemes for the consoles opened by the launcher (PROD highlighting and
the per-group schemes).

A scheme is applied from inside the console with escape sequences, so it
works both in Windows Terminal and in the classic conhost, and it does not
require launching the terminal with a profile (we must own the PID of the
console process — see SshLauncher._launch):

  OSC 4;n;rgb:..   the 16 palette entries (ANSI colours used by ls, git, ...)
  OSC 10 / 11 / 12 default foreground / background / cursor colour

Setting the *default* colours (not the current attribute) is what keeps the
whole session themed: SGR 0 and `clear` coming from the remote shell fall
back to them.

Schemes use the Windows Terminal JSON format. The catalogue merges, in this
order (a later source replaces an earlier scheme of the same name, which is
how Windows Terminal itself lets the user override its defaults):

  Integrati                 BUILTIN_SCHEMES: the 14 schemes of Windows Terminal's
                            defaults.json (copied from version 1.24) plus
                            Ubuntu-ColorScheme, so the app works without WT
  Windows Terminal          defaults.json of the installed stable package (read
                            through the package registry key: the WindowsApps
                            folder cannot be listed but its files can be read),
                            then the schemes of settings.json (packaged and not)
  Windows Terminal Preview  the same for the Preview package
  Frammenti                 `schemes` of the fragments under
                            %LOCALAPPDATA%/%ProgramData%\\Microsoft\\Windows Terminal\\Fragments
  Importati                 schemes the user imported (preference `color_schemes`)

Windows Terminal's files are JSONC (comments, trailing commas): parse_jsonc.
Reading them is lenient (an invalid colour is skipped, as Windows Terminal
falls back to its own); importing is strict (see parse_import).
"""

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

NO_THEME = "Nessuno"
DEFAULT_PROD_THEME = "Ubuntu-ColorScheme"

# Windows Terminal key order == ANSI palette index 0..15
_PALETTE_KEYS = (
    "black", "red", "green", "yellow", "blue", "purple", "cyan", "white",
    "brightBlack", "brightRed", "brightGreen", "brightYellow",
    "brightBlue", "brightPurple", "brightCyan", "brightWhite",
)
COLOR_KEYS = ("background", "foreground", "cursorColor", "selectionBackground") + _PALETTE_KEYS
# Needed to import a scheme: the rest (cursor, selection) is optional.
REQUIRED_KEYS = ("background", "foreground") + _PALETTE_KEYS

ORIGIN_BUILTIN = "Integrati"
ORIGIN_WT = "Windows Terminal"
ORIGIN_PREVIEW = "Windows Terminal Preview"
ORIGIN_FRAGMENT = "Frammenti"
ORIGIN_IMPORTED = "Importati"
# Precedence (later wins) and display order.
ORIGINS = (ORIGIN_BUILTIN, ORIGIN_WT, ORIGIN_PREVIEW, ORIGIN_FRAGMENT, ORIGIN_IMPORTED)

# defaults.json of Windows Terminal 1.24 (14 schemes) + Ubuntu-ColorScheme, which
# is not in defaults.json but is what the PROD consoles have always used here.
BUILTIN_SCHEMES: Dict[str, Dict[str, str]] = {
    "Dimidium": {
        "background": "#141414", "foreground": "#BAB7B6", "cursorColor": "#37E57B",
        "selectionBackground": "#8DB8E5", "black": "#000000", "red": "#CF494C", "green": "#60B442",
        "yellow": "#DB9C11", "blue": "#0575D8", "purple": "#AF5ED2", "cyan": "#1DB6BB",
        "white": "#BAB7B6", "brightBlack": "#817E7E", "brightRed": "#FF643B",
        "brightGreen": "#37E57B", "brightYellow": "#FCCD1A", "brightBlue": "#688DFD",
        "brightPurple": "#ED6FE9", "brightCyan": "#32E0FB", "brightWhite": "#DEE3E4",
    },
    "Ottosson": {
        "background": "#000000", "foreground": "#bebebe", "cursorColor": "#ffffff",
        "selectionBackground": "#92a4fd", "black": "#000000", "red": "#be2c21", "green": "#3fae3a",
        "yellow": "#be9a4a", "blue": "#204dbe", "purple": "#bb54be", "cyan": "#00a7b2",
        "white": "#bebebe", "brightBlack": "#808080", "brightRed": "#ff3e30",
        "brightGreen": "#58ea51", "brightYellow": "#ffc944", "brightBlue": "#2f6aff",
        "brightPurple": "#fc74ff", "brightCyan": "#00e1f0", "brightWhite": "#ffffff",
    },
    "Campbell": {
        "background": "#0C0C0C", "foreground": "#CCCCCC", "cursorColor": "#FFFFFF",
        "black": "#0C0C0C", "red": "#C50F1F", "green": "#13A10E", "yellow": "#C19C00",
        "blue": "#0037DA", "purple": "#881798", "cyan": "#3A96DD", "white": "#CCCCCC",
        "brightBlack": "#767676", "brightRed": "#E74856", "brightGreen": "#16C60C",
        "brightYellow": "#F9F1A5", "brightBlue": "#3B78FF", "brightPurple": "#B4009E",
        "brightCyan": "#61D6D6", "brightWhite": "#F2F2F2",
    },
    "Campbell Powershell": {
        "background": "#012456", "foreground": "#CCCCCC", "cursorColor": "#FFFFFF",
        "black": "#0C0C0C", "red": "#C50F1F", "green": "#13A10E", "yellow": "#C19C00",
        "blue": "#0037DA", "purple": "#881798", "cyan": "#3A96DD", "white": "#CCCCCC",
        "brightBlack": "#767676", "brightRed": "#E74856", "brightGreen": "#16C60C",
        "brightYellow": "#F9F1A5", "brightBlue": "#3B78FF", "brightPurple": "#B4009E",
        "brightCyan": "#61D6D6", "brightWhite": "#F2F2F2",
    },
    "Vintage": {
        "background": "#000000", "foreground": "#C0C0C0", "cursorColor": "#FFFFFF",
        "black": "#000000", "red": "#800000", "green": "#008000", "yellow": "#808000",
        "blue": "#000080", "purple": "#800080", "cyan": "#008080", "white": "#C0C0C0",
        "brightBlack": "#808080", "brightRed": "#FF0000", "brightGreen": "#00FF00",
        "brightYellow": "#FFFF00", "brightBlue": "#0000FF", "brightPurple": "#FF00FF",
        "brightCyan": "#00FFFF", "brightWhite": "#FFFFFF",
    },
    "One Half Dark": {
        "background": "#282C34", "foreground": "#DCDFE4", "cursorColor": "#FFFFFF",
        "black": "#282C34", "red": "#E06C75", "green": "#98C379", "yellow": "#E5C07B",
        "blue": "#61AFEF", "purple": "#C678DD", "cyan": "#56B6C2", "white": "#DCDFE4",
        "brightBlack": "#5A6374", "brightRed": "#E06C75", "brightGreen": "#98C379",
        "brightYellow": "#E5C07B", "brightBlue": "#61AFEF", "brightPurple": "#C678DD",
        "brightCyan": "#56B6C2", "brightWhite": "#DCDFE4",
    },
    "One Half Light": {
        "background": "#FAFAFA", "foreground": "#383A42", "cursorColor": "#4F525D",
        "selectionBackground": "#383A42", "black": "#383A42", "red": "#E45649", "green": "#50A14F",
        "yellow": "#C18301", "blue": "#0184BC", "purple": "#A626A4", "cyan": "#0997B3",
        "white": "#FAFAFA", "brightBlack": "#4F525D", "brightRed": "#DF6C75",
        "brightGreen": "#98C379", "brightYellow": "#E4C07A", "brightBlue": "#61AFEF",
        "brightPurple": "#C577DD", "brightCyan": "#56B5C1", "brightWhite": "#FFFFFF",
    },
    "Solarized Dark": {
        "background": "#002B36", "foreground": "#839496", "cursorColor": "#FFFFFF",
        "black": "#002B36", "red": "#DC322F", "green": "#859900", "yellow": "#B58900",
        "blue": "#268BD2", "purple": "#D33682", "cyan": "#2AA198", "white": "#EEE8D5",
        "brightBlack": "#073642", "brightRed": "#CB4B16", "brightGreen": "#586E75",
        "brightYellow": "#657B83", "brightBlue": "#839496", "brightPurple": "#6C71C4",
        "brightCyan": "#93A1A1", "brightWhite": "#FDF6E3",
    },
    "Solarized Light": {
        "background": "#FDF6E3", "foreground": "#657B83", "cursorColor": "#002B36",
        "selectionBackground": "#2C4D57", "black": "#002B36", "red": "#DC322F", "green": "#859900",
        "yellow": "#B58900", "blue": "#268BD2", "purple": "#D33682", "cyan": "#2AA198",
        "white": "#EEE8D5", "brightBlack": "#073642", "brightRed": "#CB4B16",
        "brightGreen": "#586E75", "brightYellow": "#657B83", "brightBlue": "#839496",
        "brightPurple": "#6C71C4", "brightCyan": "#93A1A1", "brightWhite": "#FDF6E3",
    },
    "Tango Dark": {
        "background": "#000000", "foreground": "#D3D7CF", "cursorColor": "#FFFFFF",
        "black": "#000000", "red": "#CC0000", "green": "#4E9A06", "yellow": "#C4A000",
        "blue": "#3465A4", "purple": "#75507B", "cyan": "#06989A", "white": "#D3D7CF",
        "brightBlack": "#555753", "brightRed": "#EF2929", "brightGreen": "#8AE234",
        "brightYellow": "#FCE94F", "brightBlue": "#729FCF", "brightPurple": "#AD7FA8",
        "brightCyan": "#34E2E2", "brightWhite": "#EEEEEC",
    },
    "Tango Light": {
        "background": "#FFFFFF", "foreground": "#555753", "cursorColor": "#000000",
        "selectionBackground": "#141414", "black": "#000000", "red": "#CC0000", "green": "#4E9A06",
        "yellow": "#C4A000", "blue": "#3465A4", "purple": "#75507B", "cyan": "#06989A",
        "white": "#D3D7CF", "brightBlack": "#555753", "brightRed": "#EF2929",
        "brightGreen": "#8AE234", "brightYellow": "#FCE94F", "brightBlue": "#729FCF",
        "brightPurple": "#AD7FA8", "brightCyan": "#34E2E2", "brightWhite": "#EEEEEC",
    },
    "Dark+": {
        "background": "#1e1e1e", "foreground": "#cccccc", "cursorColor": "#808080",
        "selectionBackground": "#ffffff", "black": "#000000", "red": "#cd3131", "green": "#0dbc79",
        "yellow": "#e5e510", "blue": "#2472c8", "purple": "#bc3fbc", "cyan": "#11a8cd",
        "white": "#e5e5e5", "brightBlack": "#666666", "brightRed": "#f14c4c",
        "brightGreen": "#23d18b", "brightYellow": "#f5f543", "brightBlue": "#3b8eea",
        "brightPurple": "#d670d6", "brightCyan": "#29b8db", "brightWhite": "#e5e5e5",
    },
    "CGA": {
        "background": "#000000", "foreground": "#AAAAAA", "cursorColor": "#00AA00",
        "selectionBackground": "#FFFFFF", "black": "#000000", "red": "#AA0000", "green": "#00AA00",
        "yellow": "#AA5500", "blue": "#0000AA", "purple": "#AA00AA", "cyan": "#00AAAA",
        "white": "#AAAAAA", "brightBlack": "#555555", "brightRed": "#FF5555",
        "brightGreen": "#55FF55", "brightYellow": "#FFFF55", "brightBlue": "#5555FF",
        "brightPurple": "#FF55FF", "brightCyan": "#55FFFF", "brightWhite": "#FFFFFF",
    },
    "IBM 5153": {
        "background": "#000000", "foreground": "#AAAAAA", "cursorColor": "#00AA00",
        "selectionBackground": "#FFFFFF", "black": "#000000", "red": "#AA0000", "green": "#00AA00",
        "yellow": "#C47E00", "blue": "#0000AA", "purple": "#AA00AA", "cyan": "#00AAAA",
        "white": "#AAAAAA", "brightBlack": "#555555", "brightRed": "#FF5555",
        "brightGreen": "#55FF55", "brightYellow": "#FFFF55", "brightBlue": "#5555FF",
        "brightPurple": "#FF55FF", "brightCyan": "#55FFFF", "brightWhite": "#FFFFFF",
    },
    "Ubuntu-ColorScheme": {
        "background": "#300A24", "foreground": "#FFFFFF", "cursorColor": "#FFFFFF",
        "black": "#171421", "red": "#C21A23", "green": "#26A269", "yellow": "#A2734C",
        "blue": "#0037DA", "purple": "#881798", "cyan": "#3A96DD", "white": "#CCCCCC",
        "brightBlack": "#767676", "brightRed": "#C01C28", "brightGreen": "#26A269",
        "brightYellow": "#A2734C", "brightBlue": "#08458F", "brightPurple": "#A347BA",
        "brightCyan": "#2C9FB3", "brightWhite": "#F2F2F2",
    },
}

_HEX6 = re.compile(r"^#[0-9a-fA-F]{6}$")
_HEX3 = re.compile(r"^#[0-9a-fA-F]{3}$")
MAX_NAME = 80


# ----------------------------------------------------------------------
# Colours and JSONC

def normalize_color(value: Any, upper: bool = True) -> Optional[str]:
    """'#abc' / '#aabbcc' -> '#AABBCC' (lower case with upper=False); None for
    anything that is not #RGB or #RRGGBB."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _HEX3.match(value):
        value = "#" + "".join(c * 2 for c in value[1:])
    elif not _HEX6.match(value):
        return None
    return value.upper() if upper else value.lower()


def _rgb(color: Any) -> Optional[str]:
    c = normalize_color(color, upper=False)
    return f"rgb:{c[1:3]}/{c[3:5]}/{c[5:7]}" if c else None


def strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas, leaving strings alone."""
    out: List[str] = []
    i, n, in_str = 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
        elif c == '"':
            in_str = True
            out.append(c)
            i += 1
        elif c == "/" and text[i + 1:i + 2] == "/":
            while i < n and text[i] not in "\r\n":
                i += 1
        elif c == "/" and text[i + 1:i + 2] == "*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    s = "".join(out)
    res: List[str] = []
    i, in_str = 0, False
    while i < len(s):
        c = s[i]
        if in_str:
            res.append(c)
            if c == "\\" and i + 1 < len(s):
                res.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            res.append(c)
        elif c == ",":
            j = i + 1
            while j < len(s) and s[j] in " \t\r\n":
                j += 1
            if not (j < len(s) and s[j] in "}]"):      # a trailing comma is dropped
                res.append(c)
        else:
            res.append(c)
        i += 1
    return "".join(res)


def parse_jsonc(text: str) -> Any:
    """json.loads for JSON with comments and trailing commas (a BOM is fine).
    Raises ValueError (json.JSONDecodeError) with line/column on bad JSON."""
    return json.loads(strip_jsonc(text.lstrip("\ufeff")))


# ----------------------------------------------------------------------
# Schemes: lenient (reading Windows Terminal) and strict (importing)

def clean_scheme(obj: Any) -> Optional[Dict[str, str]]:
    """Lenient: the valid colours of a scheme object, normalised, plus its name;
    None when it has no name or no valid colour at all. An invalid colour is
    skipped, as Windows Terminal falls back to its own default for it."""
    if not isinstance(obj, Mapping):
        return None
    name = obj.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    out = {"name": name.strip()}
    for key in COLOR_KEYS:
        color = normalize_color(obj.get(key))
        if color:
            out[key] = color
    return out if len(out) > 1 else None


def check_scheme(obj: Any) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Strict: (scheme, None) or (None, error in Italian). Needs a name,
    background, foreground and the 16 ANSI colours, all #RGB or #RRGGBB;
    cursorColor and selectionBackground are optional but, if present, valid.
    Other keys are ignored."""
    if not isinstance(obj, Mapping):
        return None, "non è un oggetto JSON"
    name = obj.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "manca il nome ('name')"
    name = name.strip()
    if len(name) > MAX_NAME or any(ord(c) < 32 for c in name):
        return None, f"nome non valido (massimo {MAX_NAME} caratteri, senza caratteri di controllo)"
    out = {"name": name}
    for key in COLOR_KEYS:
        if key not in obj or obj[key] is None:
            if key in REQUIRED_KEYS:
                return None, f"manca il colore '{key}'"
            continue
        color = normalize_color(obj[key])
        if color is None:
            return None, f"'{key}': colore non valido ({obj[key]!r}), serve #RGB o #RRGGBB"
        out[key] = color
    return out, None


@dataclass
class ImportResult:
    schemes: Dict[str, Dict[str, str]] = field(default_factory=dict)   # final name -> scheme
    renamed: List[Tuple[str, str]] = field(default_factory=list)       # (name in the file, final)
    skipped: List[str] = field(default_factory=list)                   # already present, same colours
    errors: List[str] = field(default_factory=list)


def _same_colors(a: Mapping[str, str], b: Mapping[str, str]) -> bool:
    return all(normalize_color(a.get(k)) == normalize_color(b.get(k)) for k in COLOR_KEYS)


def _unique_name(name: str, taken: Iterable[str]) -> str:
    taken_cf = {t.casefold() for t in taken}
    candidate, n = f"{name} (importato)", 1
    while candidate.casefold() in taken_cf:
        n += 1
        candidate = f"{name} (importato {n})"
    return candidate


def _scheme_objects(data: Any) -> Tuple[List[Any], Optional[str]]:
    """The scheme objects in what was parsed: a scheme, a list of them,
    {"schemes": [...]} (settings.json, a fragment) or a whole settings.json."""
    if isinstance(data, list):
        return data, None
    if isinstance(data, Mapping):
        if isinstance(data.get("schemes"), list):
            return data["schemes"], None
        if "name" in data or any(k in data for k in COLOR_KEYS):
            return [data], None          # a lone scheme (a nameless one is reported as such)
        if "schemes" in data:
            return [], "'schemes' non è una lista"
    return [], ("non trovo schemi: serve uno schema, una lista di schemi, "
                "{\"schemes\": [...]} o un settings.json di Windows Terminal")


def parse_import(text: str, existing: Optional[Mapping[str, Mapping]] = None) -> ImportResult:
    """Strict import of pasted text or the content of a .json file.

    Accepts a scheme object, a list, {"schemes": [...]} or a whole settings.json
    (comments and trailing commas allowed). Every scheme is validated with
    check_scheme; the bad ones are reported in `errors` and skipped, the good
    ones imported. A name already in the catalogue (`existing`: name -> scheme,
    compared without case) is never overwritten: the same colours are skipped
    as "already there", different colours get a unique " (importato)" suffix."""
    result = ImportResult()
    existing = dict(existing) if existing is not None else {name: i.scheme for name, i in catalog().items()}
    try:
        data = parse_jsonc(text)
    except ValueError as e:
        line, col = getattr(e, "lineno", None), getattr(e, "colno", None)
        where = f" (riga {line}, colonna {col})" if line else ""
        result.errors.append(f"JSON non valido{where}: {getattr(e, 'msg', e)}")
        return result
    objects, error = _scheme_objects(data)
    if error:
        result.errors.append(error)
        return result
    if not objects:
        result.errors.append("l'elenco degli schemi è vuoto")
        return result
    lower = {n.casefold(): n for n in existing}
    for i, obj in enumerate(objects, 1):
        scheme, err = check_scheme(obj)
        label = (obj.get("name") if isinstance(obj, Mapping) and isinstance(obj.get("name"), str)
                 else f"#{i}")
        if err:
            result.errors.append(f"{label}: {err}")
            continue
        name = scheme["name"]
        clash = lower.get(name.casefold())
        if clash is not None:
            other = result.schemes.get(clash) or existing.get(clash)
            if other is not None and _same_colors(other, scheme):
                result.skipped.append(name)
                continue
            final = _unique_name(name, list(lower.values()))
            scheme = dict(scheme, name=final)
            result.renamed.append((name, final))
            name = final
        result.schemes[name] = scheme
        lower[name.casefold()] = name
    return result


# ----------------------------------------------------------------------
# Sources of Windows Terminal

def _wt_settings_path() -> Path:
    """settings.json of the packaged (Store/winget) stable Windows Terminal."""
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return local / "Packages" / "Microsoft.WindowsTerminal_8wekyb3d8bbwe" / "LocalState" / "settings.json"


def _local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))


def _version_key(package: str) -> tuple:
    version = package.split("_")[1] if "_" in package else ""
    return tuple(int(p) if p.isdigit() else 0 for p in version.split("."))


def _package_defaults(prefix: str) -> Optional[Path]:
    """defaults.json of the newest installed package called `prefix`_<version>...
    The package folder cannot be listed (C:\\Program Files\\WindowsApps), but the
    package full names are in the registry and the files can be read by path."""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"PackagedCom\Package")
        names = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except (ImportError, OSError):
        return None
    packages = sorted((n for n in names if n.startswith(prefix + "_")), key=_version_key)
    if not packages:
        return None
    root = Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / "WindowsApps"
    path = root / packages[-1] / "defaults.json"
    return path if path.exists() else None


def source_files() -> List[Tuple[str, Path]]:
    """[(origin, file)] in precedence order. Files that do not exist are fine."""
    local = _local_appdata()
    out: List[Tuple[str, Path]] = []
    stable = _package_defaults("Microsoft.WindowsTerminal")
    if stable:
        out.append((ORIGIN_WT, stable))
    out.append((ORIGIN_WT, _wt_settings_path()))
    out.append((ORIGIN_WT, local / "Microsoft" / "Windows Terminal" / "settings.json"))
    preview = _package_defaults("Microsoft.WindowsTerminalPreview")
    if preview:
        out.append((ORIGIN_PREVIEW, preview))
    out.append((ORIGIN_PREVIEW, local / "Packages" / "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe"
                / "LocalState" / "settings.json"))
    for base in (local, Path(os.environ.get("ProgramData", r"C:\ProgramData"))):
        fragments = base / "Microsoft" / "Windows Terminal" / "Fragments"
        try:
            found = sorted(fragments.rglob("*.json"))
        except OSError:
            found = []
        out.extend((ORIGIN_FRAGMENT, f) for f in found)
    return out


_file_cache: Dict[Path, Tuple[tuple, Dict[str, Dict[str, str]]]] = {}


def _schemes_of(path: Path) -> Dict[str, Dict[str, str]]:
    """Schemes in one Windows Terminal JSONC file (cached by mtime and size)."""
    try:
        st = path.stat()
    except OSError:
        return {}
    sig = (st.st_mtime_ns, st.st_size)
    cached = _file_cache.get(path)
    if cached and cached[0] == sig:
        return cached[1]
    schemes: Dict[str, Dict[str, str]] = {}
    try:
        data = parse_jsonc(path.read_text(encoding="utf-8-sig"))
        for obj in (data.get("schemes") or []) if isinstance(data, Mapping) else []:
            scheme = clean_scheme(obj)
            if scheme:
                schemes[scheme["name"]] = scheme
    except (OSError, ValueError) as e:
        logging.debug(f"Unreadable Windows Terminal file {path}: {e}")
    _file_cache[path] = (sig, schemes)
    return schemes


# ----------------------------------------------------------------------
# The catalogue

@dataclass(frozen=True)
class SchemeInfo:
    name: str
    origin: str
    scheme: Dict[str, str]


def _stored_imported() -> Dict[str, Dict[str, str]]:
    try:
        from ..config.app_settings import AppSettings
        return AppSettings.get("color_schemes")
    except Exception as e:
        logging.debug(f"Imported schemes unavailable: {e}")
        return {}


def catalog(imported: Optional[Mapping[str, Mapping]] = None) -> Dict[str, SchemeInfo]:
    """name -> SchemeInfo of every scheme, the winning source of each name
    deciding the origin. `imported` (name -> scheme) defaults to the saved
    preference; the settings dialog passes its working copy."""
    result: Dict[str, SchemeInfo] = {}

    def add(origin: str, schemes: Mapping[str, Mapping]) -> None:
        for name, scheme in schemes.items():
            result[name] = SchemeInfo(name, origin, dict(scheme))

    add(ORIGIN_BUILTIN, BUILTIN_SCHEMES)
    for origin, path in source_files():
        add(origin, _schemes_of(path))
    add(ORIGIN_IMPORTED, _stored_imported() if imported is None else imported)
    return result


def available_schemes(imported: Optional[Mapping[str, Mapping]] = None) -> Dict[str, Dict[str, str]]:
    return {name: info.scheme for name, info in catalog(imported).items()}


def scheme_names(imported: Optional[Mapping[str, Mapping]] = None) -> List[str]:
    """Plain choices: 'Nessuno' first, then every scheme alphabetically."""
    return [NO_THEME] + sorted(catalog(imported), key=str.lower)


def grouped_scheme_names(imported: Optional[Mapping[str, Mapping]] = None) -> List[Tuple[str, List[str]]]:
    """[(origin, [names])] in display order (ORIGINS), empty origins left out,
    names alphabetical inside each."""
    by_origin: Dict[str, List[str]] = {}
    for name, info in catalog(imported).items():
        by_origin.setdefault(info.origin, []).append(name)
    return [(o, sorted(by_origin[o], key=str.lower)) for o in ORIGINS if o in by_origin]


def find_scheme(name: str, imported: Optional[Mapping[str, Mapping]] = None) -> Optional[Dict[str, str]]:
    info = catalog(imported).get(name)
    return info.scheme if info else None


# ----------------------------------------------------------------------
# Applying a scheme

def osc_sequences(name: str, imported: Optional[Mapping[str, Mapping]] = None) -> Optional[str]:
    """Escape sequences applying scheme `name` (with \\x1b / \\x07), or None
    for 'Nessuno', an empty name or an unknown scheme."""
    if not name or name == NO_THEME:
        return None
    scheme = find_scheme(name, imported)
    if scheme is None:
        logging.warning(f"Console scheme {name!r} not found, console left unthemed")
        return None
    seq = []
    for i, key in enumerate(_PALETTE_KEYS):
        rgb = _rgb(scheme.get(key))
        if rgb:
            seq.append(f"\x1b]4;{i};{rgb}\x07")
    for code, key in ((10, "foreground"), (11, "background"), (12, "cursorColor")):
        rgb = _rgb(scheme.get(key))
        if rgb:
            seq.append(f"\x1b]{code};{rgb}\x07")
    return "".join(seq) or None


def powershell_apply(seq: str) -> str:
    """PowerShell statement that writes `seq` to the console and clears it, so
    screen and scrollback repaint in the new default colours.

    Control characters can't travel on the command line: ESC and BEL are
    spelled '|' and '!' (never used by the sequences) and restored by
    PowerShell."""
    seq += "\x1b[2J\x1b[3J\x1b[H"
    return ("[Console]::Write('{}'.Replace('|',[string][char]27)"
            ".Replace('!',[string][char]7))".format(
                seq.replace("\x1b", "|").replace("\x07", "!")))
