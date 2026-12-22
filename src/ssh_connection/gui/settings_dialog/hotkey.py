"""Hotkey field of the settings dialog: key combination -> binding string, and the
capture of the combination while the field has the focus.
"""

from typing import Optional, Set

from ...config.app_settings import DEFAULTS
from ..hotkey_manager import KEYS, MODIFIERS, parse_binding
from .constants import HOTKEY_HINT


# Tk keysym of a modifier key -> our modifier name
_MOD_KEYSYMS = {
    "Control_L": "Ctrl", "Control_R": "Ctrl",
    "Shift_L": "Shift", "Shift_R": "Shift",
    "Alt_L": "Alt", "Alt_R": "Alt",
    "Win_L": "Win", "Win_R": "Win",
}

_VK_TO_KEY = {vk: name for name, vk in KEYS.items()}


def binding_from_keys(mods: Set[str], keysym: str, keycode: Optional[int] = None) -> Optional[str]:
    """Pressed modifiers + final key -> 'Ctrl+Shift+Space', or None if the
    key is not supported or the combination is not valid.

    On Windows Tk's `keycode` is the virtual-key code: it is preferred over
    the keysym, which depends on the layout and on Shift (Shift+1 is
    'exclam' on an Italian keyboard, but VK 0x31 either way)."""
    if keycode in _VK_TO_KEY:
        key = _VK_TO_KEY[keycode]
    elif keysym == "space":
        key = "Space"
    elif len(keysym) == 1 and keysym.isalnum():
        key = keysym.upper()
    elif keysym.upper() in KEYS:          # F1..F12
        key = keysym.upper()
    else:
        return None
    binding = "+".join([n for n, _ in MODIFIERS if n in mods] + [key])
    return binding if parse_binding(binding) else None


class HotkeyMixin:
    """Shortcut field of the General page: capture of the key combination."""

    def _set_binding(self, binding: str) -> None:
        self._binding = binding
        self._var_hotkey.set(binding)

    def _reset_hotkey(self) -> None:
        self._set_binding(DEFAULTS["hotkey"])
        self._var_hotkey_hint.set("Ripristinata la scorciatoia predefinita.")
        self._top.focus_set()

    def _capture_start(self, _event=None) -> None:
        if self._capturing:
            return
        self._capturing = True
        self._pressed.clear()
        if self._hotkey_suspend:
            self._hotkey_suspend(True)
        self._var_hotkey_hint.set("Premi la combinazione... (Esc annulla)")

    def _capture_end(self, _event=None) -> None:
        if not self._capturing:
            return
        self._capturing = False
        self._pressed.clear()
        self._var_hotkey.set(self._binding)
        if self._hotkey_suspend:
            self._hotkey_suspend(False)
        self._var_hotkey_hint.set(HOTKEY_HINT)

    def _on_key_press(self, event) -> str:
        keysym = event.keysym
        if keysym in _MOD_KEYSYMS:
            self._pressed.add(_MOD_KEYSYMS[keysym])
            # Live preview of the modifiers being held.
            self._var_hotkey.set("+".join(n for n, _ in MODIFIERS if n in self._pressed) + "+...")
            return "break"
        if keysym == "Escape" and not self._pressed:
            self._top.focus_set()           # cancel: FocusOut restores the value
            return "break"
        if keysym == "Tab" and not self._pressed:
            return None                     # let Tab move the focus
        binding = binding_from_keys(self._pressed, keysym, event.keycode)
        if binding is None:
            self._var_hotkey_hint.set(
                "Combinazione non valida: serve almeno un modificatore (Ctrl, Shift, Alt, Win) "
                "e un tasto tra lettere, numeri, Spazio, F1-F12.")
            self._var_hotkey.set(self._binding)
            return "break"
        self._set_binding(binding)
        self._var_hotkey_hint.set(f"Nuova scorciatoia: {binding}  (Salva per applicarla)")
        self._top.focus_set()               # done: leave the field
        return "break"

    def _on_key_release(self, event) -> str:
        if event.keysym in _MOD_KEYSYMS:
            self._pressed.discard(_MOD_KEYSYMS[event.keysym])
            if self._capturing and not self._pressed:
                self._var_hotkey.set(self._binding)
        return "break"
