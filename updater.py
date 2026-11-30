# 11-30：设置 → 关于 →“工作台版本”的“检查更新 / 更新”：从 GitHub 拉最新版，和本机改动三方合并后重启后台服务。
#
# 两种安装：
#   1. 从 GitHub 克隆的（程序目录里有 .git）：直接用这个仓库；拉取地址用 origin（GitHub 的 SSH 地址换成 https，免得要钥匙）。
#      只自动提交已跟踪文件的改动（add -u），不把没跟踪的文件提交进用户的分支；不在分支上（游离 HEAD）、有没做完的合并 / 变基 /
#      还原 / 二分查找时不更新。
#   2. 不是 git 仓库的（安装包、手工拷贝、本机正式目录）：第一次检查时“接入”——在 .run/update-git 建一个只给更新用的 git 目录
#      （工作区就是程序目录，不在程序目录里放 .git），拉下 GitHub 的提交，挑和本机文件差异最小的提交当起点，
#      本机多出来的改动记成一个“本机改动”提交；GitHub 有、本机缺的文件补回来（不记成本机删除，免得以后 GitHub 改这些文件时冲突）。
#      README.md 和 tests/ 设成“两边都改过时保留本机的”（本机的说明文档、测试常和发布版不同），其余文件照常三方合并。
#
# 更新（update-apply，在后台线程里做，前端轮询 update-state 的 job；WKWebView 的长请求可能被切断）：
#   1. 只合并检查时看到的那个提交（target），检查之后 GitHub 又有新提交就要求重新检查；上一次更新还没生效（等重启）时不再更新；
#   2. 先用“工作区 + 索引”的快照预演合并（merge-tree），有冲突就什么都不做（也不提交），列出冲突文件；
#   3. 没冲突才把本机没提交的改动提交成“本机改动（更新前自动保存）”，什么都不丢；
#   4. 要变的文件（含新增路径上已有的被忽略文件）先拷到 .run/bak-MMDD-update-<提交>（关于页“备份”里能看到），里面写了回退方法；
#   5. 合并后检查所有 .py 能不能编译、改过的网页 JS（有 node 时）能不能解析，requirements.txt 变了就装依赖；
#      合并之后任何一步出错都退回更新前（退回前工作区又被改过就先把改动存到 refs/cwb/rescue-*）；
#   6. 后台代码变了就重启后台服务（restart_when_idle.py --server-now，CLI 在 ptyd 里不受影响；ptyd.py 变了就等所有对话空闲再重启），
#      同时起一个看守进程：新服务起不来（ping 和核心接口 projects 都要通）就自动退回更新前，再用旧代码拉起；只改了网页就让页面重新加载。
#      看守退回前核对现场：程序目录在等待期间又被提交过（HEAD 不是这次合并的结果）就不退回，只标“失败”。
#   7. native/ 变了要重新编译 App 才生效：关于页出现“重新编译 App”（update-app），编好替换 ~/Applications/风洞三叶.app 并重开。
#   更新、编译 App 进行中时“重启后台服务”会被拦住（register 里包了一层）。
import os, re, json, time, shutil, subprocess, threading

NS = {}
UPSTREAM = os.environ.get('CWB_UPDATE_REPO') or 'https://github.com/firstlightwcx/pty-cli-workbench.git'  # 环境变量只在测试里设
BRANCH = 'main'
UP_REF = 'refs/cwb/upstream'
FETCH_TTL = 600  # 10 分钟内拉过就不再联网（“检查更新”按钮强制拉）
EXCLUDE = ('/.run/', '/.venv/', '/data/', '/config.json', '/.bak/', '__pycache__/', '*.pyc', '*.pyo', '.DS_Store', '*.app/')
KEEP_LOCAL = ('README.md', 'tests/**')  # 说明文档和测试只给开发用，两边都改过时保留本机的，不挡更新
GIT_CFG = ['-c', 'user.name=风洞三叶', '-c', 'user.email=cwb@localhost', '-c', 'commit.gpgsign=false',
           '-c', 'core.hooksPath=/dev/null', '-c', 'merge.ours.driver=true', '-c', 'core.quotepath=false',
           '-c', 'core.autocrlf=false', '-c', 'gc.auto=0', '-c', 'maintenance.auto=false',
           '-c', 'http.lowSpeedLimit=1000', '-c', 'http.lowSpeedTime=30']
BUNDLE_ID = 'local.claude-workbench'
GUARD_LIMIT = 4 * 3600 + 1800  # 看守等旧服务结束的上限：restart_when_idle 最多等 2 小时空闲 + 2 小时 Codex / Antigravity
LOCK = threading.Lock()  # 检查、更新、编译 App 互斥
ST = {'busy': '', 'fetchAt': 0.0}
JOB = {}  # 后台任务：kind、stage、done、ok、res、err、t0


class UpErr(ValueError):
    pass


class GitFail(Exception):
    def __init__(self, args, p):
        self.args_, self.code, self.err = args, p.returncode, (p.stderr or p.stdout or '').strip()
        super().__init__('git %s 失败（%s）：%s' % (' '.join(args[:2]), p.returncode, self.err[-400:]))


def register(ns):
    global NS
    NS = ns
    ns['API'].update({'update-check': api_update_check, 'update-apply': api_update_apply,
                      'update-app': api_update_app, 'update-state': api_update_state})
    orig = ns['API'].get('restart-service')
    if orig:
        def restart_guarded(b):
            if ST['busy'] in ('apply', 'app'):
                raise UpErr('正在更新工作台，更新完会自动重启后台服务，请稍等')
            return orig(b)
        ns['API']['restart-service'] = restart_guarded


def ROOT():
    return NS['ROOT']


def RUN():
    return NS['RUN_DIR']


def log(*a):
    try:
        NS['log']('更新', *a)
    except Exception:
        pass


def login_env():
    return dict(NS.get('LOGIN_ENV') or {}) or dict(os.environ)


def state_path():
    return os.path.join(RUN(), 'update-state.json')


def load_state():
    try:
        with open(state_path(), encoding='utf-8') as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(_new=None, **kw):
    """_new：整份换掉（新的一次更新）；否则在原来的上面改几项。"""
    st = dict(_new) if _new is not None else load_state()
    st.update(kw)
    tmp = state_path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, state_path())
    return st


def ok_xcode():
    """没装 Xcode 命令行工具时，/usr/bin/git、/usr/bin/swiftc 只是会弹安装框的壳。"""
    try:
        return subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


def find_bin(name):
    if os.name == 'nt':
        return shutil.which(name, path=login_env().get('PATH') or '') or shutil.which(name)
    cands = [shutil.which(name, path=login_env().get('PATH') or '') or '', '/opt/homebrew/bin/' + name, '/usr/local/bin/' + name, '/usr/bin/' + name]
    for p in cands:
        if p and os.access(p, os.X_OK):
            if p.startswith('/usr/bin/') and not ok_xcode():
                continue
            return p
    return None


def brief(e):
    """git 的报错换成能看懂的一句话。"""
    s = getattr(e, 'err', '') or str(e)
    if re.search(r'Could not resolve host|nodename nor servname', s):
        return '连不上 GitHub（域名解析失败），请检查网络或代理'
    if re.search(r'Failed to connect|Connection (timed out|refused|reset)|Operation timed out|unable to access|SSL', s):
        return '连不上 GitHub，请检查网络或代理'
    if re.search(r'Repository not found|not found', s, re.I):
        return 'GitHub 上找不到这个仓库'
    if re.search(r'would be overwritten', s):
        files = re.findall(r'^\t(.+)$', s, re.M)
        return '本机有同名的未跟踪文件会被覆盖：' + '、'.join(files[:6])
    last = [l for l in s.splitlines() if l.strip()]
    return (last[-1] if last else s)[-300:]


def gh_label(url):
    m = re.search(r'github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?$', url or '')
    return 'github.com/' + m.group(1) if m else (url or '')


def shq(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


class Repo:
    def __init__(self):
        self.root = ROOT()
        self.bin = find_bin('git')
        if not self.bin:
            raise UpErr('没有找到 git：先在终端运行 xcode-select --install 安装命令行工具')
        own = os.path.join(self.root, '.git')
        self.cloned = os.path.lexists(own)  # .git 可能是文件（worktree、--separate-git-dir）
        env = {k: v for k, v in login_env().items() if not k.startswith('GIT_')}
        env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', LC_ALL='en_US.UTF-8', LANG='en_US.UTF-8')
        self.env = env
        if self.cloned:
            self.gd = self.out('rev-parse', '--absolute-git-dir', check=False) or own
        else:
            self.gd = os.path.join(RUN(), 'update-git')
            env.update(GIT_DIR=self.gd, GIT_WORK_TREE=self.root)
        self.addmode = '-u' if self.cloned else '-A'

    def genv(self):
        """看守进程回退时用的 git 环境（只有接入的安装才要指定 GIT_DIR）。"""
        return {} if self.cloned else {'GIT_DIR': self.gd, 'GIT_WORK_TREE': self.root}

    def run(self, *args, timeout=60, check=True, env=None):
        e = dict(self.env)
        e.update(env or {})
        p = subprocess.run([self.bin, *GIT_CFG, *args], cwd=self.root, env=e, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        if check and p.returncode != 0:
            raise GitFail(list(args), p)
        return p

    def out(self, *a, **k):
        return self.run(*a, **k).stdout.strip()

    def ok(self, *a, **k):
        return self.run(*a, check=False, **k).returncode == 0

    def ready(self):
        return os.path.isdir(self.gd) and self.ok('rev-parse', '--verify', '-q', 'HEAD')

    def head(self):
        return self.out('rev-parse', 'HEAD')

    def url(self):
        if self.cloned:
            u = self.out('config', '--get', 'remote.origin.url', check=False)
            m = re.match(r'^(?:git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$', u)
            if m:
                return 'https://github.com/%s.git' % m.group(1)
            if u:
                return u
        return UPSTREAM

    def fetch(self):
        try:
            self.run('fetch', '--no-tags', '--quiet', self.url(), '+refs/heads/%s:%s' % (BRANCH, UP_REF), timeout=150)
        except subprocess.TimeoutExpired:
            raise UpErr('连接 GitHub 超时，请检查网络或代理后再试')
        except GitFail as e:
            raise UpErr('检查更新失败：' + brief(e))
        ST['fetchAt'] = time.time()

    def commit(self, msg):
        self.run('commit', '-q', '--no-verify', '--allow-empty-message', '-m', msg)

    def snapshot(self):
        """“索引 + 工作区”当前内容（按忽略规则）对应的 tree，用临时索引算，不动真正的索引。
        临时索引从真正的索引拷来，强行加进索引、还没提交的文件也算在内。返回 (tree, 是否和 HEAD 不同)。"""
        idx = os.path.join(RUN(), 'update-index.tmp')
        try:
            os.remove(idx)
        except OSError:
            pass
        e = {'GIT_INDEX_FILE': idx}
        try:
            real = os.path.join(self.gd, 'index')
            if os.path.isfile(real):
                shutil.copy2(real, idx)
            else:
                self.run('read-tree', 'HEAD', env=e)
            self.run('add', self.addmode, env=e, timeout=120)
            tree = self.out('write-tree', env=e)
        finally:
            try:
                os.remove(idx)
            except OSError:
                pass
        return tree, tree != self.out('rev-parse', 'HEAD^{tree}')

    def preview(self, ours, theirs):
        """预演合并：返回 (合并后的 tree, 冲突文件)。"""
        p = self.run('merge-tree', '--write-tree', '--name-only', '--no-messages', ours, theirs, check=False, timeout=120)
        lines = [l for l in p.stdout.splitlines() if l.strip()]
        if p.returncode not in (0, 1) or not lines:
            raise GitFail(['merge-tree'], p)
        return lines[0], (lines[1:] if p.returncode == 1 else [])

    def info(self, rev):
        sha, t, au, subj = self.out('log', '-1', '--format=%H%x1f%ct%x1f%an%x1f%s', rev).split('\x1f', 3)
        return {'sha': sha, 'short': sha[:7], 't': int(t), 'author': au, 'subject': subj}

    def blocked(self):
        """克隆安装里有没做完的操作、不在分支上时不更新。"""
        for f, what in (('MERGE_HEAD', '合并'), ('rebase-merge', '变基'), ('rebase-apply', '变基'), ('CHERRY_PICK_HEAD', '拣选'),
                        ('REVERT_HEAD', '还原'), ('BISECT_LOG', '二分查找'), ('sequencer', '拣选或还原')):
            if os.path.exists(os.path.join(self.gd, f)):
                return '程序目录的仓库里有没做完的%s，先在终端处理（git status 查看）' % what
        if self.out('ls-files', '-u'):
            return '程序目录的仓库里有没解决的冲突，先在终端处理（git status 查看）'
        if self.cloned and not self.ok('symbolic-ref', '-q', 'HEAD'):
            return '程序目录的仓库现在不在分支上（游离 HEAD），先切回分支再更新'
        return ''

    def adopt(self):
        """不是 git 仓库的安装第一次检查更新：在 .run/update-git 接入 GitHub 的历史（见文件头）。"""
        tmp = self.gd + '.new'
        shutil.rmtree(tmp, ignore_errors=True)
        gd = self.gd
        self.gd = tmp
        self.env['GIT_DIR'] = tmp
        try:
            self.run('init', '-q')
            self.run('symbolic-ref', 'HEAD', 'refs/heads/main')
            os.makedirs(os.path.join(tmp, 'info'), exist_ok=True)
            with open(os.path.join(tmp, 'info', 'exclude'), 'a', encoding='utf-8') as f:
                f.write('\n# 风洞三叶：运行时文件不参与更新\n' + '\n'.join(EXCLUDE) + '\n')
            with open(os.path.join(tmp, 'info', 'attributes'), 'w', encoding='utf-8') as f:
                f.write('# 风洞三叶：两边都改过时保留本机的\n' + ''.join('%s merge=ours\n' % p for p in KEEP_LOCAL))
            self.fetch()
            self.run('add', '-A', timeout=120)  # 索引 ← 本机文件
            best, score = None, None
            for c in self.out('rev-list', '--max-count=200', UP_REF).split():
                s = 0
                for l in self.out('diff', '--cached', '--numstat', '--no-renames', c).splitlines():
                    a, d = (l.split('\t') + ['', ''])[:2]
                    s += (int(a) if a.isdigit() else 200) + (int(d) if d.isdigit() else 200)
                if score is None or s < score:
                    best, score = c, s
            if not best:
                raise UpErr('GitHub 上的仓库是空的')
            self.run('update-ref', 'refs/heads/main', best)
            self.run('read-tree', best)  # 索引 ← 起点
            missing = [f for f in self.out('ls-files', '--deleted', '-z').split('\0') if f]
            for i in range(0, len(missing), 200):
                self.run('--literal-pathspecs', 'checkout', best, '--', *missing[i:i + 200])
            self.run('add', '-A', timeout=120)
            local = not self.ok('diff', '--cached', '--quiet', 'HEAD')
            if local:
                self.commit('本机改动（接入 GitHub 更新时保存，起点 %s）' % best[:7])
            with open(os.path.join(tmp, 'cwb-adopt.json'), 'w', encoding='utf-8') as f:
                json.dump({'at': time.time(), 'base': best, 'score': score, 'restored': missing}, f, ensure_ascii=False)
            shutil.rmtree(gd, ignore_errors=True)
            os.replace(tmp, gd)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            self.gd, self.env['GIT_DIR'] = gd, gd
            raise
        self.gd, self.env['GIT_DIR'] = gd, gd
        log('接入 GitHub 更新：起点', best[:7], '差异行数', score, '补回发布版文件', missing, '本机改动', local)
        return {'base': best[:7], 'restored': missing[:50], 'local': local}


# ---------------------------------------------------------------- 检查
def effects(files):
    """这次要变的文件会影响什么：后台代码（要重启服务）、ptyd（要等空闲）、网页、App 外壳、依赖、技能。"""
    return {
        'server': any(f.endswith('.py') and not f.startswith(('tests/', 'skills/')) for f in files),
        'ptyd': 'ptyd.py' in files,
        'static': any(f.startswith('static/') for f in files),
        'native': any(f.startswith('native/') for f in files),
        'deps': 'requirements.txt' in files,
        'skills': any(f.startswith('skills/') for f in files),
    }


def status(g):
    head = g.head()
    up = g.out('rev-parse', '--verify', '-q', UP_REF, check=False)
    res = {'mode': 'clone' if g.cloned else 'adopted', 'repo': gh_label(g.url()), 'checkedAt': ST['fetchAt'] or None}
    if not up:
        raise UpErr('还没有从 GitHub 拉取过，请点“检查更新”')
    base = g.out('merge-base', head, up, check=False)
    if not base:
        raise UpErr('本机代码和 %s 没有共同的历史，没法自动更新' % res['repo'])
    tree, dirty = g.snapshot()
    behind = int(g.out('rev-list', '--count', '%s..%s' % (head, up)) or 0)
    res.update(current=g.info(base), latest=g.info(up), target=up, behind=behind, dirty=dirty,
               commitsNew=int(g.out('rev-list', '--count', '--no-merges', '%s..%s' % (head, up)) or 0),
               local=bool(dirty or int(g.out('rev-list', '--count', '--no-merges', '%s..%s' % (up, head)) or 0)))
    if behind:
        commits = []
        for l in g.out('log', '--no-merges', '--max-count=50', '--format=%h%x1f%an%x1f%ct%x1f%s', '%s..%s' % (head, up)).splitlines():
            sha, au, t, subj = (l.split('\x1f', 3) + ['', '', '0', ''])[:4]
            commits.append({'short': sha, 'author': au, 't': int(t or 0), 'subject': subj})
        ours = g.out('commit-tree', tree, '-p', head, '-m', '本机未提交的改动（预演用）') if dirty else head
        merged, conflicts = g.preview(ours, up)
        files = [f for f in g.out('diff', '--name-only', '--no-renames', ours, merged).splitlines() if f]
        res.update(commits=commits, conflicts=conflicts, files=files[:200], nfiles=len(files), effects=effects(files),
                   blocked=g.blocked())
    return res


def api_update_check(b):
    if not LOCK.acquire(timeout=0.5):
        return {'busy': ST['busy'] or 'check', 'state': state_view()}
    try:
        ST['busy'] = 'check'
        g = Repo()
        adopted = None
        if not g.ready():
            if g.cloned:
                raise UpErr('程序目录的 git 仓库还没有任何提交，没法自动更新')
            adopted = g.adopt()
        elif b.get('force') or time.time() - ST['fetchAt'] > FETCH_TTL or not g.ok('rev-parse', '--verify', '-q', UP_REF):
            g.fetch()
        res = status(g)
        if adopted:
            res['adopted'] = adopted
        res['state'] = state_view()
        return res
    except subprocess.TimeoutExpired:
        raise UpErr('git 操作超时，请稍后再试')
    except GitFail as e:
        log('检查更新出错', e)
        raise UpErr('检查更新失败：' + brief(e))
    finally:
        ST['busy'] = ''
        LOCK.release()


# ---------------------------------------------------------------- 更新
def backup(g, before, up, changes):
    """要被改、被删的文件拷一份；新增的路径上本来就有文件（被忽略的）也拷一份；新增的记在 new-files.txt；写明回退方法。"""
    d = os.path.join(RUN(), 'bak-%s-update-%s' % (time.strftime('%m%d'), up[:7]))
    if os.path.exists(d):
        d += time.strftime('-%H%M%S')
    os.makedirs(d)
    new = []
    for st, path in changes:
        src = os.path.join(g.root, path)
        if st == 'A':
            new.append(path)
        if os.path.isfile(src) and not os.path.islink(src):
            dst = os.path.join(d, path)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    with open(os.path.join(d, 'new-files.txt'), 'w', encoding='utf-8') as f:
        f.write(''.join(p + '\n' for p in new))
    envs = ''.join('%s=%s ' % (k, shq(v)) for k, v in g.genv().items())
    with open(os.path.join(d, '回退说明.txt'), 'w', encoding='utf-8') as f:
        f.write('这次更新：%s → GitHub %s（%s）\n\n' % (before[:7], up[:7], time.strftime('%Y-%m-%d %H:%M')) +
                '回退到更新前，在终端运行：\n  cd %s && %sgit reset --hard %s\n' % (shq(g.root), envs, before) +
                '然后在“设置 → 关于”里点“重启后台服务”。\n\n'
                '也可以手工回退：把本文件夹里的文件拷回程序目录，再删掉 new-files.txt 里列出的文件（本文件夹里有同名备份的除外，拷回即可）。\n')
    with open(os.path.join(d, 'info.json'), 'w', encoding='utf-8') as f:
        json.dump({'before': before, 'target': up, 'at': time.time(), 'changes': changes}, f, ensure_ascii=False)
    return d


COMPILE = r'''
import sys
bad = []
for f in sys.argv[1:]:
    try:
        with open(f, 'rb') as fh:
            compile(fh.read(), f, 'exec')
    except SyntaxError as e:
        bad.append('%s 第 %s 行：%s' % (f, e.lineno, e.msg))
    except Exception as e:
        bad.append('%s：%s' % (f, e))
print('\n'.join(bad))
sys.exit(1 if bad else 0)
'''


def code_check(g, changed):
    """全部 .py 编译一遍；改过的网页 JS 有 node 时解析一遍。返回出错说明（空＝通过）。"""
    files = [f for f in g.out('ls-files', '*.py').splitlines() if f and not f.startswith('tests/')]
    p = subprocess.run([NS['PY'], '-I', '-c', COMPILE, *files], cwd=g.root, capture_output=True, text=True, timeout=300)
    if p.returncode:
        return (p.stdout.strip() or p.stderr.strip())[-600:]
    js = [f for f in changed if f.startswith('static/') and f.endswith('.js') and os.path.isfile(os.path.join(g.root, f))]
    node = find_bin('node') if js else None
    for f in js if node else []:
        p = subprocess.run([node, '--check', f], cwd=g.root, capture_output=True, text=True, timeout=60)
        if p.returncode:
            return '%s：%s' % (f, (p.stderr.strip().splitlines() or ['语法错误'])[-1][-300:])
    return ''


def rescue(g, why):
    """退回前工作区又被改过：先把“索引 + 工作区”存成 refs/cwb/rescue-时间，退回后还能找回。返回引用名（没改过返回空）。"""
    tree, dirty = g.snapshot()
    if not dirty:
        return ''
    c = g.out('commit-tree', tree, '-p', g.head(), '-m', '退回前存下的改动：%s' % why)
    ref = 'refs/cwb/rescue-%s' % time.strftime('%m%d-%H%M%S')
    g.run('update-ref', ref, c)
    log('退回前存下工作区的改动到', ref)
    return ref


def rollback(g, before, why):
    """合并之后出错：退回更新前。HEAD 已经不是 before（合并了）或者有没做完的合并时才动工作区。"""
    log('退回更新前', before[:7], str(why)[-300:])
    merging = os.path.exists(os.path.join(g.gd, 'MERGE_HEAD'))
    if g.head() == before and not merging:
        return ''
    if merging:
        g.run('merge', '--abort', check=False)
    ref = rescue(g, why) if g.head() != before else ''
    g.run('reset', '-q', '--hard', before)
    return ref


def sync_skill(g, before):
    """skills/claude-workbench-ui 变了：~/.claude/skills 里的那份和更新前的一样（用户没改过）才跟着换，否则不动。"""
    name = 'claude-workbench-ui'
    dst = os.path.join(NS.get('HOME') or os.path.expanduser('~'), '.claude', 'skills', name)
    if not os.path.isdir(dst):
        return ''
    for rel in g.out('ls-tree', '-r', '--name-only', before, 'skills/' + name).splitlines():
        p = os.path.join(dst, rel[len('skills/' + name) + 1:])
        old = g.run('show', '%s:%s' % (before, rel), check=False).stdout
        try:
            with open(p, encoding='utf-8') as f:
                if f.read() != old:
                    return '你改过 ~/.claude/skills/%s，没有覆盖' % name
        except OSError:
            return '你改过 ~/.claude/skills/%s，没有覆盖' % name
    src = os.path.join(g.root, 'skills', name)
    if os.path.isdir(src):
        shutil.rmtree(dst)
        shutil.copytree(src, dst)
        return '已同步 ~/.claude/skills/%s' % name
    return ''


# 看守进程：等旧服务结束，新服务起不来（含自己拉一次）就退回更新前再拉起。代码在内存里，不受这次合并影响。
# 退回前核对：HEAD 还是这次合并的结果才退回（等待期间又提交过、又更新过就不动，只标失败）；工作区有改动先存到 refs/cwb/rescue-*。
GUARD = r'''
import os, sys, json, time, subprocess, urllib.request
if os.fork():
    os._exit(0)
os.setsid()
C = json.loads(sys.argv[1])
LOG = open(C['log'], 'a', buffering=1)
def log(*a):
    print(time.strftime('%m-%d %H:%M:%S'), *a, file=LOG)
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def ping():
    try:
        with op.open('http://127.0.0.1:%d/ping' % C['port'], timeout=3) as r:
            return r.read().decode().startswith('ok')
    except Exception:
        return False
def core_ok():
    """核心接口也要通：带令牌调 projects（左栏列表），500 之类算没起来。"""
    try:
        tok = open(os.path.join(C['root'], '.run', 'token-%d' % C['port'])).read().strip()
        req = urllib.request.Request('http://127.0.0.1:%d/api/projects' % C['port'], data=b'{}', method='POST',
                                     headers={'X-Token': tok, 'Content-Type': 'application/json'})
        with op.open(req, timeout=20) as r:
            return r.status == 200 and isinstance(json.loads(r.read()), dict)
    except Exception as e:
        log('看守：核心接口不通', repr(e)[:200])
        return False
def healthy():
    for _ in range(3):
        if ping() and core_ok():
            return True
        time.sleep(3)
    return False
def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
def setst(**kw):
    try:
        st = json.load(open(C['state'], encoding='utf-8'))
    except Exception:
        st = {}
    if st.get('target') != C['target']:
        return
    st.update(kw)
    with open(C['state'] + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(C['state'] + '.tmp', C['state'])
def wait(sec):
    t = time.time()
    while time.time() - t < sec:
        if ping():
            return True
        time.sleep(1)
    return False
env = dict(os.environ)
env.update(C['genv'])
def git(*a, **k):
    return subprocess.run([C['git']] + C['gitcfg'] + list(a), cwd=C['root'], env=dict(env, **k.pop('env', {})),
                          capture_output=True, text=True, timeout=120)
stopped = os.path.join(C['root'], '.run', 'stopped-%d' % C['port'])
start = lambda: subprocess.run(['/bin/bash', os.path.join(C['root'], 'start.sh'), '--server'], cwd=C['root'], timeout=90,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
log('看守：等旧服务（%d）结束，合并结果 %s' % (C['pid'], C['merged'][:7]))
t0 = time.time()
while alive(C['pid']):
    if time.time() - t0 > C['limit']:
        log('看守：旧服务一直没重启，新代码等下次重启生效')
        setst(phase='pending')
        sys.exit(0)
    time.sleep(2)
while os.path.exists(stopped) and time.time() - t0 < C['limit']:
    time.sleep(5)  # 服务被手动停了：等有人再启动（start.sh 会删掉停止标记）再判断
log('看守：旧服务已结束，等新服务')
up = wait(C['w1'])
if not up and not os.path.exists(stopped):
    log('看守：%d 秒没起来，自己拉一次' % C['w1'])
    try:
        start()
    except Exception as e:
        log('看守：拉起出错', e)
    up = wait(C['w2'])
if up:
    time.sleep(5)
    up = healthy()
if up:
    log('看守：新服务正常')
    setst(phase='done', doneAt=time.time())
    sys.exit(0)
if os.path.exists(stopped):
    log('看守：服务被手动停止，不退回')
    setst(phase='pending')
    sys.exit(0)
tail = ''
try:
    with open(os.path.join(C['root'], '.run', 'server.log'), encoding='utf-8', errors='replace') as f:
        ls = f.readlines()[-60:]
    i = max([k for k, l in enumerate(ls) if l.startswith('Traceback')] or [len(ls) - 8])
    tail = ''.join(ls[i:])[-1500:]
except Exception:
    pass
err = tail or '新服务没有正常起来'
head = git('rev-parse', 'HEAD').stdout.strip()
if head != C['merged']:
    log('看守：新服务起不来，但程序目录在等待期间又被提交过（%s），不自动退回' % head[:7])
    setst(phase='failed', error=err + '\n\n程序目录在等待期间又被提交过，没有自动退回；可按备份里的回退说明手工处理。', ack=False)
    sys.exit(0)
rescue = ''
idx = os.path.join(C['root'], '.run', 'update-index-guard.tmp')
try:
    real = os.path.join(C['gd'], 'index')
    if os.path.isfile(real):
        import shutil
        shutil.copy2(real, idx)
    else:
        git('read-tree', 'HEAD', env={'GIT_INDEX_FILE': idx})
    git('add', C['addmode'], env={'GIT_INDEX_FILE': idx})
    tree = git('write-tree', env={'GIT_INDEX_FILE': idx}).stdout.strip()
    if tree and tree != git('rev-parse', 'HEAD^{tree}').stdout.strip():
        c = git('commit-tree', tree, '-p', head, '-m', '看守退回前存下的改动').stdout.strip()
        rescue = 'refs/cwb/rescue-' + time.strftime('%m%d-%H%M%S')
        git('update-ref', rescue, c)
        log('看守：工作区有改动，先存到', rescue)
except Exception as e:
    log('看守：存改动出错', e)
finally:
    try:
        os.remove(idx)
    except OSError:
        pass
log('看守：新服务起不来，退回', C['before'][:7])
r = git('reset', '-q', '--hard', C['before'])
log('看守：退回结果', r.returncode, (r.stderr or '').strip()[-300:])
if r.returncode:
    setst(phase='rollback-failed', error=err + '\n\n自动退回也失败了：' + (r.stderr or '').strip()[-300:], ack=False)
else:
    setst(phase='rolledback', rolledAt=time.time(), error=err, ack=False, native=C['nativePrev'], rescue=rescue)
if not ping():
    try:
        start()
    except Exception as e:
        log('看守：用旧代码拉起出错', e)
log('看守：结束，服务', '正常' if ping() else '仍未起来')
'''


def spawn(args, **kw):
    p = subprocess.Popen(args, cwd=ROOT(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, **kw)
    threading.Thread(target=p.wait, daemon=True).start()  # 脚本自己 fork 脱离，第一层马上退出，收掉它


def stage(s):
    if JOB.get('kind') and not JOB.get('done'):  # 只有后台任务在跑时才记进度（测试里直接调 do_apply 时不记）
        JOB['stage'] = s


def install_deps(g):
    p = subprocess.run([NS['PY'], '-m', 'pip', 'install', '-q', '--disable-pip-version-check', '-r', 'requirements.txt'],
                       cwd=g.root, env=login_env(), capture_output=True, text=True, timeout=600)
    if p.returncode:
        raise UpErr('安装新依赖失败：' + (p.stderr.strip().splitlines() or ['未知错误'])[-1][-300:])


def apply_locked(b):
    target = str(b.get('target') or '').strip().lower()
    if not re.fullmatch(r'[0-9a-f]{7,40}', target):
        raise UpErr('先点“检查更新”')
    old = load_state()
    if old.get('phase') == 'restarting' and float(NS.get('BOOT') or 0) <= float(old.get('at') or 0):
        raise UpErr('上一次更新（%s）还在等后台服务重启生效，等它完成后再更新' % old.get('targetShort', ''))
    g = Repo()
    if not g.ready():
        raise UpErr('先点“检查更新”')
    up = g.out('rev-parse', '--verify', '-q', UP_REF, check=False)
    if not up or not up.startswith(target):
        raise UpErr('GitHub 上的版本变了，请重新检查更新')
    why = g.blocked()
    if why:
        raise UpErr(why)
    if g.ok('merge-base', '--is-ancestor', up, 'HEAD'):
        raise UpErr('已经是最新版本')
    stage('预演合并')
    head = g.head()
    tree, dirty = g.snapshot()
    ours = g.out('commit-tree', tree, '-p', head, '-m', '本机未提交的改动（预演用）') if dirty else head
    merged, conflicts = g.preview(ours, up)
    if conflicts:
        raise UpErr('这些文件本机和 GitHub 都改过，没法自动合并，什么都没改：' + '、'.join(conflicts[:8]) +
                    ('等 %d 个' % len(conflicts) if len(conflicts) > 8 else ''))
    if dirty:
        stage('保存本机改动')
        g.run('add', g.addmode, timeout=120)
        g.commit('本机改动（更新前自动保存 %s）' % time.strftime('%m-%d %H:%M'))
    before = g.head()
    merged, conflicts = g.preview(before, up)  # 自动保存的和预演的一样；万一中途又改了，以真正提交的为准再算一次
    if conflicts:
        raise UpErr('预演之后本机又改了文件，现在和 GitHub 有冲突：' + '、'.join(conflicts[:8]) + '（本机改动已提交保存，没有合并）')
    changes = []
    z = g.out('diff', '--name-status', '--no-renames', '-z', before, merged).split('\0')
    for i in range(0, len(z) - 1, 2):
        if z[i]:
            changes.append((z[i][0], z[i + 1]))
    files = [p for _, p in changes]
    eff = effects(files)
    stage('备份')
    bak = backup(g, before, up, changes)
    stage('合并')
    try:
        if g.ok('merge-base', '--is-ancestor', before, up):
            g.run('merge', '--ff-only', '-q', up, timeout=120)
        else:
            g.run('merge', '--no-ff', '--no-edit', '-q', '-m', '合并 GitHub 更新 %s' % up[:7], up, timeout=120)
    except (GitFail, subprocess.TimeoutExpired) as e:
        rollback(g, before, e)
        shutil.rmtree(bak, ignore_errors=True)
        raise UpErr('合并失败，已恢复原样：' + brief(e))
    merged_c = g.head()
    try:  # 合并之后任何一步出错都退回更新前
        stage('检查代码')
        bad = code_check(g, files)
        if bad:
            raise UpErr('新版本的代码检查不过：' + bad)
        notes = []
        if eff['deps'] and os.path.exists(os.path.join(g.root, 'requirements.txt')):
            stage('安装依赖')
            install_deps(g)
            notes.append('已安装新依赖')
        if eff['skills']:
            try:
                s = sync_skill(g, before)
                if s:
                    notes.append(s)
            except Exception as e:
                log('同步技能出错', repr(e))
        stage('准备重启')
        restart = 'idle' if eff['ptyd'] else 'now' if eff['server'] else 'none'
        inf = g.info(up)
        native_prev = bool(old.get('native'))  # 之前就待编译的（看守退回时会把 native 改回 nativePrev）
        st = {'phase': 'restarting' if restart != 'none' else 'done', 'restart': restart, 'at': time.time(),
              'before': before, 'merged': merged_c, 'target': up, 'targetShort': up[:7], 'targetT': inf['t'],
              'n': int(g.out('rev-list', '--count', '--no-merges', '%s..%s' % (before, up)) or 0),
              'backup': bak, 'native': bool(eff['native'] or native_prev), 'nativePrev': native_prev, 'notes': notes, 'ack': False}
        save_state(st)
        if restart != 'none':
            cfg = {'root': g.root, 'port': NS['PORT'], 'pid': os.getpid(), 'before': before, 'merged': merged_c, 'target': up,
                   'git': g.bin, 'gitcfg': GIT_CFG, 'genv': g.genv(), 'gd': g.gd, 'addmode': g.addmode, 'state': state_path(),
                   'log': os.path.join(RUN(), 'update.log'), 'limit': GUARD_LIMIT, 'w1': 45, 'w2': 60, 'nativePrev': native_prev}
            spawn([NS['PY'], '-I', '-c', GUARD, json.dumps(cfg, ensure_ascii=False)])
            spawn([NS['PY'], '-I', os.path.join(g.root, 'restart_when_idle.py')] + (['--server-now'] if restart == 'now' else []),
                  env=dict(os.environ, CWB_PORT=str(NS['PORT'])))
    except BaseException as e:
        msg = str(e) if isinstance(e, UpErr) else '更新出错：%s' % (brief(e) if isinstance(e, GitFail) else repr(e)[-300:])
        try:
            ref = rollback(g, before, msg)
            shutil.rmtree(bak, ignore_errors=True)
            if load_state().get('merged') == merged_c:
                save_state(old)  # 状态写过了就改回更新前的
        except Exception as e2:
            log('退回失败', repr(e2))
            raise UpErr(msg + '；自动退回也失败了：%s。按 %s 里的回退说明手工处理' % (brief(e2), os.path.basename(bak)))
        raise UpErr(msg + '。已退回更新前' + ('（这期间工作区的改动存在 %s）' % ref if ref else ''))
    log('已合并 GitHub', up[:7], '文件', len(files), '重启', restart, '备份', bak)
    return {'ok': True, 'restart': restart, 'native': st['native'], 'hasApp': os.path.isdir(app_path()), 'n': st['n'],
            'target': up[:7], 'backup': os.path.basename(bak), 'notes': notes}


def locked(kind, fn, b):
    """测试和后台任务共用：拿锁、出错换成中文说明。"""
    if not LOCK.acquire(timeout=0.5):
        raise UpErr('正在检查或更新，请稍等')
    try:
        ST['busy'] = kind
        return fn(b)
    except subprocess.TimeoutExpired:
        raise UpErr('操作超时，请稍后再试')
    except GitFail as e:
        log('出错', e)
        raise UpErr('更新失败：' + brief(e))
    finally:
        ST['busy'] = ''
        LOCK.release()


def do_apply(b):
    return locked('apply', apply_locked, b)


def do_app(b):
    return locked('app', app_locked, b)


def start_job(kind, fn, b):
    """在后台线程里做，接口马上返回；前端轮询 update-state 的 job。"""
    if ST['busy'] or (JOB.get('kind') and not JOB.get('done')):
        raise UpErr('正在检查或更新，请稍等')
    JOB.clear()
    JOB.update(kind=kind, stage='准备', t0=time.time(), done=False)

    def run():
        try:
            JOB['res'] = fn(b)
            JOB['ok'] = True
        except UpErr as e:
            JOB.update(ok=False, err=str(e))
        except Exception as e:
            log('后台任务出错', repr(e))
            JOB.update(ok=False, err='出错：%r' % e)
        finally:
            JOB['done'] = True
    threading.Thread(target=run, daemon=True).start()
    return {'started': True}


def api_update_apply(b):
    return start_job('apply', do_apply, b)


# ---------------------------------------------------------------- 上次更新的结果、重新编译 App
def app_path():
    return os.path.join(NS.get('HOME') or os.path.expanduser('~'), 'Applications', '风洞三叶.app')


def state_view():
    st = load_state()
    out = {'hasApp': os.path.isdir(app_path())}
    if st.get('target'):
        if st.get('phase') == 'restarting' and float(NS.get('BOOT') or 0) > float(st.get('at') or 0):
            st['phase'] = 'done'  # 已经是新服务在回话了（看守稍后也会写 done）
        out.update({k: st.get(k) for k in ('phase', 'restart', 'at', 'targetShort', 'targetT', 'n', 'native', 'notes', 'ack', 'error', 'rescue')})
    if JOB.get('kind'):
        out['job'] = {k: JOB.get(k) for k in ('kind', 'stage', 'done', 'ok', 'res', 'err', 't0')}
    return out


def api_update_state(b):
    if b.get('ack') and load_state().get('target'):
        save_state(ack=True)
    return state_view()


RELAUNCH = r'''
import os, sys, time
if os.fork():
    os._exit(0)
os.setsid()
time.sleep(1.5)
os.system("osascript -e 'tell application id \"%s\" to quit' >/dev/null 2>&1")
for _ in range(40):
    time.sleep(0.5)
    if not os.popen("pgrep -f 'Contents/MacOS/ClaudeWorkbench'").read().strip():
        break
os.system('open ' + sys.argv[1])
''' % BUNDLE_ID


def app_locked(b):
    """重新编译原生 App（native/build.sh），替换 ~/Applications/风洞三叶.app，旧的压缩留在 .run/bak-MMDD-HHMM-app，然后重开。"""
    app = app_path()
    if not os.path.isdir(app):
        raise UpErr('没有找到 ~/Applications/风洞三叶.app')
    if not find_bin('swiftc'):
        raise UpErr('没有找到 swiftc：先在终端运行 xcode-select --install 安装命令行工具')
    stage('编译')
    bdir = os.path.join(RUN(), 'app-build')
    shutil.rmtree(bdir, ignore_errors=True)
    os.makedirs(bdir)
    out = os.path.join(bdir, '风洞三叶.app')
    env = login_env()
    env['PATH'] = env.get('PATH', '') + ':/usr/bin:/bin:/usr/sbin:/sbin'
    p = subprocess.run(['/bin/bash', os.path.join(ROOT(), 'native', 'build.sh'), out, BUNDLE_ID], cwd=ROOT(), env=env,
                       capture_output=True, text=True, timeout=900)
    if p.returncode or not os.path.isfile(os.path.join(out, 'Contents', 'MacOS', 'ClaudeWorkbench')):
        raise UpErr('编译失败：' + ((p.stderr or p.stdout).strip().splitlines() or ['未知错误'])[-1][-300:])
    stage('替换 App')
    bak = os.path.join(RUN(), 'bak-%s-app' % time.strftime('%m%d-%H%M'))
    os.makedirs(bak, exist_ok=True)
    # 旧 App 压成 zip 留底：不留成 .app，免得系统把备份也登记成一个“风洞三叶”
    z = subprocess.run(['/usr/bin/ditto', '-c', '-k', '--keepParent', app, os.path.join(bak, '风洞三叶.app.zip')],
                       capture_output=True, text=True, timeout=300)
    if z.returncode:
        raise UpErr('备份旧 App 失败：' + (z.stderr.strip() or '未知错误')[-200:])
    old = app + '.cwb-old'
    shutil.rmtree(old, ignore_errors=True)
    os.replace(app, old)
    try:
        os.replace(out, app)
    except OSError:
        os.replace(old, app)
        raise
    shutil.rmtree(old, ignore_errors=True)
    if load_state().get('target'):
        save_state(native=False, nativePrev=False)
    log('已重新编译 App，旧的在', bak)
    spawn([NS['PY'], '-I', '-c', RELAUNCH, shq(app)])
    return {'ok': True, 'backup': os.path.basename(bak)}


def api_update_app(b):
    return start_job('app', do_app, b)
