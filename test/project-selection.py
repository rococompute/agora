"""Exercise registry selection through the real CLI with an isolated user home."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

cli = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "agora"
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    home, project, other = (root / name for name in ("home", "project one", "other"))
    child = project / "nested"
    for path in (child, other, home):
        path.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGORA_")}
    env.update(HOME=str(home), AGORA_RUNTIME_HOME=str(root / "runtimes"))

    def init(cwd, *args, **settings):
        subprocess.run([cli, *args, "init"], cwd=cwd, env=env | settings, check=True)

    init(other)
    assert (home / ".agora/irmin").is_dir() and not (other / ".agora").exists()
    init(other, "--project", project, AGORA_HOME=str(root / "ignored"))
    init(child)
    assert (project / ".agora/irmin").is_dir() and not (child / ".agora").exists()
    assert not (root / "ignored").exists()
    init(other, AGORA_HOME=str(root / "exact"), AGORA_PROJECT=str(other))
    assert (root / "exact/irmin").is_dir() and not (other / ".agora").exists()
    init(child, AGORA_PROJECT=str(other))
    assert (other / ".agora/irmin").is_dir()
