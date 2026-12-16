"""A throwaway the composition root and addon checkouts for tests of the addons seam.

The real `machine/addons/addons.py` is copied in (found by walking up from this
file, so a worktree finds it too) and HOME, the catalogue and the repos root are
redirected into `tmp`, so no test reads or writes the owner's addon state.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from surface import addon_seam


def _real_addons_py() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "machine/addons/addons.py").is_file():
            return parent / "machine/addons/addons.py"
    raise AssertionError("no hai-os machine/addons/addons.py above this checkout")


def make_box(tmp: Path, monkeypatch) -> Path:
    """The fake root; returns it. Its `background/jobs.toml` holds one job, `core-job`."""
    root = tmp / "root"
    (root / "machine/addons").mkdir(parents=True)
    shutil.copy(_real_addons_py(), root / "machine/addons/addons.py")
    env_helper = _real_addons_py().parents[1] / "pronis_env.py"  # addons.py imports it once the root has it
    if env_helper.is_file():
        shutil.copy(env_helper, root / "machine/pronis_env.py")
    (root / "background").mkdir()
    (root / "background/jobs.toml").write_text(
        '[jobs.core-job]\nrepo = "hai-os"\nentrypoint = "x.py"\ntrigger = "idle"\n')
    (tmp / "home/.config/pronis").mkdir(parents=True)
    installed = tmp / "home/.local/share/pronis/root"
    installed.parent.mkdir(parents=True)
    installed.symlink_to(root)
    (tmp / "repos").mkdir()
    (tmp / "catalogue.toml").write_text("[addons]\n")
    monkeypatch.setenv("HOME", str(tmp / "home"))
    monkeypatch.setenv("PRONIS_ADDONS_CATALOGUE", str(tmp / "catalogue.toml"))
    monkeypatch.setenv("PRONIS_REPOS", str(tmp / "repos"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    addon_seam.clear_cache()
    return root


def add_addon(tmp: Path, aid: str, *, jobs: str | None = None, override_job: str | None = None,
              panel: bool = True, handlers: dict[str, str] | None = None, image: bool = False) -> Path:
    """An addon checkout in the catalogue; `enable` turns it on."""
    d = tmp / "repos" / aid
    (d / "cockpit").mkdir(parents=True)
    m = f'id = "{aid}"\ncore_api = 1\nname = "{aid}"\nslots = ["surface"]\ntier = "supported"\n'
    if image:  # a top-level key: it goes before any table
        (d / "shot.png").write_bytes(b"\x89PNG " + aid.encode())
        m += 'image = "shot.png"\n'
    if panel:
        for ext in ("html", "js", "css"):
            (d / f"cockpit/{aid}.{ext}").write_text(f"/* {aid} {ext} */")
        (d / "cockpit/secret.js").write_text("/* declared nowhere */")
        m += (f'[[panels]]\nid = "{aid}"\ncategory = "world"\nhtml = "cockpit/{aid}.html"\n'
              f'js = "cockpit/{aid}.js"\ncss = "cockpit/{aid}.css"\n')
    if jobs is not None:
        (d / "jobs.toml").write_text(jobs)
        m += '[jobs]\nfile = "jobs.toml"\n'
    if handlers:
        for module, source in handlers.items():
            (d / f"{module}.py").write_text(source)
        names = ", ".join(f'"{m}"' for m in handlers)
        m += f'[surface]\nhandlers = [{names}]\n'
    if override_job:
        m += f'[[overrides]]\nkind = "job"\nid = "{override_job}"\n'
    (d / "addon.toml").write_text(m)
    with open(tmp / "catalogue.toml", "a") as f:
        f.write(f'[addons.{aid}]\nrepo = "https://x/{aid}.git"\ncommit = "abc123"\n'
                f'dir = "{aid}"\ndefault = false\n')
    return d


def enable(tmp: Path, *ids: str) -> None:
    (tmp / "home/.config/pronis/addons").write_text(" ".join(ids))
    addon_seam.clear_cache()
