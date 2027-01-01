"""Look for outdated packages and suggest updates."""

# %%
import compression.zstd
import functools
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import packaging.version
import requests
import yaml
import tomllib

try:
    from joblib import Memory, expires_after
except ImportError:

    def _cache(fun):
        return fun
else:
    memory = Memory(Path(__file__).parent / ".joblib_cache", verbose=0)
    _cache = memory.cache(cache_validation_callback=expires_after(minutes=60))

recipe_dir = Path(__file__).parents[1] / "recipes" / "mne-python"
construct_yaml_path = recipe_dir / "construct.yaml"
print(f"Analyzing spec file: {construct_yaml_path}\n")

recipe = construct_yaml_path.read_text(encoding="utf-8")
lines = [line.strip() for line in recipe.splitlines()]
try:  # in case we ever add extra_envs back
    end = lines.index("extra_envs:")
except ValueError:
    end = len(lines)
lines = [
    line
    for line in lines[lines.index("specs:") + 1 : end]
    if line and not line.startswith("#")
]
for line in lines:
    assert line.startswith("- "), f"Line does not start with '- ': {line=}"
lines = [line[2:] for line in lines]
specs = yaml.safe_load(recipe)["specs"]
assert len(specs) == len(lines), f"{len(specs)=} != {len(lines)=}"
# tools/bump_version.py sets the version in all of these places, make sure they agree
installer_version = yaml.safe_load(recipe)["version"]
got = set(re.findall(r"[0-9]+\.[0-9]+\.[0-9]+_[0-9]+", recipe))
assert got == {installer_version}, f"{installer_version=} but recipe has {got}"
menu_recipe_path = recipe_dir.parents[1] / "mne-installer-menu" / "recipe.yaml"
menu_recipe = menu_recipe_path.read_text(encoding="utf-8")
got = set(re.findall(r"^  - mne(?:-installer-menu)? =([^=]+)=", recipe, re.MULTILINE))
got |= set(re.findall(r'^  version: "(.+)"$', menu_recipe, re.MULTILINE))
assert got == {installer_version.split("_")[0]}, f"{installer_version=} but {got=}"
LJUST = 25


@dataclass()
class Package:  # noqa: D101
    name: str
    version_spec: str | None
    version_conda_forge: str | None = None
    # per line, not per name, so one held-back OS-specific line doesn't hide the others
    allow_outdated: bool = False


packages: list[Package] = []

for line, spec in zip(lines, specs):
    if "#" in line:
        line_spec, comment = line.split("#", maxsplit=1)
        line_spec = line_spec.strip()
    else:
        line_spec, comment = line, ""
    assert line_spec == spec, f"{line_spec=} != {spec=}"
    del line_spec

    if " " in spec:
        assert spec.count(" ") == 1, f"Wrong number of spaces in spec: {spec}"
        name, version = spec.split(" ")
        version = (version.lstrip("~=").split("="))[0].rstrip("*")  # build number
        if version == "!":  # this is "a !=something", we can skip it
            version = None
        elif version.startswith(("<", ">")):  # "a <something" or ">=something"
            version = None
    else:
        name = spec
        version = None

    if "locally_built" in comment:
        # This is a locally built package, we can skip it
        print(f"Skipping locally built package: {name}")
        continue

    packages.append(
        Package(
            name=name,
            version_spec=version,
            allow_outdated="allow_outdated" in comment,
        )
    )
    del name, version


@_cache
def get_github_file(filename, *, repo="mne-tools/mne-python"):
    """Get conda json for a package."""
    url = f"https://github.com/{repo}/raw/refs/heads/main/{filename}"
    r = requests.get(url)
    # otherwise a moved/renamed file silently yields GitHub's HTML 404 page
    r.raise_for_status()
    return r.text


def _flatten_v1_deps(deps):
    """Expand rattler-build if/then/else selector entries into a flat dep list."""
    flat = []
    for dep in deps:
        if isinstance(dep, dict):
            for branch in ("then", "else"):
                branch = dep.get(branch, [])
                if not isinstance(branch, list):
                    branch = [branch]
                flat.extend(_flatten_v1_deps(branch))
        else:
            flat.append(dep)
    return flat


@_cache
def get_conda_json(package):
    """Get conda json for a package."""
    anaconda_url = f"https://api.anaconda.org/package/conda-forge/{package.name}"
    for _ in range(5):  # retries
        r = requests.get(anaconda_url)
        if r.status_code == 404:
            print(f"{package.name} not found on conda-forge")
            not_found.append(package)
            continue

        try:
            json = r.json()
        except requests.exceptions.JSONDecodeError:
            time.sleep(0.1)
        else:
            break
    else:
        raise RuntimeError(f"{package.name} failed to get JSON from conda-forge")
    return json


# The platforms we actually build installers for, and the subdirs they install from
PLATFORMS = ("linux-64", "osx-64", "osx-arm64", "win-64")
SUBDIRS = ("noarch",) + PLATFORMS


@functools.cache
def repodata_filenames(subdir):
    """Get the package filenames in a conda-forge subdir's repodata.json."""
    url = f"https://conda.anaconda.org/conda-forge/{subdir}/repodata.json.zst"
    response = requests.get(url, timeout=300)
    response.raise_for_status()
    data = compression.zstd.decompress(response.content)
    # Parsing the whole JSON (hundreds of MB) is slow, the package keys are all we need
    return set(re.findall(rb'"([^"]+\.(?:conda|tar\.bz2))":\{', data))


def platforms_in_repodata(basenames):
    """Get the platforms that conda can install a version's files on.

    Anaconda.org lists a file the moment it is uploaded, and the file can be downloaded
    soon after, but conda cannot install it until it is in the channel's repodata.json,
    which can lag by an hour or more. Some platforms' builds can also be missing
    entirely for days. Bumping to such a version makes the constructor run fail with
    PackagesNotFoundError, so we have to ask the repodata for every platform.
    """
    # One file per subdir is enough, as some builds are later removed from the repodata
    subdirs = set()
    for basename in basenames:
        subdir, filename = basename.split("/")
        if subdir in SUBDIRS and filename.encode() in repodata_filenames(subdir):
            subdirs.add(subdir)
    return set(PLATFORMS) if "noarch" in subdirs else subdirs


# Check to make sure we have all packages we need
mne_toml = tomllib.loads(get_github_file("pyproject.toml"))
mne_deps = (
    mne_toml["project"]["dependencies"]
    + mne_toml["project"]["optional-dependencies"]["full-no-qt"]
    + mne_toml["dependency-groups"]["doc"]
    + mne_toml["dependency-groups"]["test"]
)
mne_deps += [
    dep for dep in mne_toml["dependency-groups"]["test_extra"] if isinstance(dep, str)
]  # remove dict entries (like {"include-group": "test"})
# strip extras too, e.g. jupyterlite-pyodide-kernel[lock] (its deps we add by hand)
mne_dep_names = [re.split(r"[;<>=! \[]", dep)[0].replace("_", "-") for dep in mne_deps]
# Fix a few
pypi_to_conda = {
    "matplotlib": "matplotlib-base",
    "vtk": "vtk-base",
    "neo": "python-neo",
    "jupyter-client": "jupyter_client",
    "memory-profiler": "memory_profiler",
}
# ensure this is unique
mne_dep_names = sorted(set(pypi_to_conda.get(name, name) for name in mne_dep_names))
# remove a few exceptions (toml-sort not on conda-forge, don't need others)
ignores = [
    "sip",  # qt-related
]
for name in ignores:
    mne_dep_names.pop(mne_dep_names.index(name))
# add conda-forge ones
meta_str = get_github_file("recipe/recipe.yaml", repo="conda-forge/mne-feedstock")
# remove v1 template expressions
meta_str = re.sub(r"(\$\{\{.+?\}\})", "placeholder", meta_str)
mne_feedstock = yaml.safe_load(meta_str)
mne_output = mne_feedstock["outputs"][1]
mne_output_name = mne_output["package"]["name"]
assert mne_output_name == "mne", f"Need mne, got {mne_output_name=}"
feedstock_dep_names = sorted(
    re.split(r"[;<>=! ]", dep)[0]
    for dep in _flatten_v1_deps(mne_output["requirements"]["run"])
)
for dep in "placeholder __osx pyqt6 qt6-main pyside6 pyobjc-framework-cocoa".split():
    feedstock_dep_names.pop(feedstock_dep_names.index(dep))
missing = sorted(
    set(mne_dep_names).union(set(feedstock_dep_names))
    - set(pkg.name for pkg in packages)
    - set(ignores)  # the feedstock can list them even when we don't want them
)

outdated = []
not_found = []
new_mne = None
for package in packages:
    if package.version_spec is None:
        continue
    if sys.argv[1:] and package.name not in sys.argv[1:]:  # e.g. bump_mne.yml
        continue

    try:
        json = get_conda_json(package)
    except RuntimeError as exc:
        print(str(exc))
        not_found.append(package)
        continue

    # those that are not in the main channel
    # TODO We may want to make exceptions here for MNE testing versions if we need them
    candidates = {}
    for file in json["files"]:
        # Omitting versions marked as broken, dev, and those not in the main channel
        if "broken" in file["labels"]:
            continue
        if "dev" in file["labels"]:
            continue
        if "main" not in file["labels"]:
            continue
        if ".rc" in file["version"]:
            continue
        candidates.setdefault(file["version"], []).append(file["basename"])

    version = "0.0"
    needed = None
    for candidate in sorted(candidates, key=packaging.version.parse, reverse=True):
        # What we already build with is installable by definition, and a held-back
        # line is never bumped, so neither needs asking
        if candidate == package.version_spec or package.allow_outdated:
            version = candidate
            break
        # A newer version must be installable everywhere the current one is
        if needed is None:
            needed = platforms_in_repodata(candidates.get(package.version_spec, []))
        have = platforms_in_repodata(candidates[candidate])
        if have and needed <= have:
            version = candidate
            break
        print(
            f"  {package.name.ljust(LJUST)} … {candidate} not on all our platforms yet"
        )

    assert version != "0.0", f"Did not find a valid version for {package.name}"

    package.version_conda_forge = version
    del json, version

    comp = {}
    this_version = packaging.version.parse(package.version_spec)
    if (
        this_version < packaging.version.parse(package.version_conda_forge)
        and package.version_conda_forge
        and not re.match(".*[0-9.]rc[0-9].*", package.version_conda_forge)
    ):
        mismatch = f"{package.version_spec} < {package.version_conda_forge}"
        if package.allow_outdated:
            print(f"  {package.name.ljust(LJUST)} ✓ allowed  {mismatch}")
        elif package.name == "mne":  # a release, bumped by bump_mne.yml instead
            print(f"  {package.name.ljust(LJUST)} ✓ release  {mismatch}")
            new_mne = package.version_conda_forge
        else:
            print(f"* {package.name.ljust(LJUST)} ✗ OUTDATED {mismatch}")
            outdated.append(package)
    else:
        print(f"  {package.name.ljust(LJUST)} ✓")

exit_code = 0
if new_mne:  # parsed by bump_mne.yml
    print(f"\nNew mne release: {new_mne}")
if not_found:
    print(f"\n{len(not_found)} packages not found on conda-forge:\n")
    print("\n".join(f" * {package.name}" for package in not_found))
    exit_code = 1

if missing:
    print(f"\n{len(missing)} packages from MNE pyproject.toml missing from recipe:\n")
    print("\n".join(f" * {name}" for name in missing))
    print("\nPlease add to the construct.yaml recipe in the correct section(s).")
    exit_code = 1

if outdated:
    print(f"\n{len(outdated)} packages outdated:\n")
    print(
        "\n".join(
            [
                f" * {package.name} "
                f"({package.version_spec} < {package.version_conda_forge})"
                for package in outdated
            ]
        )
    )
    exit_code = exit_code or 3  # fixed below, unlike the above (or a crash, also 1)
else:
    print("\nEverything is up to date.")

if __name__ == "__main__":
    if outdated:
        print("Updating .yaml file.")
        orig_recipe = recipe  # keep a copy for comparison in testing
        for package in outdated:
            use_spec = package.version_spec.replace(".", r"\.")
            recipe = re.sub(
                # Three groups: 1: package name, 2: version spec, 3: rest of line
                f"^(  - {package.name} =)({use_spec})(.*)$",
                # Put back the first and third group, replace the second
                rf"\g<1>{package.version_conda_forge}\g<3>",
                recipe,
                flags=re.MULTILINE,
            )
        construct_yaml_path.write_text(recipe, encoding="utf-8")

    sys.exit(exit_code)
