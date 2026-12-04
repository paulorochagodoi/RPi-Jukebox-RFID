import contextlib
import importlib
import io
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'src/jukebox/components/rfid/hardware/rdm6300_serial/setup.inc.sh'


class SetupScriptTests(unittest.TestCase):
    def run_setup(self, version, fail_command='', config_exists=True):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reader = root / 'src/jukebox/components/rfid/hardware/rdm6300_serial'
            reader.mkdir(parents=True)
            config = root / 'config.txt'
            script = SOURCE.read_text().replace('/boot/config.txt', str(config))
            (reader / 'setup.inc.sh').write_text(script)
            helpers = root / 'installation/includes'
            helpers.mkdir(parents=True)
            helper_source = (ROOT / 'installation/includes/02_helpers.sh').read_text()
            (helpers / '02_helpers.sh').write_text(
                helper_source + '\n'
                + '_get_debian_version_number() { echo "$DEBIAN_VERSION"; }\n'
                + '_get_boot_file_path() { echo "$CONFIG_PATH"; }\n'
            )
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            sudo = bin_dir / 'sudo'
            sudo.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$COMMAND_LOG"\n'
                            '[[ "$*" != *"$FAIL_COMMAND"* || -z "$FAIL_COMMAND" ]] || exit 42\n')
            sudo.chmod(0o755)
            log = root / 'commands'
            if config_exists:
                config.write_text('')
            env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}', DEBIAN_VERSION=version,
                       CONFIG_PATH=str(config), COMMAND_LOG=str(log), FAIL_COMMAND=fail_command)
            result = subprocess.run(['bash', './setup.inc.sh'], cwd=reader, env=env, text=True, capture_output=True)
            commands = log.read_text().splitlines() if log.exists() else []
            return result, commands, str(config)

    def test_modern_success_and_config_path(self):
        for version in ('12', '13'):
            with self.subTest(version=version):
                result, commands, config = self.run_setup(version)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(commands, ['raspi-config nonint do_serial_cons 1',
                                            'raspi-config nonint do_serial_hw 0',
                                            f'raspi-config nonint set_config_var enable_uart 1 {config}'])
                self.assertIn('REBOOT', result.stdout)

    def test_legacy_success(self):
        result, commands, config = self.run_setup('11')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands, ['raspi-config nonint do_serial 2',
                                    f'raspi-config nonint set_config_var enable_uart 1 {config}'])
        self.assertIn('REBOOT', result.stdout)

    def test_each_failure_stops_before_reboot(self):
        for version, command in [('12', 'do_serial_cons'), ('12', 'do_serial_hw'),
                                 ('12', 'set_config_var'), ('11', 'do_serial'),
                                 ('11', 'set_config_var')]:
            with self.subTest(version=version, command=command):
                result, commands, _ = self.run_setup(version, command)
                self.assertEqual(result.returncode, 42)
                self.assertIn(command, commands[-1])
                self.assertNotIn('REBOOT', result.stdout)

    def test_invalid_versions_and_missing_config_stop_before_sudo(self):
        for version in ('', 'unknown', '-1', '0', '12.1', '999999999999999999999'):
            with self.subTest(version=version):
                result, commands, _ = self.run_setup(version)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(commands, [])
                self.assertNotIn('REBOOT', result.stdout)
        for version in ('11', '12', '13'):
            with self.subTest(missing_config_for=version):
                result, commands, _ = self.run_setup(version, config_exists=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(commands, [])
                self.assertIn('Boot configuration not found', result.stderr)
                self.assertNotIn('REBOOT', result.stdout)

    def test_real_helper_selects_modern_boot_path(self):
        helper = ROOT / 'installation/includes/02_helpers.sh'
        result = subprocess.run(['bash', '-c', 'source "$1"; get_boot_config_path', 'bash', str(helper)],
                                check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), '/boot/firmware/config.txt')


class ConfiguratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Configuration persistence and host checks are substituted, not the configurator itself.
        path_patch = mock.patch.object(sys, 'path', [str(ROOT / 'src/jukebox'), *sys.path])
        path_patch.start()
        cls.addClassCleanup(path_patch.stop)
        import jukebox
        import jukebox.plugs
        import components.hostif
        import components.rfid
        cls.config_stub = types.ModuleType('jukebox.cfghandler')
        cls.host_stub = types.ModuleType('components.hostif.linux')
        cls.host_stub.is_any_jukebox_service_active = lambda: False
        with mock.patch.dict(sys.modules, {'jukebox.cfghandler': cls.config_stub,
                                          'components.hostif.linux': cls.host_stub}), \
             mock.patch.object(jukebox, 'cfghandler', cls.config_stub, create=True), \
             mock.patch.object(components.hostif, 'linux', cls.host_stub, create=True), \
             mock.patch.object(components.rfid, 'configure', None, create=True), \
             mock.patch.object(jukebox.plugs, 'ALLOW_DIRECT_IMPORTS', jukebox.plugs.ALLOW_DIRECT_IMPORTS), \
             mock.patch.object(logging.getLogger(), 'handlers', logging.getLogger().handlers[:]), \
             mock.patch.object(logging.getLogger(), 'level', logging.getLogger().level):
            cls.configure = importlib.import_module('components.rfid.configure')
            cls.register = importlib.import_module('run_register_rfid_reader')

    def test_setup_failure_aborts_registration_and_preserves_file(self):
        for mode in ('a', 'q'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / 'rfid.yaml'
                target.write_text('existing configuration\n')
                output = io.StringIO()
                with mock.patch.object(sys, 'argv', ['register', '-d', mode, '-f', '-c', str(target)]), \
                     mock.patch.object(self.configure.pyil, 'input_int', return_value=2), \
                     mock.patch.object(self.configure.pyil, 'input_yesno', return_value=True), \
                     mock.patch.object(self.configure.subprocess, 'run') as run, \
                     mock.patch.object(self.configure, 'reader_load_module') as load, \
                     mock.patch.object(self.configure, 'write_config') as write, \
                     contextlib.redirect_stdout(output):
                    def run_command(*args, **kwargs):
                        if args[0] == './setup.inc.sh':
                            raise subprocess.CalledProcessError(42, args[0])
                        return subprocess.CompletedProcess(args[0], 0)
                    run.side_effect = run_command
                    with self.assertRaisesRegex(RuntimeError, "rdm6300_serial.*42"):
                        self.register.main()
                load.assert_not_called()
                write.assert_not_called()
                self.assertEqual(target.read_text(), 'existing configuration\n')
                self.assertNotIn('Executing shell support commands  ... done!', output.getvalue())

    def test_success_and_interactive_decline(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = Path(tmp) / 'reader'
            reader.mkdir()
            (reader / 'setup.inc.sh').touch()
            for mode, consent, expected in [('auto', True, 1), ('query', True, 1), ('query', False, 0)]:
                with self.subTest(mode=mode, consent=consent), \
                     mock.patch.object(self.configure.pyil, 'input_yesno', return_value=consent), \
                     mock.patch.object(self.configure.subprocess, 'run') as run:
                    self.configure.reader_install_dependencies(str(reader), mode)
                    self.assertEqual(run.call_count, expected)
                    if expected:
                        self.assertTrue(run.call_args.kwargs['check'])

    def test_generic_nfcpy_nonzero_setup_is_reported(self):
        reader = ROOT / 'src/jukebox/components/rfid/hardware/generic_nfcpy'
        output = io.StringIO()

        def run_command(*args, **kwargs):
            if args[0] == './setup.inc.sh':
                raise subprocess.CalledProcessError(7, args[0])
            return subprocess.CompletedProcess(args[0], 0)

        with mock.patch.object(self.configure.subprocess, 'run', side_effect=run_command), \
             contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, 'generic_nfcpy.*7'):
                self.configure.reader_install_dependencies(str(reader), 'auto')
        self.assertNotIn('Executing shell support commands  ... done!', output.getvalue())

    def test_no_install_and_reader_without_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = Path(tmp) / 'reader'
            reader.mkdir()
            with mock.patch.object(self.configure.subprocess, 'run') as run:
                self.configure.reader_install_dependencies(str(reader), 'auto')
                (reader / 'setup.inc.sh').touch()
                (reader / 'requirements.txt').touch()
                self.configure.reader_install_dependencies(str(reader), 'no')
                run.assert_not_called()

    def test_registration_without_setup_or_install(self):
        reader_module = types.SimpleNamespace(__name__='generic_usb', __file__='generic_usb.py', ReaderClass=object)
        for mode in ('a', 'n'):
            with self.subTest(mode=mode), \
                 mock.patch.object(sys, 'argv', ['register', '-d', mode]), \
                 mock.patch.object(self.configure.pyil, 'input_int', return_value=1), \
                 mock.patch.object(self.configure.pyil, 'input_yesno', return_value=False), \
                 mock.patch.object(self.configure, 'reader_load_module', return_value=reader_module), \
                 mock.patch.object(self.configure, 'write_config') as write, \
                 mock.patch.object(self.configure.subprocess, 'run') as run, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.register.main()
                run.assert_not_called()
                self.assertEqual(write.call_args.args[1]['rfid']['readers']['read_00']['module'], 'generic_usb')


if __name__ == '__main__':
    unittest.main()
