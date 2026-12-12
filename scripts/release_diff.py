"""Check the complete working change without touching the developer's index."""
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def check_diff(root):
    with TemporaryDirectory(prefix='empire-diff-') as temporary:
        env = {**os.environ, 'GIT_INDEX_FILE': str(Path(temporary) / 'index')}
        git = ['git', '-C', str(root), '-c', 'core.whitespace=cr-at-eol', '-c', 'core.safecrlf=false']
        subprocess.run([*git, 'read-tree', 'HEAD'], env=env, check=True)
        subprocess.run([*git, 'add', '--intent-to-add', '--', '.'], env=env, check=True)
        subprocess.run([*git, 'diff', '--check', 'HEAD', '--'], env=env, check=True)


if __name__ == '__main__':
    check_diff(Path(__file__).resolve().parents[1])
