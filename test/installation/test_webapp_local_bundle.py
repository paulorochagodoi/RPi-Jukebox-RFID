import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / 'installation/webapp_local_bundle.py'
COMMIT = 'a' * 40


def run_tool(*args, env=None):
    return subprocess.run(['python3', str(TOOL), *map(str, args)], text=True, capture_output=True, env=env)


def make_bundle(path, commit=COMMIT, entries=None, bad_file_hash=False):
    content = b'<html>fixture</html>'
    checksum = hashlib.sha256(content).hexdigest()
    manifest = json.dumps({'format': 1, 'commit': commit,
                           'files': {'index.html': '0' * 64 if bad_file_hash else checksum}}).encode()
    with tarfile.open(path, 'w:gz') as archive:
        for name, value in [('manifest.json', manifest), ('build/index.html', content)] + (entries or []):
            info = tarfile.TarInfo(name)
            info.size = len(value)
            archive.addfile(info, io.BytesIO(value))
    Path(str(path) + '.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest() + '\n')


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / 'bundle.tar.gz'
        self.destination = self.root / 'target/build'

    def install(self, commit=COMMIT):
        return run_tool('install', '--bundle', self.bundle, '--destination', self.destination, '--commit', commit)

    def test_valid_bundle(self):
        make_bundle(self.bundle)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual((self.destination / 'index.html').read_text(), '<html>fixture</html>')

    def test_rejects_mismatch_missing_corrupt_and_unsafe(self):
        cases = ('commit', 'checksum', 'missing', 'invalid', 'file_hash', 'traversal', 'duplicate')
        for case in cases:
            with self.subTest(case=case):
                if case != 'missing':
                    extra = [('../escape', b'escape')] if case == 'traversal' else []
                    if case == 'duplicate':
                        extra = [('build/index.html', b'duplicate')]
                    make_bundle(self.bundle, commit='b' * 40 if case == 'commit' else COMMIT,
                                entries=extra, bad_file_hash=case == 'file_hash')
                    if case == 'checksum':
                        Path(str(self.bundle) + '.sha256').write_text('0' * 64)
                    if case == 'invalid':
                        self.bundle.write_bytes(b'not a tarball')
                        Path(str(self.bundle) + '.sha256').write_text(hashlib.sha256(self.bundle.read_bytes()).hexdigest())
                result = self.install()
                self.assertNotEqual(result.returncode, 0, case)
                self.assertFalse(self.destination.exists(), case)
                self.assertFalse((self.root / 'escape').exists())
                self.bundle.unlink(missing_ok=True)
                Path(str(self.bundle) + '.sha256').unlink(missing_ok=True)

    def test_existing_build_is_preserved(self):
        make_bundle(self.bundle)
        self.destination.mkdir(parents=True)
        (self.destination / 'old').write_text('keep')
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual((self.destination / 'old').read_text(), 'keep')

    def test_destination_symlink_is_rejected(self):
        make_bundle(self.bundle)
        self.destination.parent.mkdir(parents=True)
        self.destination.symlink_to(self.root / 'outside', target_is_directory=True)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse((self.root / 'outside').exists())

    def test_archive_symlink_is_rejected(self):
        with tarfile.open(self.bundle, 'w:gz') as archive:
            manifest = json.dumps({'format': 1, 'commit': COMMIT, 'files': {'index.html': '0' * 64}}).encode()
            for name, data in [('manifest.json', manifest), ('build/index.html', b'fixture')]:
                file_info = tarfile.TarInfo(name)
                file_info.size = len(data)
                archive.addfile(file_info, io.BytesIO(data))
            info = tarfile.TarInfo('build/link')
            info.type = tarfile.SYMTYPE
            info.linkname = '../../escape'
            archive.addfile(info)
        Path(str(self.bundle) + '.sha256').write_text(hashlib.sha256(self.bundle.read_bytes()).hexdigest())
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(self.destination.exists())

    def test_producer_clean_checkout_and_moved_branch(self):
        source = self.root / 'repo'
        (source / 'src/webapp').mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(source)], check=True)
        subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Fixture'], check=True)
        subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'fixture@example.invalid'], check=True)
        (source / '.gitignore').write_text('src/webapp/build/\n')
        (source / 'src/webapp/package-lock.json').write_text('{}')
        subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'first'], check=True)
        chosen = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        bindir = self.root / 'bin'
        bindir.mkdir()
        for name, text in [('node', '#!/bin/sh\necho v22.12.0\n'),
                           ('npm', '#!/bin/sh\nmkdir -p build\necho built > build/index.html\n')]:
            file = bindir / name
            file.write_text(text)
            file.chmod(0o755)
        env = dict(os.environ, PATH=f'{bindir}:{os.environ["PATH"]}')
        result = run_tool('create', '--source', source, '--output', self.bundle, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        (source / 'new').write_text('next')
        subprocess.run(['git', '-C', str(source), 'add', 'new'], check=True)
        subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'next'], check=True)
        moved = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        self.assertNotEqual(self.install(moved).returncode, 0)
        self.assertEqual(self.install(chosen).returncode, 0)
        (source / 'dirty').write_text('untracked')
        dirty = run_tool('create', '--source', source, '--output', self.root / 'dirty.tar.gz', env=env)
        self.assertNotEqual(dirty.returncode, 0)
        self.assertIn('clean', dirty.stderr)

    def test_setup_selection_has_no_release_fallback(self):
        source = self.root / 'repo'
        (source / 'installation').mkdir(parents=True)
        (source / 'src/webapp').mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(source)], check=True)
        subprocess.run(['git', '-C', str(source), 'config', 'user.name', 'Fixture'], check=True)
        subprocess.run(['git', '-C', str(source), 'config', 'user.email', 'fixture@example.invalid'], check=True)
        (source / 'installation/webapp_local_bundle.py').write_bytes(TOOL.read_bytes())
        subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(source), 'commit', '-qm', 'fixture'], check=True)
        commit = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        script = '''source "$1/installation/routines/setup_jukebox_webapp.sh"
INSTALLATION_PATH="$2"; WEBAPP_LOCAL_BUNDLE="$3"; ENABLE_WEBAPP_PROD_DOWNLOAD=true
exit_on_error() { echo "$*" >&2; exit 1; }
_jukebox_webapp_download() { echo FALLBACK; return 0; }
_jukebox_webapp_register_as_system_service_with_nginx() { :; }
_jukebox_webapp_check() { :; }
_run_setup_jukebox_webapp
'''
        make_bundle(self.bundle, commit=commit)
        command = ['bash', '-c', script, 'bash', str(ROOT), str(source), str(self.bundle)]
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('FALLBACK', result.stdout)
        (source / 'src/webapp/build/index.html').unlink()
        (source / 'src/webapp/build').rmdir()
        self.bundle.unlink()
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('FALLBACK', result.stdout)
        self.assertIn('Local Web App bundle failed validation', result.stderr)
        command[-1] = ''
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('FALLBACK', result.stdout)


if __name__ == '__main__':
    unittest.main()
