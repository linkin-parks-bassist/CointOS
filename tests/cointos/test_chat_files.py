"""Focused grants and descriptor traversal for local Hub attachment path IO."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from cointos import chat_files


class ChatFiles(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        (self.work / 'sub').mkdir()
        (self.work / 'sub' / 'report.pdf').write_bytes(b'generated pdf')
        self.reads = self.root / 'reads'
        self.reads.mkdir()
        (self.reads / 'input.txt').write_text('generated read')
        self.knowledge_reads = self.root / 'knowledge-reads'
        self.knowledge_reads.mkdir()
        (self.knowledge_reads / 'note.md').write_text('generated note')
        self.writes = self.root / 'writes'
        self.writes.mkdir()
        self.outside = self.root / 'outside'
        self.outside.mkdir()
        (self.outside / 'secret.txt').write_text('generated outside')
        self.secret = self.root / 'secret'
        self.secret.mkdir()
        (self.secret / 'protected.txt').write_text('generated protected')

    def binding(self, **fields):
        return {'directory': str(self.work), 'forbidden_roots': [str(self.secret)], **fields}

    def test_default_directory_and_read_write_extra_grants(self):
        binding = self.binding(read_paths=[str(self.reads)], knowledge_read=[str(self.knowledge_reads)],
                               knowledge_write=[str(self.writes)])
        with chat_files.open_source({}, binding, 'sub/report.pdf') as source:
            self.assertEqual(source.read(), b'generated pdf')
        with chat_files.open_source({}, binding, str(self.work / 'sub' / 'report.pdf')) as source:
            self.assertEqual(source.read(), b'generated pdf')
        with chat_files.open_source({}, binding, str(self.reads / 'input.txt')) as source:
            self.assertEqual(source.read(), b'generated read')
        with chat_files.open_source({}, binding, str(self.knowledge_reads / 'note.md')) as source:
            self.assertEqual(source.read(), b'generated note')
        with self.assertRaisesRegex(ValueError, 'read grants'):
            chat_files.open_source({}, binding, str(self.outside / 'secret.txt'))
        with self.assertRaisesRegex(ValueError, 'read grants'):
            chat_files.open_source({}, binding, str(self.writes / 'missing.bin'))
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, binding, str(self.reads / 'new.bin'))
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, binding, str(self.knowledge_reads / 'new.bin'))
        with chat_files.create_destination({}, binding, str(self.writes / 'new.bin')) as out:
            out.write(b'generated write')
        self.assertEqual((self.writes / 'new.bin').read_bytes(), b'generated write')
        with chat_files.create_destination({}, binding, 'nested/out.bin') as out:
            out.write(b'generated local')
        self.assertEqual((self.work / 'nested/out.bin').read_bytes(), b'generated local')

    def test_write_paths_is_not_an_effective_grant(self):
        extra = self.root / 'write-paths-only'
        extra.mkdir()
        binding = self.binding(write_paths=[str(extra)])
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, binding, str(extra / 'new.bin'))
        self.assertFalse((extra / 'new.bin').exists())

    def test_explicit_filesystem_roots_ceiling_and_empty_list_deny(self):
        outside_work = self.root / 'other-work'
        outside_work.mkdir()
        (outside_work / 'file.txt').write_text('generated other')
        binding = self.binding(filesystem_roots=[str(self.work)], read_paths=[str(self.reads)])
        with chat_files.open_source({}, binding, str(self.reads / 'input.txt')) as source:
            self.assertEqual(source.read(), b'generated read')
        with self.assertRaisesRegex(ValueError, 'read grants'):
            chat_files.open_source({}, binding, str(outside_work / 'file.txt'))
        denied = self.binding(filesystem_roots=[])
        with self.assertRaisesRegex(ValueError, 'read grants'):
            chat_files.open_source({}, denied, str(self.work / 'sub' / 'report.pdf'))
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, denied, str(self.work / 'new.bin'))
        read_only = self.binding(filesystem_roots=[], read_paths=[str(self.reads)])
        with chat_files.open_source({}, read_only, str(self.reads / 'input.txt')) as source:
            self.assertEqual(source.read(), b'generated read')
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, read_only, str(self.reads / 'new.bin'))

    def test_forbidden_roots_deny_even_inside_an_allowed_root(self):
        binding = self.binding(filesystem_roots=[str(self.root)],
                               forbidden_roots=[str(self.secret)])
        with self.assertRaisesRegex(ValueError, 'protected root'):
            chat_files.open_source({}, binding, str(self.secret / 'protected.txt'))
        with self.assertRaisesRegex(ValueError, 'protected root'):
            chat_files.create_destination({}, binding, str(self.secret / 'new.bin'))
        sibling = self.root / 'secret2'
        sibling.mkdir()
        (sibling / 'ok.txt').write_text('generated sibling')
        with chat_files.open_source({}, binding, str(sibling / 'ok.txt')) as source:
            self.assertEqual(source.read(), b'generated sibling')

    def test_symlink_paths_and_ancestor_swaps_are_refused(self):
        inside = self.work / 'inside'
        inside.mkdir()
        (inside / 'target.txt').write_text('generated inside')
        (self.work / 'link-dir').symlink_to(inside, target_is_directory=True)
        (self.work / 'link-file').symlink_to(inside / 'target.txt')
        (self.work / 'escape-dir').symlink_to(self.outside, target_is_directory=True)
        (self.work / 'escape-file').symlink_to(self.outside / 'secret.txt')
        binding = self.binding(filesystem_roots=[str(self.work)])
        for path in ('link-dir/target.txt', 'link-file'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                chat_files.open_source({}, binding, path)
        for path in (str(self.work / 'escape-dir' / 'secret.txt'), str(self.work / 'escape-file')):
            with self.subTest(path=path), self.assertRaises(ValueError):
                chat_files.open_source({}, binding, path)
        with self.assertRaises(ValueError):
            chat_files.create_destination({}, binding, str(self.work / 'escape-dir' / 'new.bin'))
        (self.work / 'existing.txt').write_text('generated existing')
        (self.work / 'dest-link').symlink_to(self.work / 'existing.txt')
        with self.assertRaises(FileExistsError):
            chat_files.create_destination({}, binding, str(self.work / 'dest-link'))

        swap = self.work / 'swap'
        swap.mkdir()
        (swap / 'report.txt').write_text('generated swappable')
        original = chat_files._locate

        def locate_then_swap(caller, path, access):
            result = original(caller, path, access)
            swap.rename(self.work / 'moved-swap')
            (self.work / 'swap').symlink_to(self.outside, target_is_directory=True)
            return result

        with mock.patch.object(chat_files, '_locate', side_effect=locate_then_swap):
            with self.assertRaises(ValueError):
                chat_files.open_source({}, binding, 'swap/report.txt')

    def test_exclusive_creation_preserves_existing_and_creates_parents_safely(self):
        binding = self.binding(filesystem_roots=[str(self.work)])
        with chat_files.create_destination({}, binding, 'a/b/out.bin') as out:
            out.write(b'first')
        self.assertEqual((self.work / 'a/b/out.bin').read_bytes(), b'first')
        with self.assertRaises(FileExistsError):
            chat_files.create_destination({}, binding, 'a/b/out.bin')
        self.assertEqual((self.work / 'a/b/out.bin').read_bytes(), b'first')
        (self.work / 'existing-dir').mkdir()
        with self.assertRaises(FileExistsError):
            chat_files.create_destination({}, binding, 'existing-dir')
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, binding, str(self.outside / 'new-dir/out.bin'))
        self.assertFalse((self.outside / 'new-dir').exists())

    def test_sources_must_be_regular_and_inputs_are_validated(self):
        binding = self.binding(filesystem_roots=[str(self.work)])
        with self.assertRaisesRegex(ValueError, 'regular file'):
            chat_files.open_source({}, binding, str(self.work / 'sub'))
        fifo = self.work / 'pipe'
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            chat_files.open_source({}, binding, str(fifo))
        with self.assertRaises(FileNotFoundError):
            chat_files.open_source({}, binding, str(self.work / 'missing.txt'))
        without_directory = {'filesystem_roots': [str(self.work)], 'forbidden_roots': []}
        with self.assertRaisesRegex(ValueError, 'station directory'):
            chat_files.open_source({}, without_directory, 'relative-without-directory')
        with self.assertRaisesRegex(ValueError, 'station directory'):
            chat_files.open_source({}, {'forbidden_roots': [str(self.secret)]}, 'relative.txt')
        with self.assertRaises(ValueError):
            chat_files.open_source({}, binding, str(self.work / 'bad\x00name'))
        with self.assertRaises(ValueError):
            chat_files.open_source({}, None, str(self.work / 'sub/report.pdf'))
        with self.assertRaises(ValueError):
            chat_files.open_source({}, {**binding, 'filesystem_roots': str(self.work)},
                                   str(self.work / 'sub/report.pdf'))

    def test_sandbox_is_confined_to_its_workspace(self):
        workspace = self.root / 'sandbox-workspace'
        workspace.mkdir()
        (workspace / 'plot.png').write_bytes(b'generated sandbox file')
        outside_work = self.root / 'outside-work'
        outside_work.mkdir()
        (outside_work / 'host.txt').write_text('generated host file')
        binding = {
            'directory': str(outside_work),
            'filesystem_roots': [str(self.root)],
            'read_paths': [str(self.reads)],
            'knowledge_write': [str(self.writes)],
            'sandbox': {'mode': 'bwrap-airgap', 'workspace': str(workspace)},
            'forbidden_roots': [],
        }
        with chat_files.open_source({}, binding, '/workspace/plot.png') as source:
            self.assertEqual(source.read(), b'generated sandbox file')
        with chat_files.open_source({}, binding, 'plot.png') as source:
            self.assertEqual(source.read(), b'generated sandbox file')
        with chat_files.create_destination({}, binding, '/workspace/saved.bin') as out:
            out.write(b'generated save')
        self.assertEqual((workspace / 'saved.bin').read_bytes(), b'generated save')
        for path in (str(outside_work / 'host.txt'), str(self.reads / 'input.txt'),
                     '/workspace/../outside-work/host.txt'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'read grants'):
                chat_files.open_source({}, binding, path)
        with self.assertRaisesRegex(ValueError, 'write grants'):
            chat_files.create_destination({}, binding, str(self.writes / 'new.bin'))

        binding['sandbox']['readonly_workspace'] = True
        with self.assertRaisesRegex(ValueError, 'read-only'):
            chat_files.create_destination({}, binding, '/workspace/denied')

    def test_remote_paths_never_resolve_on_controller(self):
        remote = {'config': {'scheduler_url': 'https://other.invalid'}}
        with self.assertRaisesRegex(ValueError, 'remote station'):
            chat_files.open_source(remote, self.binding(), 'sub/report.pdf')
        with self.assertRaisesRegex(ValueError, 'remote station'):
            chat_files.create_destination(remote, self.binding(), 'new.bin')

    def test_returned_files_close_with_context(self):
        binding = self.binding(filesystem_roots=[str(self.work)])
        with chat_files.open_source({}, binding, 'sub/report.pdf') as source:
            self.assertFalse(source.closed)
            self.assertEqual(source.read(1), b'g')
        self.assertTrue(source.closed)
        with chat_files.create_destination({}, binding, 'closed.bin') as out:
            self.assertFalse(out.closed)
            out.write(b'data')
        self.assertTrue(out.closed)
        self.assertEqual((self.work / 'closed.bin').read_bytes(), b'data')


if __name__ == '__main__':
    unittest.main()
