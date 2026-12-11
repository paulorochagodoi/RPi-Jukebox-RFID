import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class QueueClient:
    def __init__(self):
        self.online = False
        self.queue = [('old', 'old')] * 100
        self.accepted = []

    def is_connected(self):
        return self.online

    def message_callback_add(self, *args):
        pass

    def subscribe(self, *args):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        if len(self.queue) >= 100:
            return SimpleNamespace(rc=15)
        self.queue.append((topic, payload))
        self.accepted.append((topic, payload))
        return SimpleNamespace(rc=0)


class MQTTConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path_patch = patch.object(sys, 'path', [str(Path(__file__).resolve().parents[2] / 'src/jukebox'), *sys.path])
        cls.path_patch.start()
        cls.addClassCleanup(cls.path_patch.stop)
        import jukebox.plugs
        cls.plugs = jukebox.plugs
        already_loaded = 'components.mqtt' in sys.modules
        with patch.object(cls.plugs, 'ALLOW_DIRECT_IMPORTS', True):
            cls.mqtt_module = importlib.import_module('components.mqtt')
        if not already_loaded:
            cls.addClassCleanup(sys.modules.pop, 'components.mqtt', None)

    def test_reconnect_reuses_worker(self):
        module = self.mqtt_module
        client = Mock()
        worker = Mock()
        with patch.object(module, 'mqtt', None), patch.object(module, 'MQTT', return_value=worker) as constructor:
            module.on_connect(client, None, {}, 0)
            module.on_connect(client, None, {}, 0)
            constructor.assert_called_once_with(client)
            worker.start.assert_called_once()
            self.assertEqual(worker.connected.call_count, 2)

    def test_rejected_connection_and_will_tls(self):
        module = self.mqtt_module
        with patch.object(module, 'mqtt', None), patch.object(module, 'MQTT') as constructor:
            module.on_connect(Mock(), None, {}, 5)
            constructor.assert_not_called()
        client = Mock()
        config = Mock()

        def setting(*path, value=None):
            settings = {('mqtt', 'username'): 'user', ('mqtt', 'password'): 'example',
                        ('mqtt', 'tls', 'enable'): True, ('mqtt', 'tls', 'ca_file'): '/fixture/ca.pem'}
            return settings.get(path, value)

        config.setndefault.side_effect = setting
        with patch.object(module, 'mqtt_enabled', True), patch.object(module, 'cfg', config), \
             patch.object(module.paho_mqtt, 'Client', return_value=client), patch.object(module, 'mqtt_client', None):
            module.initialize()
        client.tls_set.assert_called_once_with(ca_certs='/fixture/ca.pem')
        client.will_set.assert_called_once_with(topic=f'{module.base_topic}/state', payload='"offline"',
                                                qos=1, retain=True)
        client.username_pw_set.assert_called_once_with(username='user', password='example')
        client.connect_async.assert_called_once_with('127.0.0.1', 1883, 60)
        client.loop_start.assert_called_once()
        client.max_queued_messages_set.assert_called_once_with(100)

    def test_no_tls_or_credentials_and_async_connection(self):
        module = self.mqtt_module
        client = Mock()
        config = Mock()
        config.setndefault.side_effect = lambda *path, value=None: value
        with patch.object(module, 'mqtt_enabled', True), patch.object(module, 'cfg', config), \
             patch.object(module.paho_mqtt, 'Client', return_value=client), patch.object(module, 'mqtt_client', None):
            module.initialize()
        client.tls_set.assert_not_called()
        client.username_pw_set.assert_not_called()
        client.connect.assert_not_called()
        client.connect_async.assert_called_once_with('127.0.0.1', 1883, 60)
        client.loop_start.assert_called_once()

    def test_subscription_and_plugin_load_refresh(self):
        module = self.mqtt_module
        client = Mock()
        with patch.object(module, 'mqtt_enabled', True), patch.object(module, 'legacy_support_enabled', False), \
             patch.object(module, 'cfg') as cfg:
            cfg.setndefault.side_effect = lambda *args, value=None: value
            worker = module.MQTT(client)
        worker._ha = Mock()
        worker._ha.prefix = 'custom-discovery'
        worker._subscribe()
        client.subscribe.assert_any_call(f'{module.base_topic}/ha/cmd/#', 0)
        client.subscribe.assert_any_call('custom-discovery/status', 0)
        with patch.object(worker, 'connected') as reconnect:
            worker._on_ha_status(client, None, Mock(payload=b'other'))
            reconnect.assert_not_called()
            worker._on_ha_status(client, None, Mock(payload=b'online'))
            reconnect.assert_called_once()
        subscriber = Mock()

        def receive():
            worker._keep_running = False
            return 'core.plugins.loaded', []

        subscriber.receive.side_effect = receive
        with patch.object(module.jukebox.publishing.subscriber, 'Subscriber', return_value=subscriber):
            worker.run()
        worker._ha.refresh_folders.assert_called_once()
        worker._ha.initial_state.assert_called_once()

    def test_full_queue_reconnect_and_birth(self):
        module = self.mqtt_module

        client = QueueClient()
        with patch.object(module, 'mqtt_enabled', True), patch.object(module, 'legacy_support_enabled', False), \
             patch.object(module, 'cfg') as cfg:
            cfg.setndefault.side_effect = lambda *args, value=None: value
            worker = module.MQTT(client)

        def library():
            return SimpleNamespace(list_entries=lambda _: [])

        def call(package, plugin, method=None, **kwargs):
            if method == 'get_volume':
                return 73
            if method == 'get_mute':
                return False
            if method == 'playerstatus':
                return {'state': 'play', 'title': 'Current'}

        worker._ha = module.HomeAssistant(client, module.base_topic, 'fixture', call, library)
        for value in range(150):
            worker._ha.volume_state({'volume': value})
        self.assertEqual(len(client.queue), 100)
        self.assertEqual(client.accepted, [])
        client.online = True
        with patch.object(module.threading, 'Timer') as timer:
            worker.connected()
            timer.assert_called_once()
            client.queue.clear()
            timer.call_args.args[1]()
        self.assertEqual(sum(topic.startswith('homeassistant/') and topic.endswith('/config')
                             for topic, payload in client.accepted), 14)
        published = {topic: json.loads(payload) for topic, payload in client.accepted}
        self.assertEqual(published[f'{module.base_topic}/state'], 'online')
        self.assertIn(f'{module.base_topic}/version', published)
        self.assertEqual(published[f'{module.base_topic}/ha/availability'], 'online')
        self.assertEqual(published[f'{module.base_topic}/ha/volume'], 73)
        client.queue.clear()
        client.accepted.clear()
        worker._on_ha_status(client, None, SimpleNamespace(payload=b'online'))
        self.assertIn((f'{module.base_topic}/state', '"online"'), client.accepted)


if __name__ == '__main__':
    unittest.main()
