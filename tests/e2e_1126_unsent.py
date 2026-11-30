"""11-26 端到端：消息停在 CLI 输入框里没发出时，左栏能认出来（标题用这条消息、标“未发出”），对话里能一键补发。
真实交互式 claude + 假网关（tests/fakegw.py）+ 测试服务（端口 47961）。

要复现“回车被补全菜单吃掉”，得关掉 server.py 里的 tail_mention_space（结尾 @路径补空格），所以只在副本里跑：
  rsync -a --exclude .run --exclude .venv --exclude native ~/claude-workbench/ /tmp/cwb-1126-wb/
  ln -s ~/claude-workbench/.venv /tmp/cwb-1126-wb/.venv
  副本里把 tail_mention_space 的返回改成 `return t`
运行（在副本里）：.venv/bin/python -I tests/e2e_1126_unsent.py stuck   # 造出“未发出”的对话后停下，可以开界面看
                  .venv/bin/python -I tests/e2e_1126_unsent.py finish  # 重启接管、补发、正常消息与排队消息不误报、请求头
清理：            .venv/bin/python -I tests/e2e_1126_unsent.py cleanup
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

os.environ.setdefault('CWB_E2E_PORT', '47961')
os.environ.setdefault('CWB_E2E_GW', '18811')
os.environ.setdefault('CWB_E2E_PROJ', '/tmp/cwb-1126-proj')
os.environ.setdefault('CWB_E2E_STATE', '/tmp/cwb-1126-e2e/state.json')
os.environ.setdefault('CWB_E2E_GWLOG', '/tmp/cwb-1126-e2e/gw/requests.jsonl')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e2e_lib as L  # noqa: E402
from e2e_lib import api, check, say, st_load, st_save, wait_until, alive, cmd_of  # noqa: E402

HOME = os.path.expanduser('~')
P = L.PROJ
WORK = os.path.dirname(os.environ['CWB_E2E_STATE'])
PY = os.path.join(L.ROOT, '.venv/bin/python')


def sess_of(sid):
    for p in api('projects').get('projects', []):
        for s in p.get('sessions', []):
            if s['sid'] == sid:
                return s
    return None


def draft_of(sid):
    st = L.runner_of(sid) or {}
    return st.get('draft') or ''


def setup():
    if os.path.realpath(L.ROOT) == os.path.realpath(os.path.join(HOME, 'claude-workbench')):
        sys.exit('只在副本里跑（见文件开头说明）')
    if "return t + ' ' if AT_TAIL_RE" in open(os.path.join(L.ROOT, 'server.py'), encoding='utf-8').read():
        sys.exit('副本里还没关掉 tail_mention_space，复现不了回车被补全菜单吃掉')
    os.makedirs(P, exist_ok=True)
    open(os.path.join(P, '方案B.pptx'), 'w').write('fake')
    d = st_load()
    gw = d.get('gw')
    if not (gw and alive(gw) and 'fakegw.py' in cmd_of(gw)):
        os.makedirs(os.path.dirname(L.GWLOG), exist_ok=True)
        lf = open(os.path.join(WORK, 'gw.out'), 'ab')
        p = subprocess.Popen([PY, '-I', os.path.join(L.ROOT, 'tests', 'fakegw.py'), str(L.GW), os.path.dirname(L.GWLOG)],
                             stdin=subprocess.DEVNULL, stdout=lf, stderr=lf, start_new_session=True)
        d['gw'] = p.pid
        st_save(d)
        time.sleep(0.8)
        say('假网关已启动', p.pid)
    if not L.ping().startswith('ok'):
        L.start_server()


def make_stuck(tag='未发出测试'):
    """新建对话，发一条以 @路径 结尾的消息（副本里没有补空格，回车被补全菜单吃掉），等它报未发出。"""
    sid = L.new_session()
    api('send', {'sid': sid, 'text': f'{tag} 参考图2完善第13页 @{os.path.join(os.path.realpath(P), "方案B.pptx")}'})
    return sid if wait_until(lambda: draft_of(sid), 15) else None


def stuck():
    setup()
    d = st_load()
    d['n0'] = len(L.gw_rows())
    st_save(d)
    sid = L.new_session()
    s = sess_of(sid)
    check(bool(s) and s['title'] == '新对话' and not s.get('unsent'), '新建、还没发消息：左栏是“新对话”，不标未发出')
    path = os.path.join(os.path.realpath(P), '方案B.pptx')
    text = f'未发出测试 参考图2完善第13页 @{path}'
    t0 = time.time()
    api('send', {'sid': sid, 'text': text})
    early = wait_until(lambda: draft_of(sid), 2.5, 0.2)
    check(not early, '宽限内（回车后 3 秒内）不报未发出，正常提交时不会闪')
    dr = wait_until(lambda: draft_of(sid), 15)
    check(bool(dr) and '未发出测试' in dr, f'回车被补全菜单吃掉后报未发出（{time.time() - t0:.1f}s）')
    check(not L.transcript(sid), '这时还没有记录文件')
    rows = [r for r in L.gw_rows()[d['n0']:] if r.get('has_tools') or r.get('tools')]
    check(not rows, '假网关没收到主对话请求')
    s = wait_until(lambda: (lambda x: x if x and x.get('unsent') else None)(sess_of(sid)), 5)
    check(bool(s) and s['title'].startswith('未发出测试'), f'左栏标题用这条消息、标未发出：{(s or {}).get("title")!r}')
    d = st_load()
    d['stuck'] = sid
    st_save(d)
    say('已造出未发出的对话', sid, '界面：', f'http://127.0.0.1:{L.PORT}/?t={L.token()}')


def finish():
    d = st_load()
    sid, n0 = d.get('stuck'), d.get('n0') or 0
    if not sid:
        sys.exit('先跑 stuck')
    old, new, dt = L.restart_server()
    say('测试服务已重启', old, '→', new, f'{dt:.1f}s')
    check(bool(wait_until(lambda: draft_of(sid), 15)), '重启后台后接管，仍报未发出（meta 还原）')
    # 复核 2：卡着的时候用旁问（代按键打命令）要先拦住，不能把输入框里的消息清掉
    r = api('send', {'sid': sid, 'text': '/btw 旁问测试'})
    check('没发出' in str(r.get('error') or ''), f'未发出时用旁问：拒绝并提示（{r.get("error")!r}）')
    check(bool(draft_of(sid)), '旁问被拒后，没发出的消息还在')
    r = api('send-draft', {'sid': sid})
    check(r.get('ok') is True, 'send-draft 返回 ok')
    ok = wait_until(lambda: L.transcript(sid) and not draft_of(sid), 30)
    check(bool(ok), '点“发送”后提交成功：有记录文件，未发出清掉')
    s = wait_until(lambda: (lambda x: x if x and not x.get('unsent') else None)(sess_of(sid)), 10)
    check(bool(s), '左栏不再标未发出')
    r = api('send-draft', {'sid': sid})
    check(r.get('ok') is False, '已经发出后再点 send-draft：返回 ok=False，不乱按回车')
    # 复核 1：卡着的时候又发一条新消息：先把旧的发出去，新的单独发，不拼成一条
    sid3 = make_stuck('旧消息卡住')
    check(bool(sid3), '又造出一个未发出的对话')
    n1 = len(L.gw_rows())
    api('send', {'sid': sid3, 'text': '第二条新消息'})
    ok = wait_until(lambda: any('第二条新消息' in (x.get('last') or '') for x in L.gw_rows()[n1:] if x.get('tools')), 30)
    rows = [x for x in L.gw_rows()[n1:] if x.get('tools')]
    old = [x for x in rows if 'pptx' in (x.get('last') or '')]
    new = [x for x in rows if '第二条新消息' in (x.get('last') or '')]
    check(bool(ok) and bool(old) and bool(new) and not any(x in new for x in old),
          f'旧消息先发、新消息单独发，没有拼成一条（旧 {len(old)} 次、新 {len(new)} 次）')
    check(rows and rows.index(old[0]) < rows.index(new[0]) if old and new else False, '顺序：旧的在前')
    check(bool(wait_until(lambda: not draft_of(sid3), 10)), '两条都发出后不再报未发出')
    # 普通消息：不误报
    sid2 = L.new_session()
    api('send', {'sid': sid2, 'text': '普通消息不该报未发出'})
    time.sleep(5)
    check(not draft_of(sid2) and bool(L.transcript(sid2)), '普通消息：直接提交，不报未发出')
    # 回复进行中再发一条（CLI 排进队列，输入框清空）：不误报
    wait_until(lambda: not (L.runner_of(sid2) or {}).get('busy'), 20)
    api('send', {'sid': sid2, 'text': 'SLOWTEST:10 慢回复'})
    check(bool(wait_until(lambda: (L.runner_of(sid2) or {}).get('busy'), 10)), '慢回复进行中')
    api('send', {'sid': sid2, 'text': '回复进行中排队的消息'})
    time.sleep(5)
    check(not draft_of(sid2), '回复进行中发的消息排进队列：不报未发出')
    L.ua_check(n0)
    say('全部通过' if not L.FAIL else f'失败 {len(L.FAIL)} 项：' + '；'.join(L.FAIL))


def cleanup():
    """结束自己建的 CLI、测试服务、ptyd、假网关（都按 PID 核对命令行），测试会话记录移到废纸篓。"""
    d = st_load()
    sids = d.get('sids', [])
    if L.ping().startswith('ok'):
        for s in sids:
            try:
                api('stop', {'sid': s})
            except Exception:
                pass
        time.sleep(3)
    L.stop_server()
    pp = L.kill_ptyd(signal.SIGTERM)
    if pp:
        wait_until(lambda: not alive(pp), 10)
        say('测试 ptyd 已结束', pp)
    gw = d.get('gw')
    if gw and alive(gw) and 'fakegw.py' in cmd_of(gw):
        os.kill(gw, signal.SIGTERM)
        say('假网关已结束', gw)
    trash = os.path.join(HOME, '.Trash', 'cwb-1126-' + time.strftime('%H%M%S'))
    n = 0
    for s in sids:
        for p in (os.path.join(L.PROJ_DIR, s + '.jsonl'), os.path.join(L.PROJ_DIR, s),
                  os.path.join(HOME, '.claude', 'session-env', s), os.path.join(HOME, '.claude', 'file-history', s)):
            if os.path.lexists(p):
                os.makedirs(trash, exist_ok=True)
                shutil.move(p, os.path.join(trash, os.path.basename(os.path.dirname(p)) + '__' + os.path.basename(p)))
                n += 1
    say('测试会话记录已移到废纸篓', len(sids), '个会话，', n, '项')
    d['sids'], d['gw'], d['stuck'] = [], None, None
    st_save(d)


if __name__ == '__main__':
    {'stuck': stuck, 'finish': finish, 'cleanup': cleanup}[sys.argv[1] if len(sys.argv) > 1 else 'stuck']()
    if L.FAIL:
        sys.exit(1)
