"""Turning the app's models on and off, for one data folder (Tools → Models).

The setting is `disabled_models` in that folder's config.json, so it belongs to the
library it was made for and survives a restart. A model that is off is never run: no
check starts after a scan or from a button, it isn't loaded for a search, and its routes
answer 409. Its sidebar entries, menu items and training page are hidden or marked off.
What it found before is kept, and is used again when it is turned back on.

Nothing here downloads, removes or changes a model file: turning a model on only allows
it to run once it is set up (the setup screen and its own buttons still do that).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import AppConfig


@dataclass(frozen=True)
class Model:
    key: str
    name: str
    description: str
    needs: str | None = None  # another model it can't work without


MODELS = (
    Model("rotation", "Rotation check", "Finds sideways and upside-down photos."),
    Model("blur", "Learned blur check", "Rates how blurred each photo is, from your sharp and blurry verdicts."),
    Model("faces", "Face search", "Finds faces and groups them into people."),
    Model("content", "Content search", "Finds photos by what they show, like “bike” or “Strand”."),
    Model("keywords", "Keywords", "Learns keywords like “Strand” from your yes/no answers.", needs="content"),
    Model("people", "People outlines", "Tells people apart from the background in stills from video."),
)
BY_KEY = {m.key: m for m in MODELS}


class ModelOff(RuntimeError):
    """A model that was turned off was asked to run."""

    def __init__(self, key: str) -> None:
        super().__init__(f"{BY_KEY[key].name} is turned off (Tools → Models).")
        self.key = key


def switched_on(config: AppConfig | None, key: str) -> bool:
    """The user's own switch for this model (on unless they turned it off)."""
    return config is None or key not in (config.disabled_models or [])


def enabled(config: AppConfig | None, key: str) -> bool:
    """The model may run: its switch is on, and so is that of the model it needs."""
    model = BY_KEY[key]
    return switched_on(config, key) and (model.needs is None or enabled(config, model.needs))


def require(config: AppConfig | None, key: str) -> None:
    if not enabled(config, key):
        raise ModelOff(key)


def off_keys(config: AppConfig | None) -> list[str]:
    """The models that may not run (also those off because a model they need is)."""
    return [m.key for m in MODELS if not enabled(config, m.key)]


def listing(config: AppConfig | None) -> list[dict]:
    return [{"key": m.key, "name": m.name, "description": m.description,
             "needs": m.needs, "needs_name": BY_KEY[m.needs].name if m.needs else None,
             "on": switched_on(config, m.key), "enabled": enabled(config, m.key)} for m in MODELS]


def set_switches(config: AppConfig, switches: dict[str, bool]) -> None:
    """Turns the named models on or off and saves the config. Unknown keys raise
    KeyError before anything changes."""
    for key in switches:
        if key not in BY_KEY:
            raise KeyError(key)
    off = [k for k in (config.disabled_models or []) if k not in switches]
    off += [k for k, on in switches.items() if not on]
    config.disabled_models = [m.key for m in MODELS if m.key in off]
    config.save()
