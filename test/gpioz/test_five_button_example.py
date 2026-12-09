"""Exercise the five-button example with GPIOZero's mock pins."""
import time
from pathlib import Path
from unittest.mock import patch

from gpiozero.pins.mock import MockFactory

from components.gpio.gpioz.core.input_devices import Button
from jukebox.cfghandler import ConfigHandler
from jukebox.utils import decode_rpc_command


def test_example_buttons_and_repeated_volume():
    example = Path(__file__).resolve().parents[2] / 'resources/default-settings/gpio.five-buttons.example.yaml'
    config = ConfigHandler('five-button-example')
    config.load(str(example))
    entries = config.getn('input_devices')
    expected = {
        'PlayPause': (22, 'player', 'toggle', None),
        'Next': (23, 'player', 'next', None),
        'Previous': (17, 'player', 'prev', None),
        'VolumeUp': (5, 'volume', 'change_volume', 5),
        'VolumeDown': (6, 'volume', 'change_volume', -5),
    }
    assert set(entries) == set(expected)
    assert config.getn('pin_factory', 'type') == 'rpigpio.RPiGPIOFactory'
    factory = MockFactory()
    buttons = []
    calls = []
    try:
        for name, (pin, package, method, args) in expected.items():
            entry = entries[name]
            assert entry['type'] == 'Button'
            assert entry['kwargs']['pin'] == pin
            # This checks the configured value; physical debounce requires a Pi.
            assert entry['kwargs']['bounce_time'] == 0.05
            action = decode_rpc_command(entry['actions']['on_press'])
            assert (action['package'], action['method'], action['args']) == (package, method, args)
            button = Button(**entry['kwargs'], name=name, pin_factory=factory)
            buttons.append(button)
            assert button.pull_up
            with patch('jukebox.utils.bind_rpc_command', return_value=lambda n=name: calls.append(n)):
                button.set_rpc_actions(entry['actions'])
            button.pin.drive_low()
            if name in ('VolumeUp', 'VolumeDown'):
                assert button.hold_repeat
                assert button.hold_time == 0.75
                time.sleep(0.9)
                assert calls.count(name) >= 2
            else:
                assert not button.hold_repeat
                assert calls.count(name) == 1
            button.pin.drive_high()
    finally:
        for button in buttons:
            button.close()
        factory.close()
