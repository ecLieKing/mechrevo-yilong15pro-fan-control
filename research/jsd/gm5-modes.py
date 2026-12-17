"""Observe firmware/system changes and serialize linked user selections.

Startup only establishes a baseline. The EC remains the LED authority. Counts
come from the exact WMI payload, never generic ACPI D2 notifications.
"""
from __future__ import annotations

import copy
from .core import ControlError, MODE_INDEX

MODE_BITS = {0: 'balanced', 0x80: 'power-saver', 0x10: 'performance'}
CYCLE = ('balanced', 'power-saver', 'performance')
COLORS = {'balanced': '蓝色', 'power-saver': '绿色', 'performance': '紫色'}


def decode(raw):
    return MODE_BITS.get(raw & 0x90) if type(raw) is int and 0 <= raw <= 255 else None


class ModeLink:
    def __init__(self, core):
        self.core = core
        self.enabled = True
        self.busy = False
        self.previous = None
        self.error = None
        self.source = None
        self.generation = 0
        self.suppressed = False
        self.view = {'supported': False, 'enabled': True, 'synced': False}

    def reset(self):
        self.previous = None

    def configure(self, enabled):
        self.enabled = enabled
        self.error = None
        self.reset()

    def read(self):
        reader = getattr(self.core.ec, 'mode_snapshot', None)
        value = reader() if reader else {'supported': False}
        if not value.get('supported'):
            return None
        mode = decode(value.get('raw'))
        power = self.core.power.snapshot() if self.core.power else {}
        system = power.get('active_profile')
        if mode is None or not power.get('available') or system not in CYCLE:
            raise ControlError('MODE_UNAVAILABLE', '无法确认机身档位或系统电源模式')
        return value | {'mode': mode, 'system': system}

    def _publish(self, value):
        self.view = {'supported': value is not None, 'enabled': self.enabled,
                     'error': self.error, 'source': self.source, 'generation': self.generation,
                     'vendor_mode': value['mode'] if value else None,
                     'color': COLORS[value['mode']] if value else None,
                     'system_mode': value['system'] if value else None,
                     'button_ready': bool(value and value.get('bound')),
                     'synced': bool(value and not self.error and value['mode'] == value['system'])}

    def observe(self):
        """Read without reacting, e.g. after an explicit GUI transaction.

        Keep the earlier event counter so a button pressed during the write is
        still processed next tick. Mode/system self-echoes become the baseline.
        """
        try:
            value = self.read()
        except Exception as exc:
            self.error = str(exc)
            self._publish(None)
            return
        if value and self.previous and value['epoch'] == self.previous['epoch']:
            self.previous = value | {'keys': self.previous['keys']}
        else:
            self.previous = copy.deepcopy(value)
        self._publish(value)

    def poll(self, console):
        if self.busy:
            return
        try:
            value = self.read()
        except Exception as exc:
            self.error = str(exc)
            self._publish(None)
            return
        previous = self.previous
        self._publish(value)
        if value is None:
            self.previous = None
            return
        self.previous = copy.deepcopy(value)
        if self.core.session and not console._owns_session():
            self.suppressed = True
            return
        if self.suppressed:
            # A temporary client's release restores both baselines. Those
            # recovery writes aren't a fresh physical/system user selection.
            self.suppressed = False
            return
        if (not self.enabled or self.error or previous is None or
                previous['epoch'] != value['epoch'] or self.core.blocked):
            return
        if self.core._expire_if_due():
            console._observe_session()
            self.reset()
            return
        keys = value['keys'] - previous['keys']
        if keys < 0 or keys > 16:
            self.error = '模式按键事件计数异常，联动已暂停，请重新开启'
            self._publish(value)
            return
        source, mode = None, None
        # A real firmware change wins if both inputs arrive in one sample.
        # Do not cycle again if firmware has already handled the button.
        if value['mode'] != previous['mode']:
            source, mode = 'firmware', value['mode']
        elif keys and value['bound']:
            if console.boot_clock() * 1e9 - value['last_key_ns'] > 10e9:
                self.error = '按键事件已过期，联动已暂停，请重新开启'
                self._publish(value)
                return
            source, mode = 'button', CYCLE[(CYCLE.index(value['mode']) + keys) % 3]
        elif value['system'] != previous['system']:
            source, mode = 'system', value['system']
        if source is None:
            return
        self.busy = True
        try:
            # Do not let the ordinary ownership guard reject the external
            # choice we're about to synchronize. Other EC fields stay guarded.
            if source == 'system':
                self.core.power.adopt(mode)
            if source == 'firmware':
                self.core.adopt_firmware_mode(mode)
            console._apply({'performance': {'mode': mode}})
            # Hardware button/system settings are user choices, and must not
            # be undone by a later console stop or lease expiry.
            self.core.adopt_firmware_mode(mode)
            self.core.power.adopt(mode)
            self.source = source
            self.generation += 1
            self.observe()
        except Exception as exc:
            self.error = '模式联动失败，已暂停：' + str(exc)
            if console._owns_session():
                self.core.restore('mode-sync-failed')
            console._observe_session()
            raise
        finally:
            self.busy = False
            self.view.update(error=self.error, synced=False if self.error else self.view.get('synced', False))

