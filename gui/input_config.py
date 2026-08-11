"""User-customisable keyboard shortcuts and mouse gestures.

Persisted as JSON next to the reports so a rebind survives a restart.  Unknown
or missing keys fall back to the defaults rather than raising -- a corrupt
settings file should not stop the app from starting.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG_DIR = Path.home() / ".media_dup_review"
CONFIG_PATH = CONFIG_DIR / "input_settings.json"

ACTIONS = (
    "keep", "delete", "next_group", "prev_group", "skip_group",
    "apply_recommendation", "next_undecided", "compare", "undo",
)

# Upper bound offered in the UI; more threads than this only adds contention.
MAX_SCAN_WORKERS = 32

# Pressing 1-9 keeps that numbered file and marks the group's others for
# deletion. Fixed rather than rebindable -- it is positional, not an action.
KEEP_NTH_KEYS = tuple(str(n) for n in range(1, 10))

# Single keys rather than chords: at thousands of files, a modifier on every
# decision is real physical effort. They are suppressed while a text field has
# focus (see MainWindow._shortcut_blocked) so typing in the search box is safe.
DEFAULT_KEYS = {
    "keep": "K",
    "delete": "D",
    "next_group": "Right",
    "prev_group": "Left",
    "skip_group": "S",
    "apply_recommendation": "R",
    "next_undecided": "U",
    "compare": "C",
    "undo": "Ctrl+Z",
}

# Bumped when the shipped defaults change. A settings file written by an older
# version has its *untouched* bindings upgraded, while anything the user
# deliberately changed is preserved -- see _upgrade_legacy_keys.
SETTINGS_VERSION = 2

# What version 1 shipped with. Needed to tell "user chose Ctrl+K" apart from
# "Ctrl+K was simply the default back then".
LEGACY_DEFAULT_KEYS = {
    1: {
        "keep": "Ctrl+K",
        "delete": "Ctrl+D",
        "next_group": "Ctrl+Right",
        "prev_group": "Ctrl+Left",
        "skip_group": "Ctrl+N",
    },
}


def _upgrade_legacy_keys(keys: dict[str, str], version: int) -> dict[str, str]:
    """Move bindings still sitting on an old default onto the new default.

    A binding that differs from the old default was a deliberate choice and is
    left exactly as it is.
    """
    upgraded = dict(keys)
    for old_version, old_defaults in sorted(LEGACY_DEFAULT_KEYS.items()):
        if version > old_version:
            continue
        for action, old_default in old_defaults.items():
            if upgraded.get(action) == old_default:
                upgraded[action] = DEFAULT_KEYS[action]
    return upgraded


# Gesture tokens understood by gui.group_viewer.
DEFAULT_MOUSE = {
    "keep": "left_click",
    "delete": "right_click",
    "next_group": "double_click",
    "prev_group": "middle_click",
    "skip_group": "shift_left_click",
    "apply_recommendation": "none",
    "next_undecided": "none",
    "compare": "ctrl_left_click",
    "undo": "none",
}

MOUSE_GESTURES = (
    "left_click",
    "right_click",
    "middle_click",
    "double_click",
    "shift_left_click",
    "ctrl_left_click",
    "none",
)

GESTURE_LABELS = {
    "left_click": "Left click",
    "right_click": "Right click",
    "middle_click": "Middle click",
    "double_click": "Double click",
    "shift_left_click": "Shift + left click",
    "ctrl_left_click": "Ctrl + left click",
    "none": "(disabled)",
}

ACTION_LABELS = {
    "keep": "Keep file",
    "delete": "Mark for deletion",
    "next_group": "Next group",
    "prev_group": "Previous group",
    "skip_group": "Skip group",
    "apply_recommendation": "Keep ★ recommended, delete rest",
    "next_undecided": "Jump to next undecided group",
    "compare": "Compare side by side",
    "undo": "Undo last decision",
}


@dataclass
class InputConfig:
    """Key/gesture bindings, auto-advance, and scan performance settings."""

    keys: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_KEYS))
    mouse: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MOUSE))
    auto_advance: bool = True
    # Threads used for hashing. 0 means "pick a sensible number for this CPU".
    scan_workers: int = 0
    version: int = SETTINGS_VERSION

    def workers_or_none(self) -> int | None:
        """``None`` when set to auto, so core.pipeline chooses the default."""
        return self.scan_workers if self.scan_workers > 0 else None

    def key_for(self, action: str) -> str:
        return self.keys.get(action) or DEFAULT_KEYS.get(action, "")

    def gesture_for(self, action: str) -> str:
        return self.mouse.get(action) or DEFAULT_MOUSE.get(action, "none")

    def action_for_gesture(self, gesture: str) -> str | None:
        """Reverse lookup, used by the review cards to route a click.

        ``"none"`` means *unbound*, so it must never resolve to an action --
        several actions share it, and matching would hand every one of them the
        first action in the list.
        """
        if not gesture or gesture == "none":
            return None
        for action in ACTIONS:
            if self.gesture_for(action) == gesture:
                return action
        return None

    def conflicts(self) -> list[str]:
        """Human-readable descriptions of duplicate bindings, if any."""
        problems: list[str] = []
        for label, mapping in (("shortcut", self.keys), ("mouse gesture", self.mouse)):
            seen: dict[str, str] = {}
            for action in ACTIONS:
                binding = mapping.get(action, "")
                if not binding or binding == "none":
                    continue
                if binding in seen:
                    problems.append(
                        f"{label} '{binding}' is bound to both "
                        f"{ACTION_LABELS[seen[binding]]} and {ACTION_LABELS[action]}"
                    )
                seen[binding] = action
        return problems

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> InputConfig:
        keys = dict(DEFAULT_KEYS)
        mouse = dict(DEFAULT_MOUSE)
        if isinstance(data.get("keys"), dict):
            keys.update({k: v for k, v in data["keys"].items() if k in ACTIONS and isinstance(v, str)})
        if isinstance(data.get("mouse"), dict):
            mouse.update(
                {k: v for k, v in data["mouse"].items()
                 if k in ACTIONS and v in MOUSE_GESTURES}
            )
        version = data.get("version", 1)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            version = 1
        if version < SETTINGS_VERSION:
            keys = _upgrade_legacy_keys(keys, version)

        workers = data.get("scan_workers", 0)
        if not isinstance(workers, int) or isinstance(workers, bool) or workers < 0:
            workers = 0
        return cls(
            keys=keys, mouse=mouse,
            auto_advance=bool(data.get("auto_advance", True)),
            scan_workers=min(workers, MAX_SCAN_WORKERS),
        )


def load(path: Path = CONFIG_PATH) -> InputConfig:
    """Load bindings, falling back to defaults on anything unreadable."""
    path = Path(path)
    if not path.exists():
        return InputConfig()
    try:
        return InputConfig.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, TypeError):
        return InputConfig()


def save(config: InputConfig, path: Path = CONFIG_PATH) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config.to_dict(), indent=2), encoding="utf-8")
    return path
