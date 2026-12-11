import json
import logging
import threading
from typing import Any

import paho.mqtt.client as paho_mqtt

import jukebox.cfghandler
import jukebox.plugs as plugs
import jukebox.publishing
import jukebox.publishing.server
import jukebox.publishing.subscriber

from .mqtt_command_alias import legacy_mqtt_cmd, mqtt_cmd
from .mqtt_const import Mqtt_Attributes, topics_to_send
from .home_assistant import HomeAssistant
from .utils import (
    get_args,
    get_current_time_milli,
    get_kwargs,
    get_rpc_command,
    map_repeat_mode,
    split_topic,
)

logger = logging.getLogger("jb.mqtt")
cfg = jukebox.cfghandler.get_handler("jukebox")

base_topic = cfg.setndefault("mqtt", "base_topic", value="phoniebox-dev")
mqtt_enabled = cfg.setndefault('mqtt', 'enable', value=False) is True
legacy_support_enabled = cfg.setndefault("mqtt", "enable_legacy", value=True)


class MQTT(threading.Thread):
    """A thread for monitoring events and publishing interesting events via MQTT."""

    _topic_name: str
    _mqtt_client: paho_mqtt.Client
    _attributes: dict = {}
    _available_cmds = mqtt_cmd

    def __init__(self, client: paho_mqtt.Client):
        super().__init__(name="MqttClient")
        if mqtt_enabled:
            self._mqtt_client = client
            self._attributes = {}
            self._sync_lock = threading.RLock()
            self._retry_timer = None
            self._ha = None
            if cfg.setndefault('mqtt', 'home_assistant', 'enable', value=False):
                import jukebox.library
                self._ha = HomeAssistant(
                    client, base_topic, cfg.setndefault('mqtt', 'client_id', value='phoniebox-future3'),
                    plugs.call, jukebox.library.create_music_library,
                    prefix=cfg.setndefault('mqtt', 'home_assistant', 'discovery_prefix', value='homeassistant'))
            if legacy_support_enabled:
                logger.info("Supporting legacy MQTT commands.")
                self._available_cmds = {**mqtt_cmd, **legacy_mqtt_cmd}

            self.daemon = True
            self._keep_running = True
            self.listen_done = threading.Event()
            self.action_done = threading.Event()
        else:
            logger.info("MQTT Client is disabled")

    def _subscribe(self):
        logger.debug("Subscribing to MQTT topics.")
        self._mqtt_client.message_callback_add(f'{base_topic}/cmd/#', self._on_cmd)
        self._mqtt_client.subscribe(f'{base_topic}/cmd/#', 0)
        if self._ha:
            self._mqtt_client.message_callback_add(f'{base_topic}/ha/cmd/#', self._on_ha_command)
            self._mqtt_client.subscribe(f'{base_topic}/ha/cmd/#', 0)
            status_topic = f'{self._ha.prefix}/status'
            self._mqtt_client.message_callback_add(status_topic, self._on_ha_status)
            self._mqtt_client.subscribe(status_topic, 0)

    def _on_ha_command(self, client, userdata, msg):
        try:
            command = msg.topic[len(f'{base_topic}/ha/cmd/'):]
            self._ha.command(command, msg.payload.decode('utf-8'))
        except Exception:
            logger.exception('Home Assistant MQTT command failed')

    def _on_ha_status(self, client, userdata, msg):
        if msg.payload == b'online' and self._ha:
            try:
                self.connected()
            except Exception:
                logger.exception('Could not republish Home Assistant discovery')

    def connected(self):
        self._subscribe()
        self._sync_state()

    def _sync_state(self):
        with self._sync_lock:
            if self._retry_timer is not None:
                self._retry_timer.cancel()
                self._retry_timer = None
            if not self._keep_running or not self._mqtt_client.is_connected():
                return
            try:
                state = self._publish('state', 'online', qos=1, retain=True)
                version = self._publish('version', jukebox.version(), qos=1, retain=True)
                if self._ha:
                    ha_success = self._ha.connected()
                else:
                    ha_success = (self._publish('ha/availability', 'offline', qos=1, retain=True).rc
                                  == paho_mqtt.MQTT_ERR_SUCCESS)
                success = (state.rc == paho_mqtt.MQTT_ERR_SUCCESS
                           and version.rc == paho_mqtt.MQTT_ERR_SUCCESS and ha_success)
            except Exception:
                logger.exception('Could not synchronize MQTT state')
                success = False
            if not success and self._keep_running:
                logger.warning('MQTT synchronization failed; retrying')
                self._retry_timer = threading.Timer(1, self._sync_state)
                self._retry_timer.daemon = True
                self._retry_timer.start()

    def _on_cmd(self, client, userdata, msg):
        cmd = split_topic(topic=msg.topic)
        payload = msg.payload.decode("utf-8")
        logger.debug(f'Received MQTT command "{cmd}" with payload "{payload}"')
        try:
            config = self._available_cmds.get(cmd)
            if not config:
                logger.warning(f'No configuration found for MQTT command "{cmd}"')
                return

            rpc = get_rpc_command(config)
            args = get_args(config, payload)
            kwargs = get_kwargs(config, payload)

            if rpc is None:
                logger.warning(f'No RPC call configured for MQTT command "{cmd}"')
                return

            package = rpc.get("package")
            plugin = rpc.get("plugin")
            method = rpc.get("method")

            if package is None:
                raise ValueError(
                    f'Missing "package" attribute for MQTT command "{cmd}"'
                )
            elif plugin is None:
                raise ValueError(f'Missing "plugin" attribute for MQTT command "{cmd}"')
            elif method is None:
                raise ValueError(f'Missing "method" attribute for MQTT command "{cmd}"')
            else:
                logger.info(
                    f'Executing MQTT command "{cmd}" with package="{package}",'
                    + f'plugin="{plugin}", method="{method}", args={args}, kwargs={kwargs}'
                )
                plugs.call_ignore_errors(
                    package=package,
                    plugin=plugin,
                    method=method,
                    args=args,
                    kwargs=kwargs,
                )
        except Exception as e:
            logger.error(
                f"Ignoring failed call for MQTT command '{cmd}': {e}", exc_info=True
            )

    def _publish(self, topic: str, payload: Any, *, qos=0, retain=False):
        """Publish a message via MQTT."""
        logger.debug(
            f'Publishing to topic "{topic}" with payload "{payload}", qos={qos}, retain={retain}'
        )
        return self._mqtt_client.publish(
            topic=f"{base_topic}/{topic}",
            payload=json.dumps(payload),
            qos=qos,
            retain=retain,
        )

    def _send_throttled(
        self, topic: str, payload: Any, *, min_time_skip=500, qos=0, retain=False
    ):
        """Send an MQTT message throttled unless value has changed."""
        now = get_current_time_milli()

        if topic in self._attributes:
            prev = self._attributes[topic]
            time_since_last_update = now - prev["last_update"]
            if prev["value"] == payload and time_since_last_update < 30000:
                return
            if prev["value"] != payload and time_since_last_update < min_time_skip:
                return

        logger.debug(
            f'Sending throttled message for topic "{topic}" with payload "{payload}"'
        )
        self._attributes[topic] = {"value": payload, "last_update": now}
        self._publish(topic, payload, retain=retain, qos=qos)

    def _send_player_state(self, payload: Any):
        """Map player state data."""
        self._send_throttled(Mqtt_Attributes.STATE.value, payload["state"])
        if self._ha:
            self._ha.player_state(payload)
        for attr in ["title", "artist", "elapsed", "duration", "track", "file"]:
            if attr in payload:
                self._send_throttled(Mqtt_Attributes[attr.upper()].value, payload[attr])

        self._send_throttled(Mqtt_Attributes.RANDOM.value, payload.get("random") == "1")

        repeat_active = bool(payload.get("repeat") == "1")
        self._send_throttled(Mqtt_Attributes.REPEAT.value, repeat_active)
        self._send_throttled(
            Mqtt_Attributes.REPEAT_MODE.value,
            map_repeat_mode(repeat_active, payload.get("single") == "1"),
        )

    def _send_volume(self, payload: Any):
        """Map volume data."""
        logger.debug(f"Sending volume update with payload: {payload}")
        if self._ha:
            self._ha.volume_state(payload)
        if legacy_support_enabled:
            self._send_throttled(Mqtt_Attributes.VOLUME.value, payload.get("volume"))
            self._send_throttled(Mqtt_Attributes.MUTE.value, bool(payload.get("mute")))
        self._send_throttled("status/player/volume", payload.get("volume"))
        self._send_throttled("status/player/mute", bool(payload.get("mute")))

    def run(self) -> None:
        """Main loop of the MQTT thread."""
        logger.info("Starting MQTT Thread")
        sub = jukebox.publishing.subscriber.Subscriber(
            "inproc://PublisherToProxy", topics_to_send + (["core.plugins.loaded"] if self._ha else [])
        )
        while self._keep_running:
            topic, payload = sub.receive()
            if topic == "volume.level":
                self._send_volume(payload)
            elif topic == "playerstatus":
                self._send_player_state(payload)
            elif topic == 'core.plugins.loaded':
                self._ha.refresh_folders()
                self._ha.initial_state()
        logger.info("Exiting MQTT Thread")

    def stop(self):
        """Stop the MQTT thread."""
        logger.info("Stopping MQTT Thread")
        with self._sync_lock:
            self._keep_running = False
            if self._retry_timer is not None:
                self._retry_timer.cancel()
                self._retry_timer = None
        publication = self._publish("state", "offline", qos=1, retain=True)
        try:
            publication.wait_for_publish(timeout=2)
        except (RuntimeError, ValueError):
            logger.warning('Could not confirm MQTT offline publication')

        self.listen_done.clear()
        self.action_done.set()


mqtt: MQTT = None
mqtt_client: paho_mqtt.Client = None


def on_connect(client, userdata, flags, rc, *extra):
    """Start thread on successful MQTT connection."""
    global mqtt
    logger.debug(f"Connected with result code {rc} to {base_topic}")
    if rc != 0:
        logger.error('MQTT connection rejected: %s', rc)
        return
    if mqtt is None:
        mqtt = MQTT(client)
        mqtt.start()
    mqtt.connected()


@plugs.initialize
def initialize():
    """Setup connection and trigger the MQTT loop."""
    global mqtt_client

    if mqtt_enabled:
        client_id = cfg.setndefault("mqtt", "client_id", value="phoniebox-future3")
        username = cfg.setndefault("mqtt", "username", value=None)
        password = cfg.setndefault("mqtt", "password", value=None)
        host = cfg.setndefault("mqtt", "host", value="127.0.0.1")
        port = cfg.setndefault("mqtt", "port", value=1883)

        logger.info(
            f"Initializing MQTT client with client_id={client_id}, username={username}, host={host}, port={port}"
        )
        mqtt_client = paho_mqtt.Client(client_id=client_id)
        mqtt_client.max_queued_messages_set(100)
        if username:
            mqtt_client.username_pw_set(username=username, password=password)
        if cfg.setndefault('mqtt', 'tls', 'enable', value=False):
            ca_file = cfg.setndefault('mqtt', 'tls', 'ca_file', value=None)
            mqtt_client.tls_set(ca_certs=ca_file)
        mqtt_client.on_connect = on_connect
        mqtt_client.will_set(
            topic=f"{base_topic}/state", payload=json.dumps("offline"), qos=1, retain=True
        )
        mqtt_client.connect_async(host, port, 60)
        mqtt_client.loop_start()
        logger.info("MQTT client initialized and loop started")
    else:
        logger.info("MQTT client is disabled")


@plugs.atexit
def atexit(signal_id: int, **ignored_kwargs):
    global mqtt, mqtt_client
    if mqtt_enabled:
        logger.info("Executing atexit handler, stopping MQTT client")
        if mqtt is not None:
            mqtt.stop()
        if mqtt_client is not None:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()
        logger.info("MQTT client stopped and disconnected")
    else:
        logger.info("MQTT client is disabled")
