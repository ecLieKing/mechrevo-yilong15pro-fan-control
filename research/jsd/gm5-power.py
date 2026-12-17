"""Journaled desktop power profiles, coordinated through power-profiles-daemon.

This adapter deliberately lets the system service own CPU/platform controls.
It never writes a cpufreq policy or disables that service.  Call ``recover``
at daemon startup; construction and recovery never reapply a desired profile.
An external profile change relinquishes ownership instead of overwriting it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import uuid

OWNER_UID = 0
MODES = ('power-saver', 'balanced', 'performance')
BUS_NAME = 'org.freedesktop.UPower.PowerProfiles'
BUS_PATH = '/org/freedesktop/UPower/PowerProfiles'
BUS_TIMEOUT = 3.0


class PowerError(RuntimeError):
    pass


class PowerConflict(PowerError):
    pass


def _boot_id() -> str:
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def _trusted_directory(path: Path, *, final: bool = True) -> None:
    for part in reversed((path, *path.parents)):
        st = part.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != OWNER_UID or st.st_mode & 0o022:
            raise PowerError('Power state directory has an untrusted ancestor')
    if final and stat.S_IMODE(path.stat().st_mode) != 0o700:
        raise PowerError('Power state directory must have mode 0700')


class _ProfileReply:
    """Parse only the string-only GVariant subset used by Profiles/Get.

    No eval, shell, executable expression, or general GVariant deserialization
    is involved. Unknown syntax fails closed. Names/drivers in this interface
    are bounded ASCII identifiers; accepting arbitrary escaped strings is not
    necessary for the supported machine and would broaden the input language.
    """

    def __init__(self, text: str):
        if not isinstance(text, str) or len(text) > 16384:
            raise PowerError('Invalid power profile reply size')
        self.text, self.index = text, 0

    def take(self, token: str) -> None:
        self.space()
        if not self.text.startswith(token, self.index):
            raise PowerError('Unexpected power profile reply syntax')
        self.index += len(token)

    def space(self) -> None:
        while self.index < len(self.text) and self.text[self.index] in ' \r\n\t':
            self.index += 1

    def peek(self, token: str) -> bool:
        self.space()
        return self.text.startswith(token, self.index)

    def string(self) -> str:
        self.space()
        match = re.match(r"'([A-Za-z0-9_.:/ -]{0,128})'", self.text[self.index:])
        if match is None:
            raise PowerError('Invalid power profile string')
        self.index += match.end()
        return match[1]

    def finish(self) -> None:
        self.space()
        if self.index != len(self.text):
            raise PowerError('Trailing data in power profile reply')

    def active(self) -> str:
        self.take('(')
        self.take('<')
        result = self.string()
        self.take('>')
        self.take(',')
        self.take(')')
        self.finish()
        if result not in MODES:
            raise PowerError('Unsupported active power profile')
        return result

    def profiles(self) -> list[str]:
        self.take('(')
        self.take('<')
        if self.peek('@aa{sv}'):
            self.take('@aa{sv}')
        self.take('[')
        rows = []
        while not self.peek(']'):
            if len(rows) >= 16:
                raise PowerError('Too many power profiles')
            self.take('{')
            row = {}
            while not self.peek('}'):
                key = self.string()
                self.take(':')
                self.take('<')
                value = self.string()
                self.take('>')
                if key in row:
                    raise PowerError('Duplicate power profile property')
                row[key] = value
                if self.peek('}'):
                    break
                self.take(',')
            self.take('}')
            if not row.get('Profile'):
                raise PowerError('Missing power profile identifier')
            rows.append(row['Profile'])
            if self.peek(']'):
                break
            self.take(',')
        self.take(']')
        self.take('>')
        self.take(',')
        self.take(')')
        self.finish()
        if len(set(rows)) != len(rows):
            raise PowerError('Duplicate power profile identifier')
        # New system profiles are not automatically enabled as writable modes.
        return [mode for mode in MODES if mode in rows]


class PowerProfilesTransport:
    """Fixed system D-Bus endpoint; injectable transport keeps tests off hardware."""

    def _call(self, method: str, *arguments: str) -> str:
        try:
            result = subprocess.run(
                ['/usr/bin/gdbus', 'call', '--system', '--dest', BUS_NAME,
                 '--object-path', BUS_PATH, '--method', method, *arguments],
                text=True, capture_output=True, timeout=BUS_TIMEOUT, check=False,
                env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C'})
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PowerError('System power profile service is unavailable or timed out') from exc
        if result.returncode != 0:
            raise PowerError('System power profile D-Bus request failed: ' + result.stderr.strip()[:250])
        if len(result.stdout) > 16384:
            raise PowerError('Oversized power profile D-Bus reply')
        return result.stdout

    def snapshot(self) -> dict:
        profiles = _ProfileReply(self._call('org.freedesktop.DBus.Properties.Get',
                                           BUS_NAME, 'Profiles')).profiles()
        active = _ProfileReply(self._call('org.freedesktop.DBus.Properties.Get',
                                         BUS_NAME, 'ActiveProfile')).active()
        if active not in profiles:
            raise PowerError('Active system profile is absent from available profiles')
        return {'active_profile': active, 'profiles': profiles}

    def set_active_profile(self, mode: str) -> None:
        if type(mode) is not str or mode not in MODES:
            raise ValueError('Unsupported system power mode')
        reply = self._call('org.freedesktop.DBus.Properties.Set', BUS_NAME,
                           'ActiveProfile', "<'" + mode + "'>")
        if reply.strip() != '()':
            raise PowerError('Unexpected power profile write acknowledgement')


class PowerController:
    def __init__(self, state_dir: Path, *, transport=None):
        if os.geteuid() != OWNER_UID:
            raise PowerError('Power backend requires root')
        self.state_dir = Path(state_dir).absolute()
        if not self.state_dir.exists():
            _trusted_directory(self.state_dir.parent, final=False)
            self.state_dir.mkdir(mode=0o700)
        _trusted_directory(self.state_dir)
        self.path = self.state_dir / 'power-journal.json'
        self.transport = transport if transport is not None else PowerProfilesTransport()
        self.lock = threading.RLock()
        self.journal = self._load()
        self.needs_recovery = self.journal is not None

    def _validate_journal(self, data: object) -> dict:
        keys = {'version', 'boot_id', 'original', 'expected', 'intent', 'dirty'}
        if (type(data) is not dict or set(data) != keys or
                type(data['version']) is not int or data['version'] != 1 or
                data['dirty'] is not True or data['original'] not in MODES or
                data['expected'] not in MODES or
                (data['intent'] is not None and data['intent'] not in MODES)):
            raise PowerError('Invalid power journal schema')
        try:
            if str(uuid.UUID(data['boot_id'])) != data['boot_id']:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise PowerError('Invalid power journal boot ID') from None
        return data

    def _load(self) -> dict | None:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != OWNER_UID or
                    stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1 or st.st_size > 4096):
                raise PowerError('Untrusted power journal')
            try:
                return self._validate_journal(json.loads(os.read(fd, 4097)))
            except (ValueError, TypeError, KeyError) as exc:
                raise PowerError('Invalid power journal') from exc
        finally:
            os.close(fd)

    def _fsync_dir(self) -> None:
        fd = os.open(self.state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _save(self) -> None:
        self._validate_journal(self.journal)
        temp = self.state_dir / ('.power-' + uuid.uuid4().hex + '.tmp')
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write((json.dumps(self.journal, sort_keys=True) + '\n').encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
            self._fsync_dir()
        finally:
            temp.unlink(missing_ok=True)

    def _clear(self, *, archive: str | None = None) -> None:
        if archive:
            target = self.state_dir / ('power-' + archive + '-' + uuid.uuid4().hex + '.json')
            os.replace(self.path, target)
        else:
            self.path.unlink()
        self._fsync_dir()
        self.journal = None
        self.needs_recovery = False

    def _read(self) -> dict:
        value = self.transport.snapshot()
        if (type(value) is not dict or set(value) != {'active_profile', 'profiles'} or
                type(value['profiles']) is not list or not value['profiles'] or
                any(type(mode) is not str or mode not in MODES for mode in value['profiles']) or
                len(set(value['profiles'])) != len(value['profiles']) or
                value['active_profile'] not in value['profiles']):
            raise PowerError('Invalid system power profile state')
        return value

    def capabilities(self) -> dict:
        with self.lock:
            try:
                current = self._read()
            except PowerError as exc:
                return {'supported': False, 'modes': [], 'reason': str(exc)}
            return {'supported': True, 'modes': current['profiles'], 'reason': None}

    def validate(self, settings: dict) -> dict:
        with self.lock:
            if (type(settings) is not dict or set(settings) != {'mode'} or
                    type(settings['mode']) is not str or settings['mode'] not in MODES):
                raise ValueError('Power settings must contain one supported mode')
            if settings['mode'] not in self._read()['profiles']:
                raise ValueError('Power mode is not currently available from the system service')
            return dict(settings)

    def check(self) -> None:
        with self.lock:
            if self.journal is None:
                return
            if self.needs_recovery or self.journal['boot_id'] != _boot_id():
                raise PowerConflict('Power recovery must complete before writes')
            if self.journal['intent'] is not None:
                raise PowerConflict('Power has an unfinished write; recovery required')
            if self._read()['active_profile'] != self.journal['expected']:
                raise PowerConflict('System power profile changed externally; restore relinquishes ownership')

    def _write(self, mode: str, current: dict) -> None:
        if mode not in current['profiles']:
            raise PowerError('Target power profile is no longer available')
        if current['active_profile'] == mode:
            return
        self.journal['intent'] = mode
        self._save()  # Even failed acknowledgement can mean the service changed hardware.
        # D-Bus has no compare-and-set property operation. Recheck immediately
        # before Set and check readback; an indistinguishable same-value writer
        # cannot be detected, and no claim of exclusive system ownership is made.
        if self._read()['active_profile'] != current['active_profile']:
            raise PowerConflict('System power profile changed before write')
        self.transport.set_active_profile(mode)
        if self._read()['active_profile'] != mode:
            raise PowerConflict('System power profile write did not persist; recovery required')
        self.journal.update(expected=mode, intent=None)
        self._save()

    def apply(self, settings: dict) -> dict:
        with self.lock:
            self.check()
            settings = self.validate(settings)
            current = self._read()
            if self.journal is not None and current['active_profile'] != self.journal['expected']:
                raise PowerConflict('System power profile changed before apply')
            if self.journal is None:
                self.journal = {'version': 1, 'boot_id': _boot_id(),
                                'original': current['active_profile'],
                                'expected': current['active_profile'], 'intent': None, 'dirty': True}
                self._save()
            self._write(settings['mode'], current)
            self.check()
            return self.snapshot()

    def restore(self) -> dict:
        with self.lock:
            if self.journal is None:
                return self.snapshot()
            if self.journal['boot_id'] != _boot_id():
                raise PowerError('Refusing to replay a power journal from another boot; call recover')
            current = self._read()
            original = self.journal['original']
            ours = {original, self.journal['expected'], self.journal['intent']}
            if current['active_profile'] not in ours:
                self._clear(archive='external-change')
                return self.snapshot() | {'recovery': 'external profile preserved; ownership relinquished'}
            self._write(original, current)
            if self._read()['active_profile'] != original:
                raise PowerConflict('Power profile changed during restoration; journal retained')
            self._clear()
            return self.snapshot() | {'recovery': 'original system profile restored'}

    def adopt(self, mode: str) -> None:
        """Commit a confirmed user's selection as the recovery baseline.

        Called only by the linked-mode coordinator under its writer lock.
        Never writes D-Bus; a changed sample or pending write fails closed.
        """
        with self.lock:
            if mode not in MODES or self._read()['active_profile'] != mode:
                raise PowerConflict('System profile changed before adoption')
            if self.needs_recovery or self.journal and self.journal['intent'] is not None:
                raise PowerConflict('Cannot adopt while power recovery is pending')
            if self.journal:
                self.journal.update(original=mode, expected=mode)
                self._save()

    def recover(self) -> dict:
        with self.lock:
            if self.journal is not None and self.journal['boot_id'] != _boot_id():
                self._clear(archive='previous-boot')
                return self.snapshot() | {'recovery': 'previous-boot journal archived without replay'}
            result = self.restore()
            self.needs_recovery = False
            return result

    def snapshot(self) -> dict:
        with self.lock:
            result = {'available': False, 'active_profile': None, 'profiles': [],
                      'dirty': self.journal is not None,
                      'recovery_required': self.needs_recovery or bool(self.journal and self.journal['intent']),
                      'provider': 'power-profiles-daemon'}
            try:
                result.update(self._read(), available=True, reason=None)
            except PowerError as exc:
                result['reason'] = str(exc)
            return result
