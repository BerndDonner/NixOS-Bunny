"""Local Windows administration of the protected rollout tree over C$.

No elevated task is created by this module. The local PowerShell helper uses
.NET security descriptors and never reads or executes a target-side script.
"""
from __future__ import annotations

import os
import re
import subprocess
import stat
from dataclasses import dataclass
from pathlib import Path

HELPER = Path(__file__).with_name('windows_acl.ps1')
_HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,62}\Z')
_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z')
_VM = re.compile(r'[a-z][a-z0-9-]{0,60}[0-9]{2}\Z')
_SID = re.compile(r'S-1-5-21-(?:[0-9]+-){3}[0-9]+\Z')
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'{p}{i}' for p in ('COM','LPT') for i in range(1,10))}


def valid_name(value: str) -> bool:
    return bool(_NAME.fullmatch(value) and not value.endswith('.') and value.split('.')[0].upper() not in _RESERVED)


def validate_root(value: str) -> str:
    # Direct child of C:\ only. No UNC, traversal, device paths or shell syntax.
    if not re.fullmatch(r'C:\\[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', value, re.I) or not valid_name(value[3:]):
        raise ValueError('windows_vm_directory must be a normal direct child of C:\\')
    return value


def validate_account(domain: str, user: str) -> None:
    if not _HOST.fullmatch(domain) or not valid_name(user):
        raise ValueError('Invalid Windows domain or account (use sAMAccountName without domain)')


def _call(action: str, *args: str) -> str:
    if os.name != 'nt':
        raise RuntimeError('Secure rollout requires Windows PowerShell 5.1 on the teacher PC')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                             '-ExecutionPolicy', 'Bypass', '-File', str(HELPER), action, *args],
                            capture_output=True, encoding='utf-8', errors='replace', timeout=120)
    if result.returncode:
        raise RuntimeError(f'Windows ACL {action} failed: {result.stderr.strip()} {result.stdout.strip()}')
    return result.stdout.strip()


@dataclass(frozen=True)
class Layout:
    pc: str
    root: str
    vm: str

    def __post_init__(self):
        if not _HOST.fullmatch(self.pc) or not _VM.fullmatch(self.vm):
            raise ValueError('Invalid PC or VM name')
        validate_root(self.root)

    @property
    def unc_root(self) -> str:
        return rf'\\{self.pc}\C$\{self.root[3:]}'

    @property
    def tools(self) -> str:
        return self.root + r'\tools'

    @property
    def staging(self) -> str:
        return self.root + r'\staging' + '\\' + self.vm

    @property
    def unc_tools(self) -> str:
        return self.unc_root + r'\tools'

    @property
    def unc_staging(self) -> str:
        return self.unc_root + r'\staging' + '\\' + self.vm

    @property
    def unc_vm(self) -> str:
        return self.unc_root + '\\' + self.vm

    @property
    def unc_disk(self) -> str:
        return self.unc_vm + '\\' + self.vm + '.vmdk'

    def resolve(self, domain: str, user: str) -> str:
        validate_account(domain, user)
        sid = _call('resolve', domain, user)
        if not _SID.fullmatch(sid):
            raise RuntimeError('Expected an individual domain account SID')
        return sid

    def _invoke(self, action: str, sid: str) -> str:
        if not _SID.fullmatch(sid):
            raise ValueError('Invalid domain account SID')
        return _call(action, self.pc, self.root, self.vm, sid)

    def initialize(self, sid: str) -> None:
        self._invoke('init', sid)
        self.check_privileged_files()

    def check_privileged_files(self) -> None:
        # The helper has already authenticated the parent directories. Never
        # write via a hard link/reparse point even inside a protected tree.
        for directory in (self.unc_tools, self.unc_staging):
            for path in Path(directory).iterdir():
                st = path.lstat()
                if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or
                        getattr(st, 'st_file_attributes', 0) & 0x400):
                    raise RuntimeError(f'Unexpected privileged file: {path}')

    def state(self, sid: str) -> str:
        state = self._invoke('state', sid)
        if state not in {'missing', 'empty', 'ready'}:
            raise RuntimeError(f'Unexpected VM state: {state!r}')
        return state

    def prepare_replace(self, sid: str) -> None:
        self._invoke('check-replace', sid)

    def publish(self, sid: str) -> None:
        self._invoke('publish', sid)
