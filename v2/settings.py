"""Resolve the local Steam installation. No account or login data is needed."""
import ctypes
import json
import os
import re
import winreg
from pathlib import Path

APP_ID = "2399830"
GAME = "ARK Survival Ascended"
LABELS = {'game': '方舟安装目录', 'library': 'Steam 游戏库', 'steam': 'Steam 客户端目录',
          'cache': '补丁缓存目录', 'backup': '存档备份目录', 'record': 'Steam 安装记录'}
REASONS = {'relative': '请使用带盘符的绝对路径。', 'remote': '不支持网络路径，请使用本地磁盘。',
           'unavailable': '无法访问，请检查磁盘、权限或目录链接。', 'changed': '指向已变化，请保留恢复数据并重新检查。',
           'overlap': '不能位于游戏库或游戏目录内，请核对目录。', 'unsafe': '检测到无效路径或不安全的链接。',
           'missing': '未找到，请检查 Steam 库和安装位置。', 'ambiguous': '发现多份安装记录，请检查游戏库。'}

class PathIssue(RuntimeError):
    def __init__(self, role, reason):
        self.role, self.reason = role, reason
        super().__init__(LABELS[role] + ' · ' + REASONS[reason])

def check_drive(folder, role):
    if not folder.is_absolute():
        raise PathIssue(role, 'relative')
    if not re.fullmatch(r'[A-Za-z]:', folder.drive):
        raise PathIssue(role, 'remote')
    kind = ctypes.windll.kernel32.GetDriveTypeW(folder.anchor)
    if kind not in (2, 3, 6):  # removable, fixed, RAM disk
        raise PathIssue(role, 'remote' if kind == 4 else 'unavailable')

def local_folder(folder, role, *, create_later=False):
    """Resolve only the configured base directory. Never follow individual game files."""
    check_drive(folder, role)
    if any(os.path.isreserved(part) for part in folder.parts[1:] if part != '..'):
        raise PathIssue(role, 'unsafe')
    folder = Path(os.path.normpath(folder))
    try:
        existing = folder
        if create_later:
            while existing != existing.parent:
                try:
                    existing.lstat()  # broken junctions must not count as missing directories
                    break
                except FileNotFoundError:
                    existing = existing.parent
        target = existing.resolve(strict=True)
        check_drive(target, role)
        if not target.is_dir() or not target.samefile(existing) or target.resolve(strict=True) != target:
            raise PathIssue(role, 'unsafe')
        return target / folder.relative_to(existing)
    except (OSError, ValueError) as exc:
        raise PathIssue(role, 'unavailable') from exc


def client_path():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value = winreg.QueryValueEx(key, "SteamPath")[0]
        if Path(value).is_absolute():
            return Path(value)
    except OSError:
        pass
    return Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"


def find_game(client, *, diagnose=False):
    """Return the unique local library containing ARK. Refuse ambiguous installs."""
    libraries = {client}
    folders = client / "steamapps" / "libraryfolders.vdf"
    if folders.is_file():
        for value in re.findall(r'(?im)^\s*"path"\s+"([^"]+)"', folders.read_text(encoding="utf-8-sig")):
            path = Path(value.replace("\\\\", "\\"))
            if re.fullmatch(r"[a-zA-Z]:", path.drive) and path.is_absolute():
                libraries.add(path)
    candidates = set()
    for directory in libraries:
        apps = directory / 'steamapps'
        if (apps / f'appmanifest_{APP_ID}.acf').is_file():
            candidates.add(local_folder(apps, 'library'))
    # Keep imports usable for the isolated tests on machines without Steam.
    if len(candidates) != 1:
        if diagnose:
            raise PathIssue('library', 'ambiguous' if candidates else 'missing')
        return None
    return candidates.pop() / "common" / GAME


def resolve_paths(client, data, backup):
    steam = local_folder(client, 'steam')
    client_apps = local_folder(steam / 'steamapps', 'library', create_later=True)
    try:
        installation = find_game(steam, diagnose=True)
    except (OSError, UnicodeError) as exc:
        raise PathIssue('library', 'unavailable') from exc
    # The game alone may be redirected. The ACF stays in the original library.
    acf = installation.parents[1] / f'appmanifest_{APP_ID}.acf'
    root = local_folder(installation, 'game')
    home = local_folder(data, 'cache', create_later=True)
    backups = local_folder(backup, 'backup', create_later=True)
    if root == root.parent or steam.is_relative_to(root) or acf.is_relative_to(root):
        raise PathIssue('game', 'unsafe')
    if root != installation and not (root / 'ShooterGame').is_dir():
        raise PathIssue('game', 'missing')
    for role, folder in [('cache', home), ('backup', backups)]:
        if any(folder.is_relative_to(base) for base in (acf.parent, root, client_apps)):
            raise PathIssue(role, 'overlap')
    return steam, installation, root, acf, home, backups, client_apps

def validate_paths():
    if path_error:
        raise path_error
    current = resolve_paths(client_path(), data_dir, backup_dir)
    for role, before, after in zip(('steam','library','game','record','cache','backup','library'), paths, current, strict=True):
        if before != after:
            raise PathIssue(role, 'changed')
    if not (steam / 'steam.exe').is_file():
        raise PathIssue('steam', 'missing')
    try:
        if (acf.resolve(strict=True) != acf or acf.stat().st_nlink != 1 or
                not re.search(r'(?i)"installdir"\s+"ARK Survival Ascended"', acf.read_text(encoding='utf-8-sig'))):
            raise PathIssue('record', 'unsafe')
    except (OSError, UnicodeError) as exc:
        raise PathIssue('record', 'unavailable') from exc


def inspect_active_file(active_file, edition, app):
    if not os.path.lexists(active_file):
        return None
    try:
        if active_file.is_symlink() or active_file.resolve(strict=True) != active_file or active_file.stat().st_nlink != 1:
            return dict(edition=edition, app=app, job='', phase='invalid', backups='')
        info = json.loads(active_file.read_bytes())
    except (OSError, ValueError):
        return dict(edition=edition, app=app, job='', phase='invalid', backups='')
    if (not isinstance(info, dict) or not isinstance(info.get('job'), str)
            or not re.fullmatch(r'[0-9]+-[0-9]+(?:-r[1-9][0-9]{0,5})?', info['job'])
            or not isinstance(info.get('backups'), str) or not info['backups']):
        return dict(edition=edition, app=app, job='', phase='invalid', backups='')
    recovery = Path(info['backups']) / ('Patch-' + info['job']) / 'recovery'
    undo = recovery / 'undo'
    write = recovery / 'write'
    try:
        if (undo / 'transaction.json').exists() and not (undo / 'complete.json').exists():
            return dict(edition=edition, app=app, job=info['job'], phase='undo', backups=info['backups'])
        if (write / 'transaction.json').exists() and not (write / 'complete.json').exists():
            return dict(edition=edition, app=app, job=info['job'], phase='write', backups=info['backups'])
        if not (recovery / 'index.json').is_file():
            return dict(edition=edition, app=app, job=info['job'], phase='missing', backups=info['backups'])
    except OSError:
        return dict(edition=edition, app=app, job=info['job'], phase='missing', backups=info['backups'])
    return None


def peer_interrupted():
    peer_root = home / 'UniversalPreview'
    try:
        if (not os.path.lexists(peer_root) or peer_root.is_symlink()
                or peer_root.is_junction() or not peer_root.is_dir()):
            return None
        for file in sorted(peer_root.glob('[0-9]*/active.json')):
            app = file.parent.name
            if not app.isdecimal():
                continue
            found = inspect_active_file(file, 'universal', app)
            if found:
                return found
    except OSError:
        return dict(edition='universal', app='', job='', phase='invalid', backups='')
    return None


def configured():
    if not os.path.lexists(settings):
        return home / "no-project", backups / "no-project", ""
    try:
        if settings.resolve(strict=True) != settings or settings.stat().st_nlink != 1:
            raise PathIssue('cache','unsafe')
        s = json.loads(settings.read_bytes())
    except (OSError, ValueError) as exc:
        raise PathIssue('cache','unavailable') from exc
    if (not isinstance(s, dict) or not isinstance(s.get('job'), str) or not isinstance(s.get('hash'), str)
            or not re.fullmatch(r"[0-9]+-[0-9]+(?:-r[1-9][0-9]{0,5})?", s['job']) or not re.fullmatch("[0-9a-f]{64}", s['hash'])):
        raise PathIssue('cache', 'unsafe')
    if not isinstance(s.get('game'), str) or Path(s['game']) != root:
        raise PathIssue('game', 'changed')
    if not isinstance(s.get('backups'), str) or Path(s['backups']) != backups:
        raise PathIssue('backup', 'changed')
    if 'record' in s and (not isinstance(s['record'], str) or Path(s['record']) != acf):
        raise PathIssue('record', 'changed')
    work = home / s['job']
    recovery = backups / ('Patch-' + s['job']) / 'recovery'
    for role, folder in [('cache', work), ('backup', recovery)]:
        if local_folder(folder, role, create_later=True) != folder:
            raise PathIssue(role, 'unsafe')
    return work, recovery, s['hash']


data_dir = Path(os.environ['LOCALAPPDATA']) / 'ArkPatch'
backup_dir = Path(os.environ.get('ARKPATCH_BACKUPS') or data_dir / 'Backups')
path_error = None
try:
    paths = resolve_paths(client_path(), data_dir, backup_dir)
    steam, installation, root, acf, home, backups, client_apps = paths
    settings = home / 'active.json'
    workspace, vault, index_hash = configured()
except PathIssue as exc:
    # Keep imports usable without Steam. The bridge reports the failure before any command.
    path_error = exc
    installation = None
    steam = home = root = backups = workspace = vault = client_apps = Path(os.devnull)
    acf = settings = Path(os.devnull)
    index_hash = ''
cache = workspace / "patch-cache"
