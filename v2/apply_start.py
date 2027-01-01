from acf_state import read_steady_acf
from offline_engine import *
import winreg
from steam_blocks import steam,proc,steam_io,steam_elevated_mismatch,ELEVATED_STEAM_MSG

def wait_for_steam_exit():
    # Stay in the same worker through any Steam confirmation dialog.
    started=time.monotonic()
    last=-2
    while True:
        events.checkpoint()
        if not proc():
            time.sleep(1)
            if not proc():
                quiet()
                events.checkpoint()
                return
        elapsed=int(time.monotonic()-started)
        if elapsed>=900:
            raise events.Paused('等待 Steam 退出已满 15 分钟，已在写入前暂停。请退出客户端，缓存已齐时可直接继续。')
        if elapsed-last>=2:
            msg=(f'已等待 {elapsed} 秒。如 Steam 未自动退出，请直接右键右下角托盘「退出 Steam」，关闭后会自动继续写入。'
                 if elapsed>=10 else
                 f'已等待 {elapsed} 秒。请在 Steam 中确认退出，检测到关闭后自动继续。')
            events.progress('退出 Steam',msg,force=True)
            last=elapsed
        time.sleep(.5)

def safe_exit():
    if not proc():
        quiet()
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Valve\Steam') as key:
        check(int(winreg.QueryValueEx(key,'RunningAppID')[0])==0,'A Steam game is running')
    check(b'"arkascended.exe"' not in subprocess.check_output([str(Path(os.environ['SystemRoot'])/'System32'/'tasklist.exe'),'/FO','CSV','/NH'],creationflags=subprocess.CREATE_NO_WINDOW).lower(),'ARK is running')
    check(not steam_elevated_mismatch(),ELEVATED_STEAM_MSG)
    print('Requesting normal Steam shutdown',flush=True)
    si=subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow=subprocess.SW_HIDE
    subprocess.Popen([str(steam/'steam.exe'),'-shutdown'],cwd=steam,startupinfo=si,**steam_io())
    wait_for_steam_exit()

def start(*,repair_id=None):
    meta=audit()
    if (vault/'write'/'transaction.json').exists() and finish_interrupted_commit(meta):
        print('已恢复完整的版本记录。可手动启动 Steam。')
        return
    inspect_old(meta,read_steady_acf(acf))
    old=state(workspace/'old-verified.json',{})
    check(old.get('index')==index_hash and len(old['files'])==len(meta['files']),'precheck is incomplete')
    if not (vault/'write'/'transaction.json').exists():
        for row in meta['files']:
            name=row['name']
            check(statinfo(root/name)==old['files'][name],'file changed since verification: '+name)
    check(not list((acf.parent/'downloading'/'2399830').glob('**/*')),'another download in progress')
    if not (vault/'write'/'transaction.json').exists():
        from steam_manifest import parts
        def identity(m):
            return (m.get('appid'),m.get('game'),m['build'],m['target'],
                    sorted((d['depot'],d['oldId'],d['newId'],d['oldSize']) for d in m['depots']))
        expected=identity(meta)
        check(identity(parts())==expected,'Steam 的目标版本已变化，请重新检查')
    if (vault/'write'/'transaction.json').exists():quiet()
    else:
        events.progress('退出 Steam','不强制结束进程，请等待 Steam 退出',force=True)
        safe_exit()
        # A long exit confirmation gives Steam time to change the record.
        inspect_old(meta,read_steady_acf(acf))
        check(not list((acf.parent/'downloading'/'2399830').glob('**/*')),'another download in progress')
        check(identity(parts())==expected,'Steam 退出期间内容清单已变化，请重新检查。')
    print('Steam closed. Checking local files and cached blocks.',flush=True)
    run(repair_id=repair_id)
    print('Starting Steam to check new build',flush=True)
    try:
        subprocess.Popen([str(steam/'steam.exe'),'-silent'],cwd=steam,**steam_io())
    except OSError:
        print('写入已完成，请手动打开 Steam。')
if __name__=='__main__':start()
