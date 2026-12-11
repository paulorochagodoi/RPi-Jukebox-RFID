"""Optional Home Assistant MQTT Discovery entities."""

import json
import logging
import re
import threading
import unicodedata

from paho.mqtt.client import MQTT_ERR_SUCCESS

logger = logging.getLogger('jb.mqtt.home_assistant')

INITIAL_STATE_RETRIES = 5


class HomeAssistant:
    def __init__(self, client, base_topic, client_id, call, library, prefix='homeassistant'):
        self.client = client
        self.base = base_topic.rstrip('/')
        self.identifier = re.sub(r'[^a-zA-Z0-9_-]', '_', client_id)
        if not self.identifier or not prefix or '+' in prefix or '#' in prefix:
            raise ValueError('Invalid MQTT discovery identifier or prefix')
        self.prefix = prefix.rstrip('/')
        self.call = call
        self.library = library
        self.folders = []
        self.last_values = {}
        self._state_lock = threading.RLock()
        self._sync_failed = False
        self._initial_retry = None
        self.initial_retry_delay = 2.0

    def _publish(self, suffix, payload, retain=True):
        serialized = json.dumps(payload, ensure_ascii=False)
        with self._state_lock:
            if not self.client.is_connected():
                self._sync_failed = True
                return
            if self.last_values.get(suffix) == serialized:
                return
            result = self.client.publish(f'{self.base}/ha/{suffix}', serialized, qos=1, retain=retain)
            if result.rc == MQTT_ERR_SUCCESS:
                self.last_values[suffix] = serialized
            else:
                self._sync_failed = True
                logger.warning('MQTT state publication failed for %s: %s', suffix, result.rc)

    def _discover(self, domain, key, fields):
        identifier = f'{self.identifier}_{key}'
        availability = [
            {'topic': f'{self.base}/state', 'payload_available': '"online"', 'payload_not_available': '"offline"'},
            {'topic': f'{self.base}/ha/availability', 'payload_available': '"online"',
             'payload_not_available': '"offline"'}]
        payload = {'name': key.replace('_', ' ').title(), 'unique_id': identifier,
                   'device': {'identifiers': [self.identifier], 'name': 'Phoniebox'},
                   'availability': availability, 'availability_mode': 'all', **fields}
        result = self.client.publish(f'{self.prefix}/{domain}/{identifier}/config',
                                     json.dumps(payload, ensure_ascii=False), qos=1, retain=True)
        if result.rc != MQTT_ERR_SUCCESS:
            with self._state_lock:
                self._sync_failed = True
            logger.warning('MQTT discovery publication failed for %s: %s', key, result.rc)

    def refresh_folders(self):
        try:
            entries = self.library().list_entries('')
            self.folders = [entry['relpath'] for entry in entries if entry['type'] == 'directory'
                            and len(entry['relpath']) <= 255
                            and not any(unicodedata.category(char) == 'Cc' for char in entry['relpath'])][:100]
        except Exception:
            logger.exception('Could not list music library folders')
            self.folders = []
        self._discover('select', 'folder', {'command_topic': f'{self.base}/ha/cmd/folder',
                                            'state_topic': f'{self.base}/ha/folder', 'options': self.folders,
                                            'value_template': '{{ value_json }}'})

    def connected(self):
        with self._state_lock:
            self.last_values.clear()
            self._sync_failed = False
        self._publish('availability', 'online')
        for key in ('state', 'title', 'artist', 'album'):
            self._discover('sensor', key, {'state_topic': f'{self.base}/ha/{key}',
                                          'value_template': '{{ value_json }}'})
        for key in ('play', 'pause', 'next', 'previous', 'volume_up', 'volume_down', 'refresh_library'):
            self._discover('button', key, {'command_topic': f'{self.base}/ha/cmd/{key}', 'payload_press': 'PRESS'})
        self._discover('number', 'volume', {'command_topic': f'{self.base}/ha/cmd/volume',
                                           'state_topic': f'{self.base}/ha/volume', 'min': 0, 'max': 100,
                                           'step': 1, 'value_template': '{{ value_json }}'})
        self._discover('switch', 'mute', {'command_topic': f'{self.base}/ha/cmd/mute',
                                         'state_topic': f'{self.base}/ha/mute', 'payload_on': 'ON',
                                         'payload_off': 'OFF', 'state_on': 'true', 'state_off': 'false'})
        self.refresh_folders()
        self.initial_state()
        with self._state_lock:
            return not self._sync_failed

    def initial_state(self, retries=INITIAL_STATE_RETRIES):
        """Publish the current player, volume and mute state.

        At daemon start the MQTT plugin can run before the volume or player
        plugin is registered. Such reads are retried a few times instead of
        being lost; a volume event arriving meanwhile also publishes the state.
        """
        failed = []
        for name, package, plugin, method in [('player', 'player', 'ctrl', 'playerstatus'),
                                               ('volume', 'volume', 'ctrl', 'get_volume'),
                                               ('mute', 'volume', 'ctrl', 'get_mute')]:
            try:
                value = self.call(package, plugin, method)
                if name == 'player' and isinstance(value, dict):
                    self.player_state(value)
                elif value is not None:
                    self._publish(name, value)
            except Exception as error:
                failed.append(name)
                if retries > 0:
                    logger.warning('Initial %s state not available yet (%s), will retry', name, error)
                else:
                    logger.exception('Could not obtain initial %s state', name)
        if failed and retries > 0:
            self._schedule_initial_retry(retries - 1)

    def _schedule_initial_retry(self, retries):
        with self._state_lock:
            if self._initial_retry is not None:
                self._initial_retry.cancel()
            self._initial_retry = threading.Timer(self.initial_retry_delay, self.initial_state, args=(retries,))
            self._initial_retry.daemon = True
            self._initial_retry.start()

    def player_state(self, payload):
        for field in ('state', 'title', 'artist', 'album'):
            self._publish(field, payload.get(field, ''))

    def volume_state(self, payload):
        if payload.get('volume') is not None:
            self._publish('volume', payload['volume'])
        if payload.get('mute') is not None:
            self._publish('mute', bool(payload['mute']))

    def play_folder(self, folder):
        current_entries = self.library().list_entries('')
        if not any(entry['type'] == 'directory' and entry['relpath'] == folder for entry in current_entries):
            raise ValueError('Folder is no longer available in the music library')
        self.call('player', 'ctrl', 'play_folder', kwargs={'folder': folder, 'recursive': True})
        self._publish('folder', folder)

    def set_volume(self, payload):
        if len(payload) > 32 or not re.fullmatch(r'[0-9]{1,3}(?:\.0+)?', payload.strip()):
            raise ValueError('Volume must be a whole number from 0 to 100')
        volume = int(payload.strip().split('.')[0])
        if volume > 100:
            raise ValueError('Volume must be 0 to 100')
        self.call('volume', 'ctrl', 'set_volume', kwargs={'volume': volume})

    def command(self, command, payload):
        actions = {'play': ('player', 'ctrl', 'play'), 'pause': ('player', 'ctrl', 'pause'),
                   'next': ('player', 'ctrl', 'next'), 'previous': ('player', 'ctrl', 'prev')}
        if command in actions and payload == 'PRESS':
            self.call(*actions[command])
        elif command in ('volume_up', 'volume_down') and payload == 'PRESS':
            self.call('volume', 'ctrl', 'change_volume', kwargs={'step': 5 if command == 'volume_up' else -5})
        elif command == 'volume':
            self.set_volume(payload)
        elif command == 'mute' and payload in ('ON', 'OFF'):
            self.call('volume', 'ctrl', 'mute', kwargs={'mute': payload == 'ON'})
        elif command == 'refresh_library' and payload == 'PRESS':
            self.refresh_folders()
        elif command == 'folder' and payload in self.folders:
            self.play_folder(payload)
        else:
            raise ValueError('Unknown or invalid Home Assistant command')
