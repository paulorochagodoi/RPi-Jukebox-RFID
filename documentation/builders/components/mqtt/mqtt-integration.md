# MQTT and Home Assistant

The MQTT component publishes player state, title, artist, track, elapsed time, duration, file,
shuffle and repeat under `attribute/`, volume and mute under `status/player/volume` and
`status/player/mute`, and retained JSON strings on `state` and `version`. Legacy volume and mute
attributes are optional. `state` uses a retained last will for unexpected disconnection.

Commands arrive under `<base_topic>/cmd/`. Current commands include `play`, `pause`, `stop`,
`next_song`, `prev_song`, `play_folder`, `play_album`, `play_single`, `play_card`, `shuffle`,
`repeat`, `rewind`, `replay`, `set_volume`, `change_volume`, `volume_mute`, timers, reboot and
shutdown. Parameterized commands use JSON as specified in `mqtt_command_alias.py`. Set
`enable_legacy` only if older aliases such as `playfolder`, `setvolume` and `volumeup` are needed.

## Configuration

Add the `mqtt: mqtt` module under `modules.named` in `shared/settings/jukebox.yaml`. Choose a
unique client ID and topic prefix per box. MQTT and Home Assistant discovery are disabled by
default. Supply credentials only in local configuration, never in a shared example or repository.
For TLS, configure the broker certificate authority and a host name matching its certificate.

```yaml
modules:
  named:
    mqtt: mqtt
mqtt:
  enable: true
  base_topic: phoniebox_living_room
  client_id: phoniebox_living_room
  host: broker.example.local
  port: 8883
  username: "<local broker username>"
  password: "<local broker password>"
  enable_legacy: false
  # Set username and password locally if your broker requires them.
  tls:
    enable: true
    ca_file: /path/to/broker-ca.pem
  home_assistant:
    enable: true
    discovery_prefix: homeassistant
```

The existing Home Assistant Mosquitto broker can be used here. The example values are placeholders:
replace the host, port, username and password in the device's local `jukebox.yaml` with the broker's
actual connection details. Do not commit them. For an unencrypted local broker, configure the
appropriate port and set `tls.enable` to `false`. When authentication is not required, omit
`username` and `password`. The MQTT service requires broker access and a working Home Assistant
MQTT integration with discovery enabled. In Home Assistant, connect the MQTT integration to the
existing Mosquitto broker, ensure discovery is enabled, then enable and restart the Phoniebox MQTT
component. The discovered Phoniebox device and its entities appear under the MQTT integration's
devices when the broker connection succeeds.
The online state, version, retained discovery, availability and current player and volume states
are republished on reconnect and on the Home Assistant birth message. State updates are not queued
while disconnected. Failed synchronization publications are retried after the connection returns.
The plugin uses one subscriber thread across broker reconnects. The initial connection is
asynchronous and retries through the Paho network loop when the broker is unavailable at startup.

Discovery creates player buttons, volume controls, mute, sensors, and a folder select. The select
lists at most 100 top-level folders with paths of at most 255 characters and omits names containing
control characters. Selecting a folder plays
it recursively. Use the refresh button after a library change. MQTT select is a flat list, so nested
browsing, pagination, and individual song selection remain available in the Web App.
