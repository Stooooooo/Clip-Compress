"""Local preferences for Clip Compress."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


DEFAULTS = {
    'tooltips': True,
    'custom_fps': False,
    'lower_resolutions': False,
    'export_beside_source': True,
    'open_after_export': False,
    'remember': True,
}


def settings_file():
    base = os.getenv('LOCALAPPDATA')
    return (Path(base) if base else Path.home()) / 'Clip Compress' / 'settings.json'


def load_settings():
    try:
        value = json.loads(settings_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {'remember': False} if value.get('remember') is False else value


def save_settings(values):
    path = settings_file()
    if not values['remember']:
        values = {'remember': False}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as pending:
            temporary = Path(pending.name)
            json.dump(values, pending, indent=2)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
