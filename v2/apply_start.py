from offline_engine import *
import winreg
from steam_blocks import steam,proc,steam_io

def wait_for_steam_exit(timeout=180):
    started=time.monotonic()
    last=-1
    while proc():
        elapsed=int(time.monotonic()-started)
        if elapsed>=timeout:
            raise RuntimeError('Steam 仍在运行。请在 Steam 中确认退出，任务尚未开始写入。')
        if elapsed==0 or elapsed-last>=2:
            events.progress('退出 Steam','正在等待 Steam 退出。若出现确认窗口，请在 Steam 中确认退出。',elapsed,timeout,force=True,can_pause=False)
            last=elapsed
        time.sleep(.5)
    quiet()
def safe_exit():
    if not proc():return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Valve\Steam') as key:
        check(int(winreg.QueryValueEx(key,'RunningAppID')[0])==0,'A Steam game is running')
    check(b'"arkascended.exe"' not in subprocess.check_output([str(Path(os.environ['SystemRoot'])/'System32'/'tasklist.exe'),'/FO','CSV','/NH'],creationflags=subprocess.CREATE_NO_WINDOW).lower(),'ARK is running')
    print('Requesting normal Steam shutdown',flush=True)
    si=subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow=subprocess.SW_HIDE
    subprocess.Popen([str(steam/'steam.exe'),'-shutdown'],cwd=steam,startupinfo=si,**steam_io())
    wait_for_steam_exit()
def start():
    meta=audit()
    if (vault/'write'/'transaction.json').exists() and finish_interrupted_commit(meta):
        print('已恢复完整的版本记录。可手动启动 Steam。')
        return
    inspect_old(meta,acf.read_bytes())
    old=state(workspace/'old-verified.json',{})
    check(old.get('index')==index_hash and len(old['files'])==len(meta['files']),'precheck is incomplete')
    if not (vault/'write'/'transaction.json').exists():
        for row in meta['files']:
            name=row['name']
            check(statinfo(root/name)==old['files'][name],'file changed since verification: '+name)
    check(not list((acf.parent/'downloading'/'2399830').glob('**/*')),'another download in progress')
    if not (vault/'write'/'transaction.json').exists():
        from steam_manifest import parts
        current=parts()
        check(meta['target']==current['target'] and [(d['depot'],d['newId']) for d in meta['depots']]==[(d['depot'],d['newId']) for d in current['depots']],'Steam 的目标版本已变化，请重新检查')
    if (vault/'write'/'transaction.json').exists():quiet()
    else:
        events.progress('退出 Steam','不强制结束进程，请等待 Steam 退出',force=True)
        safe_exit()
    print('Steam closed. Checking local files and cached blocks.',flush=True)
    run()
    print('Starting Steam to check new build',flush=True)
    try:
        subprocess.Popen([str(steam/'steam.exe'),'-silent'],cwd=steam,**steam_io())
    except OSError:
        print('写入已完成，请手动打开 Steam。')
if __name__=='__main__':start()
