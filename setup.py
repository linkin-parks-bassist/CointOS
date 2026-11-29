"""Generate installed public documentation from its sole maintained tree."""
from pathlib import Path
import shutil
from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

PACKAGES = ("agent_runtime", "agent_events")
TREE = Path(__file__).resolve().parent / '.knowledge'


def leaves():
    return [path for path in TREE.rglob('*.md')
            if path.is_file() and not path.is_symlink()
            and not any(part.startswith('.') for part in path.relative_to(TREE).parts)]


class BuildPy(build_py):
    def run(self):
        super().run()
        for package in PACKAGES:
            target = Path(self.build_lib) / package / 'knowledge_tree'
            shutil.rmtree(target, ignore_errors=True)
            for source in leaves():
                destination = target / source.relative_to(TREE)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)

    def get_outputs(self, include_bytecode=True):
        outputs = list(super().get_outputs(include_bytecode))
        for package in PACKAGES:
            target = Path(self.build_lib) / package / 'knowledge_tree'
            outputs.extend(str(target / path.relative_to(TREE)) for path in leaves())
        return outputs


class Sdist(sdist):
    def make_release_tree(self, base_dir, files):
        public = {str(Path('.knowledge') / path.relative_to(TREE)) for path in leaves()}
        files = [name for name in files if not name.startswith('.knowledge/') or name in public]
        super().make_release_tree(base_dir, sorted(set(files) | public))


setup(cmdclass={'build_py': BuildPy, 'sdist': Sdist})
