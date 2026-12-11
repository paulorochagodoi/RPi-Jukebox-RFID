import importlib.util
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


SOURCE = Path(__file__).resolve().parents[2] / 'src/jukebox/components/mqtt/home_assistant.py'
spec = importlib.util.spec_from_file_location('home_assistant', SOURCE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class HomeAssistantTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.publish.return_value = SimpleNamespace(rc=module.MQTT_ERR_SUCCESS)
        self.library = Mock(return_value=SimpleNamespace(list_entries=lambda _: [
            {'relpath': 'Álbum', 'type': 'directory'}, {'relpath': 'song.mp3', 'type': 'audio'}]))
        self.calls = Mock(side_effect=self.result)
        self.ha = module.HomeAssistant(self.client, 'house/box', 'box-1', self.calls, self.library)

    @staticmethod
    def result(package, plugin, method=None, **kwargs):
        if package == 'player' and method == 'playerstatus':
            return {'state': 'play', 'title': 'Song', 'album': 'Album'}
        if package == 'volume' and method == 'get_volume':
            return 40
        if package == 'volume' and method == 'get_mute':
            return False

    def test_discovery_and_reconnect(self):
        self.ha.connected()
        calls = self.client.publish.call_args_list
        discoveries = [call for call in calls if call.args[0].startswith('homeassistant/')]
        self.assertEqual(len(discoveries), 14)
        self.assertTrue(all(call.kwargs['retain'] and call.kwargs['qos'] == 1 for call in discoveries))
        folder = next(call for call in discoveries if '/select/' in call.args[0])
        self.assertEqual(json.loads(folder.args[1])['options'], ['Álbum'])
        self.assertEqual(json.loads(discoveries[0].args[1])['availability'][0]['payload_available'], '"online"')
        self.ha.connected()
        before = sum(call.args[0] == 'house/box/ha/volume' for call in self.client.publish.call_args_list)
        self.assertEqual(len([call for call in self.client.publish.call_args_list
                              if call.args[0].startswith('homeassistant/')]), 28)
        self.ha.connected()
        after = sum(call.args[0] == 'house/box/ha/volume' for call in self.client.publish.call_args_list)
        self.assertEqual(after, before + 1)

    def test_initial_volume_retried_when_plugin_not_registered_yet(self):
        attempts = {'volume': 0}

        def late_volume(package, plugin, method=None, **kwargs):
            if package == 'volume':
                attempts['volume'] += 1
                if attempts['volume'] <= 2:
                    raise NameError("Plugin object 'ctrl' not registered in package 'volume'")
            return self.result(package, plugin, method, **kwargs)

        ha = module.HomeAssistant(self.client, 'house/box', 'box-1', Mock(side_effect=late_volume), self.library)
        ha.initial_retry_delay = 0.01
        ha.initial_state()
        deadline = time.time() + 3
        while time.time() < deadline and not any(
                call.args[0] == 'house/box/ha/volume' for call in self.client.publish.call_args_list):
            time.sleep(0.01)
        topics = [call.args[0] for call in self.client.publish.call_args_list]
        self.assertIn('house/box/ha/volume', topics)
        self.assertIn('house/box/ha/mute', topics)

    def test_initial_state_gives_up_after_retries(self):
        ha = module.HomeAssistant(self.client, 'house/box', 'box-1',
                                  Mock(side_effect=NameError('not registered')), self.library)
        ha.initial_retry_delay = 0.01
        ha.initial_state(retries=2)
        time.sleep(0.3)
        self.assertEqual(ha.call.call_count, 9)
        self.assertFalse(ha._initial_retry.is_alive())

    def test_initial_state_without_failure_does_not_retry(self):
        self.ha.initial_state()
        self.assertIsNone(self.ha._initial_retry)

    def test_commands_and_folder_validation(self):
        self.ha.refresh_folders()
        self.ha.command('folder', 'Álbum')
        self.calls.assert_called_with('player', 'ctrl', 'play_folder', kwargs={'folder': 'Álbum', 'recursive': True})
        with self.assertRaises(ValueError):
            self.ha.command('folder', '../outside')
        self.library.return_value = SimpleNamespace(list_entries=lambda _: [])
        with self.assertRaises(ValueError):
            self.ha.command('folder', 'Álbum')
        self.ha.command('volume', '25.0')
        self.calls.assert_called_with('volume', 'ctrl', 'set_volume', kwargs={'volume': 25})
        self.ha.command('volume_up', 'PRESS')
        self.calls.assert_called_with('volume', 'ctrl', 'change_volume', kwargs={'step': 5})
        self.ha.command('mute', 'ON')
        self.calls.assert_called_with('volume', 'ctrl', 'mute', kwargs={'mute': True})
        with self.assertRaises(ValueError):
            self.ha.command('volume', '101')

    def test_player_and_volume_events(self):
        self.ha.player_state({'state': 'pause', 'title': 'X'})
        self.ha.volume_state({'volume': 12, 'mute': True})
        publications = {call.args[0]: json.loads(call.args[1]) for call in self.client.publish.call_args_list}
        self.assertEqual(publications['house/box/ha/state'], 'pause')
        self.assertEqual(publications['house/box/ha/title'], 'X')
        self.assertEqual(publications['house/box/ha/volume'], 12)
        self.assertIs(publications['house/box/ha/mute'], True)

    def test_reject_extreme_and_invalid_volume_without_rpc(self):
        script = '''import importlib.util, sys
spec = importlib.util.spec_from_file_location('ha', sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
ha = mod.HomeAssistant(None, 'box', 'box', None, None)
try:
    ha.command('volume', sys.argv[2])
except ValueError:
    sys.exit(0)
sys.exit(1)
'''
        for payload in ('1e999999999', '1e5000000', 'nan', '-1', '101', 'abc', '9' * 100, '١', '1 0', '1.2'):
            with self.subTest(payload=payload):
                result = subprocess.run([sys.executable, '-c', script, str(SOURCE), payload], timeout=3)
                self.assertEqual(result.returncode, 0)

    def test_folder_whitelist_and_limit(self):
        entries = [{'relpath': f'folder-{index:03d}', 'type': 'directory'} for index in range(101)]
        self.library.return_value = SimpleNamespace(list_entries=lambda _: entries)
        self.ha.refresh_folders()
        self.assertEqual(len(self.ha.folders), 100)
        self.ha.command('folder', 'folder-099')
        with self.assertRaises(ValueError):
            self.ha.command('folder', 'folder-100')

    def test_folder_control_characters_are_not_advertised(self):
        entries = [{'relpath': name, 'type': 'directory'} for name in ('safe', 'bad\nname', 'bad\x7fname', 'bad\x85')]
        self.library.return_value = SimpleNamespace(list_entries=lambda _: entries)
        self.ha.refresh_folders()
        self.assertEqual(self.ha.folders, ['safe'])

    def test_command_payload_validation(self):
        for command in ('play', 'pause', 'next', 'previous', 'volume_up', 'volume_down', 'refresh_library'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.ha.command(command, 'wrong')
        for payload in ('true', 'off', ''):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.ha.command('mute', payload)

    def test_discovery_prefix_rejects_wildcards(self):
        for prefix in ('home/#', 'home/+'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                module.HomeAssistant(self.client, 'box', 'id', self.calls, self.library, prefix=prefix)

    def test_concurrent_duplicate_states_are_published_once(self):
        barrier = threading.Barrier(8)

        def send(*args, **kwargs):
            time.sleep(0.02)
            return SimpleNamespace(rc=module.MQTT_ERR_SUCCESS)

        self.client.publish.side_effect = send

        def publish():
            barrier.wait()
            self.ha._publish('volume', 30)

        threads = [threading.Thread(target=publish) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
        self.client.publish.assert_called_once()

    def test_failed_publication_does_not_cache_and_retries(self):
        self.client.publish.side_effect = [SimpleNamespace(rc=4), SimpleNamespace(rc=module.MQTT_ERR_SUCCESS)]
        self.ha._publish('volume', 30)
        self.assertNotIn('volume', self.ha.last_values)
        self.ha._publish('volume', 30)
        self.ha._publish('volume', 30)
        self.assertEqual(self.client.publish.call_count, 2)


if __name__ == '__main__':
    unittest.main()
