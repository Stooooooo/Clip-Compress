"""Check the configured GitHub repository for a newer portable build."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import mkdtemp
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


VERSION = '1.39'
REPOSITORY = 'Stooooooo/Clip-Compress'
LEGACY_REPOSITORY = 'albinofro/Clip-Compress'
STAGE_PREFIX = '.clip-compress-update-'
STAGED_EXE = 'update.exe'
REPLACEMENT_EXE = 'replacement.exe'
BACKUP_EXE = 'previous.exe'


class UpdateError(Exception):
    pass


@dataclass(frozen=True)
class Update:
    version: str
    url: str
    digest: str
    size: int


def repository_slug(value):
    if not isinstance(value, str):
        return ''
    value = value.strip().rstrip('/')
    if value.startswith('https://github.com/'):
        value = value.removeprefix('https://github.com/')
    value = value.removesuffix('.git')
    if value.lower() == LEGACY_REPOSITORY.lower():
        return REPOSITORY
    if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+', value) and value.split('/')[1] not in ('.', '..'):
        return value
    return ''


def version_key(tag):
    if not isinstance(tag, str) or not re.fullmatch(r'v?[0-9]{1,6}\.[0-9]{1,6}(?:\.[0-9]{1,6})?', tag):
        raise UpdateError('GitHub release tags should look like v1.34.')
    parts = tuple(map(int, tag.removeprefix('v').split('.')))
    return parts if len(parts) == 3 else (*parts, 0)


def find_update(repository):
    repository = repository_slug(repository)
    if not repository:
        raise UpdateError('Set the GitHub update source first.')
    request = Request(f'https://api.github.com/repos/{repository}/releases/latest',
                      headers={'Accept': 'application/vnd.github+json',
                               'User-Agent': f'Clip-Compress/{VERSION}'})
    try:
        with urlopen(request, timeout=8) as response:
            release = json.loads(response.read(2_000_000))
    except HTTPError as error:
        if error.code == 404:
            raise UpdateError('No published release was found.') from error
        if error.code in (403, 429):
            raise UpdateError('GitHub is limiting update checks. Try again later.') from error
        raise UpdateError(f'GitHub returned an error ({error.code}).') from error
    except OSError as error:
        raise UpdateError('Could not reach GitHub. Try again later.') from error
    except ValueError as error:
        raise UpdateError('GitHub returned unreadable release information.') from error
    if not isinstance(release, dict):
        raise UpdateError('GitHub returned unreadable release information.')
    if release.get('draft') or release.get('prerelease'):
        raise UpdateError('No published stable release was found.')
    tag = release.get('tag_name')
    if version_key(tag) <= version_key(VERSION):
        return None

    version = tag.removeprefix('v')
    assets = release.get('assets') or []
    for name in ('Clip-Compress.exe', 'Clip Compress.exe', f'Clip Compress {version}.exe'):
        if not isinstance(assets, list):
            break
        for asset in assets:
            if not isinstance(asset, dict) or asset.get('name') != name or asset.get('state') != 'uploaded':
                continue
            expected = f'https://github.com/{repository}/releases/download/{tag}/{quote(name)}'
            actual = asset.get('browser_download_url')
            if isinstance(actual, str) and actual.lower() == expected.lower():
                digest, size = asset.get('digest'), asset.get('size')
                if (isinstance(digest, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
                        and type(size) is int and 0 < size <= 256*1024*1024):
                    return Update(version, expected, digest.removeprefix('sha256:'), size)
                raise UpdateError('GitHub has not provided a checksum for this EXE.')
    raise UpdateError('The latest release has no Clip Compress EXE attached.')


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urlsplit(newurl)
        if destination.scheme != 'https' or destination.hostname not in (
                'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'):
            raise UpdateError('GitHub redirected the EXE to an unexpected address.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def stage_update(update, target, cancelled, progress):
    stage = None
    try:
        if cancelled.is_set():
            return None
        stage = Path(mkdtemp(prefix=STAGE_PREFIX, dir=target.parent))
        pending = stage / STAGED_EXE
        request = Request(update.url, headers={'User-Agent': f'Clip-Compress/{VERSION}'})
        digest, size, percent = sha256(), 0, -1
        with build_opener(ReleaseRedirect()).open(request, timeout=12) as response, pending.open('xb') as file:
            while not cancelled.is_set():
                chunk = response.read(256*1024)
                if not chunk:
                    break
                if not size and not chunk.startswith(b'MZ'):
                    raise UpdateError('GitHub did not return a Windows EXE.')
                size += len(chunk)
                if size > update.size:
                    raise UpdateError('The download size did not match the release.')
                file.write(chunk)
                digest.update(chunk)
                current = size*100//update.size
                if current != percent:
                    progress(current)
                    percent = current
        if cancelled.is_set():
            return None
        if size != update.size or digest.hexdigest() != update.digest:
            raise UpdateError('The download did not match the release checksum.')
        ready, stage = pending, None
        return ready
    except (OSError, HTTPException) as error:
        raise UpdateError('Could not download the update. Check your connection and app folder.') from error
    finally:
        if stage:
            try:
                discard_stage(stage)
            except OSError:
                pass


def discard_stage(stage):
    if stage.is_symlink() or not stage.name.startswith(STAGE_PREFIX):
        return
    for name in (STAGED_EXE, REPLACEMENT_EXE, BACKUP_EXE):
        (stage / name).unlink(missing_ok=True)
    if stage.is_dir():
        stage.rmdir()


def spawn_exe(exe, *arguments):
    return subprocess.Popen([str(exe), *map(str, arguments)], cwd=exe.parent,
                            env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'})


def wait_for_process(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # The process has already ended.
            return
        raise UpdateError('Could not wait for Clip Compress to close.')
    try:
        if kernel.WaitForSingleObject(handle, 20000) != 0:
            raise UpdateError('Close the original Clip Compress window and try again.')
    finally:
        kernel.CloseHandle(handle)


def install_update(staged, original, old_pid, video=None):
    stage = staged.parent
    if (staged.name != STAGED_EXE or not stage.name.startswith(STAGE_PREFIX) or stage.is_symlink()
            or original.parent.resolve() != stage.parent.resolve() or original.suffix.lower() != '.exe'
            or original.is_symlink() or not original.is_file()):
        raise UpdateError('The update target is invalid.')
    wait_for_process(old_pid)
    replacement, backup = stage / REPLACEMENT_EXE, stage / BACKUP_EXE
    shutil.copyfile(staged, replacement)
    deadline = monotonic()+12
    while True:
        try:
            original.rename(backup)
            break
        except PermissionError:
            if monotonic() >= deadline:
                raise
            sleep(.12)
    try:
        replacement.replace(original)
        spawn_exe(original, '--updated-from', stage.name, os.getpid(), *([video] if video else []))
    except OSError:
        backup.replace(original)
        raise


def clean_installed_update(original, stage_name, helper_pid):
    if Path(stage_name).name != stage_name or not stage_name.startswith(STAGE_PREFIX):
        return
    stage = original.parent / stage_name
    try:
        wait_for_process(helper_pid)
        deadline = monotonic()+12
        while True:
            try:
                discard_stage(stage)
                return
            except PermissionError:
                if monotonic() >= deadline:
                    return
                sleep(.12)
    except (OSError, UpdateError):
        pass
