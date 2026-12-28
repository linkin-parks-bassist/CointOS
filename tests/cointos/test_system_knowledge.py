"""Generated wheel/install checks for the public documentation asset boundary."""
import pytest
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from cointos import system_knowledge

PACKAGE = "cointos"


class SystemKnowledge(unittest.TestCase):
    def test_checkout_uses_the_canonical_tree(self):
        self.assertEqual(system_knowledge.root(), Path(__file__).resolve().parents[2] / '.knowledge')

    def test_startup_orientation_carries_restart_coordination_rule(self):
        tree = Path(__file__).resolve().parents[2] / '.knowledge'
        owner = 'how/to/deploy/or/restart/cointos/services/without/interrupting/in-flight/turns.md'
        self.assertIn(f'![[{owner}]]', (tree / 'where/am/i.md').read_text())
        rule = (tree / owner).read_text()
        self.assertIn('systemctl --user', rule)
        self.assertIn('cointos maintenance begin', rule)
        self.assertIn('inference.model_reloaded', rule)

    def test_installed_package_rejects_unrelated_adjacent_tree(self):
        with tempfile.TemporaryDirectory(prefix='generated-doc-root-') as temporary:
            installed = Path(temporary) / 'site-packages'; package = installed / PACKAGE
            package.mkdir(parents=True)
            resolver = package / 'system_knowledge.py'
            shutil.copyfile(Path(system_knowledge.__file__), resolver)
            private = installed / '.knowledge/where/am/i.md'
            private.parent.mkdir(parents=True); private.write_text('Generated unrelated private tree.')
            spec = importlib.util.spec_from_file_location('generated_doc_resolver', resolver)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            self.assertEqual(module.root(), package / 'knowledge_tree')
            (installed / 'pyproject.toml').write_text('[project]\nname = "unrelated"\n')
            self.assertEqual(module.root(), package / 'knowledge_tree')
            (installed / 'pyproject.toml').write_text('[project]\nname = "' + PACKAGE.replace('_', '-') + '"\n')
            self.assertEqual(module.root(), installed / '.knowledge')
            shutil.rmtree(installed / '.knowledge')
            outside = Path(temporary) / 'outside'; (outside / 'where/am').mkdir(parents=True)
            (outside / 'where/am/i.md').write_text('Generated external tree.')
            (installed / '.knowledge').symlink_to(outside, target_is_directory=True)
            self.assertEqual(module.root(), package / 'knowledge_tree')

    @pytest.mark.slow
    def test_wheel_installs_current_public_tree_and_removes_stale_generated_leaves(self):
        repo = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(prefix='generated-system-docs-') as temporary:
            root = Path(temporary); source = root / 'source'; source.mkdir()
            for name in ('pyproject.toml', 'setup.py'):
                shutil.copyfile(repo / name, source / name)
            for pkg in ('cointos_scheduler', 'cointos'):
                shutil.copytree(repo / pkg, source / pkg, ignore=shutil.ignore_patterns('__pycache__', 'knowledge_tree'))
            for path in (repo / '.knowledge').rglob('*.md'):
                relative = path.relative_to(repo / '.knowledge')
                if path.is_symlink() or any(part.startswith('.') for part in relative.parts):
                    continue
                destination = source / '.knowledge' / relative
                destination.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(path, destination)
            tree = source / '.knowledge'
            stale = tree / 'what/is/generated/stale.md'; stale.parent.mkdir(parents=True); stale.write_text('Old generated leaf.')
            hidden = tree / '.git/secret.md'; hidden.parent.mkdir(); hidden.write_text('Excluded metadata.')
            (tree / 'script.py').write_text('raise Exception("Never package scripts")')
            private = root / 'private.md'; private.write_text('Excluded external symlink target.')
            (tree / 'external.md').symlink_to(private)
            def run(*arguments, cwd=source, env=None):
                result = subprocess.run([sys.executable, *arguments], cwd=cwd, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout
            for iteration in range(2):
                if iteration:
                    stale.unlink()
                    fresh = tree / 'what/is/generated/fresh.md'; fresh.write_text('Current generated leaf.')
                wheels = root / ('wheels' + str(iteration))
                run('-m', 'pip', 'wheel', str(source), '--no-deps', '--wheel-dir', str(wheels))
            wheel = next(wheels.glob('*.whl')); installed = root / 'installed'
            run('-m', 'pip', 'install', '--no-deps', '--target', str(installed), str(wheel))
            script = "import hashlib,json; from " + PACKAGE + ".system_knowledge import root; p=root(); print(json.dumps({'root':str(p),'leaves':{str(f.relative_to(p)):hashlib.sha256(f.read_bytes()).hexdigest() for f in p.rglob('*') if f.is_file()}}))"
            env = {**os.environ, 'PYTHONPATH': str(installed)}
            result = json.loads(run('-c', script, cwd=root, env=env))
            expected = {str(path.relative_to(tree)): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in tree.rglob('*.md') if not path.is_symlink()
                        and not any(part.startswith('.') for part in path.relative_to(tree).parts)}
            self.assertEqual(Path(result['root']), installed / PACKAGE / 'knowledge_tree')
            self.assertEqual(result['leaves'], expected)
