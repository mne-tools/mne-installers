"""Set the installer version, e.g. ``python tools/bump_version.py 1.14.0``.

A trailing ``_N`` (e.g. ``1.14.0_1``) rebuilds an MNE-Python release that already
has installers, released as ``v1.14.0-postN``; without it, ``_0`` is used.
``tests/test_outdated.py`` checks that every place agrees.
"""

import re
import sys
from pathlib import Path

root = Path(__file__).parents[1]
construct_yaml_path = root / "recipes" / "mne-python" / "construct.yaml"
menu_recipe_path = root / "mne-installer-menu" / "recipe.yaml"

new = sys.argv[1] if "_" in sys.argv[1] else f"{sys.argv[1]}_0"
recipe = construct_yaml_path.read_text(encoding="utf-8")
old = re.search("^version: (.+)$", recipe, re.MULTILINE).group(1)
old_mne, new_mne = old.split("_")[0], new.split("_")[0]
# version, install prefixes, and env_prompt hold the full version (1.14.0_0)
recipe = recipe.replace(old, new)
# the mne and mne-installer-menu pins hold the MNE-Python version (1.14.0)
recipe = re.sub(
    rf"^(  - mne(-installer-menu)? =){re.escape(old_mne)}=",
    rf"\g<1>{new_mne}=",
    recipe,
    flags=re.MULTILINE,
)
construct_yaml_path.write_text(recipe, encoding="utf-8")
menu_recipe = menu_recipe_path.read_text(encoding="utf-8")
menu_recipe = menu_recipe.replace(f'version: "{old_mne}"', f'version: "{new_mne}"')
menu_recipe_path.write_text(menu_recipe, encoding="utf-8")
print(f"{old} -> {new}")
