"""Codex 用第三方服务时查余额、订阅窗口解析与实际扣费追踪（quota_hub）。只用临时目录和假的 urlopen，不联网、不读真实配置。"""
import io
import json
import os
import shutil
import sys
import tempfile
import time as _t
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import prices_p as PP  # noqa: E402
import quota_hub as QH  # noqa: E402

FAIL = []
FAKE = 'sk-test-0000'


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def main():
    tmp_dirs = []
    old_cwb_ch, old_ch = os.environ.get('CWB_CODEX_HOME'), os.environ.get('CODEX_HOME')
    old_blog_path = QH.balance_log_path
    old_ns = dict(QH.NS)
    orig_urlopen = urllib.request.urlopen

    def mk_cfg(text, env_var='CODEX_HOME'):
        d = tempfile.mkdtemp(prefix='cwb-bal-')
        tmp_dirs.append(d)
        with open(os.path.join(d, 'config.toml'), 'w', encoding='utf-8') as f:
            f.write(text)
        os.environ.pop('CWB_CODEX_HOME', None)
        os.environ.pop('CODEX_HOME', None)
        os.environ[env_var] = d
        return d

    try:
        blog_dir = tempfile.mkdtemp(prefix='cwb-blog-')
        tmp_dirs.append(blog_dir)
        blog = os.path.join(blog_dir, 'codex-balance.jsonl')
        QH.balance_log_path = lambda: blog  # 余额记录只写临时目录
        prefs = {'codexBalance': False}
        logs = []
        QH.NS.update({'load_prefs': lambda: dict(prefs), 'log': lambda *a: logs.append(' '.join(map(str, a))), 'LOGIN_ENV': {'MY_KEY': 'env-tok'}})

        # 配置解析（含 CWB_CODEX_HOME 优先级与基础 TOML 回退）
        mk_cfg('model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://relay.example.com/"\nexperimental_bearer_token = "%s"\n' % FAKE)
        check(QH.codex_custom_provider() == ('https://relay.example.com', FAKE), '自定义 provider：base_url 去掉末尾 /，令牌取 experimental_bearer_token')
        mk_cfg('model_provider = "x"\n[model_providers.x]\nbase_url = "https://r.example.com/v1"\nenv_key = "MY_KEY"\n', env_var='CWB_CODEX_HOME')
        check(QH.codex_custom_provider() == ('https://r.example.com/v1', 'env-tok'), 'CWB_CODEX_HOME + env_key：从登录环境取令牌')
        mk_cfg('model_provider = "x"\n[model_providers.x]\nbase_url = "http://r.example.com"\nexperimental_bearer_token = "t"\n')
        check(QH.codex_custom_provider() is None, '不是 https 不查')
        mk_cfg('model_provider = "openai"\n')
        check(QH.codex_custom_provider() is None, '官方 openai 不查')

        # 返回字段解析（含 remaining=None 回退 balance）
        check(QH.parse_balance({'remaining': 12.5}) == {'remaining': 12.5, 'unit': 'USD', 'active': True}, 'remaining，单位默认 USD')
        check(QH.parse_balance({'quota': {'remaining': '3', 'unit': 'CNY'}, 'is_active': False}) == {'remaining': 3.0, 'unit': 'CNY', 'active': False}, 'quota.remaining、unit、is_active')
        check(QH.parse_balance({'balance': 7})['remaining'] == 7.0, 'balance 字段')
        check(QH.parse_balance({'remaining': None, 'balance': 50})['remaining'] == 50.0, 'remaining 为 null 时回退 balance')
        check(QH.parse_balance({'foo': 1}) is None and QH.parse_balance([]) is None, '没有余额字段返回 None')

        # 中转套餐（subscription）：有上限的周期出额度窗口；周起点兼容 Z 后缀
        wk = _t.strftime('%Y-%m-%dT%H:%M:%SZ', _t.gmtime(_t.time() - 2 * 86400))
        sub = {'remaining': 319.27, 'unit': 'USD', 'planName': '每月$500', 'isValid': True,
               'subscription': {'daily_limit_usd': None, 'daily_usage_usd': 3.7, 'weekly_limit_usd': None, 'weekly_usage_usd': 68.29,
                                'monthly_limit_usd': 500, 'monthly_usage_usd': 180.73, 'weekly_window_start': wk}}
        b = QH.parse_balance(sub)
        ws = b.get('windows') or []
        check(len(ws) == 1 and ws[0]['id'] == 'relay_monthly' and ws[0]['kind'] == 'month' and abs(ws[0]['usedPercent'] - 36.146) < 0.01
              and ws[0]['limitUsd'] == 500 and 'resetsAt' not in ws[0], '套餐：只有月有上限 → 一个“每月”窗口，没有周期起点就不给重置时间')
        check(b['relaySpent'] == {'day': 3.7, 'week': 68.29, 'month': 180.73} and b['plan'] == '每月$500', '套餐：今天、本周、本月花费和套餐名')
        sub['subscription']['weekly_limit_usd'] = 100
        ws = QH.parse_balance(sub)['windows']
        wkw = [w for w in ws if w['id'] == 'relay_weekly'][0]
        check([w['kind'] for w in ws] == ['week', 'month'] and abs(wkw['resetsAt'] - (QH.now_ms() + 5 * 86400_000)) < 120_000,
              '周有上限（Z 后缀时间）：出“每周”窗口，重置时间 = weekly_window_start + 7 天')

        # 请求：开关关着不查；开着请求 {base}/v1/usage（base 已带 /v1 不重复），带 Bearer
        seen = []

        def fake_urlopen(req, timeout=None, context=None):
            seen.append((req.full_url, req.get_header('Authorization'), timeout))
            return Resp(json.dumps({'remaining': 42.1, 'unit': 'USD'}).encode())
        urllib.request.urlopen = fake_urlopen
        mk_cfg('model_provider = "x"\n[model_providers.x]\nbase_url = "https://r.example.com/v1"\nexperimental_bearer_token = "%s"\n' % FAKE)
        QH.refresh_codex_balance()
        check(not seen and QH.codex_balance_out() is None, '开关关着：不发请求')
        prefs['codexBalance'] = True
        QH.refresh_codex_balance()
        check(seen and seen[-1][0] == 'https://r.example.com/v1/usage' and seen[-1][1] == 'Bearer ' + FAKE, '开着：请求 /v1/usage，带 Bearer 令牌')
        out = QH.codex_balance_out()
        check(out and out['remaining'] == 42.1 and out['host'] == 'r.example.com', '余额和域名')
        check(FAKE not in json.dumps(out) and all(FAKE not in x for x in logs), '令牌不进返回值、不进日志')

        def bad(req, timeout=None, context=None):
            raise urllib.error.HTTPError(req.full_url, 401, 'no', {}, None)
        urllib.request.urlopen = bad
        QH.refresh_codex_balance()
        check(QH.codex_balance_out().get('error') == 'HTTP 401' and all(FAKE not in x for x in logs), '失败：记 HTTP 状态码，不带令牌')
        prefs['codexBalance'] = False
        check(QH.codex_balance_out() is None, '关掉后不再返回余额')

        # 实际扣费：相邻两次下降之和，上升（充值）不算；换服务、换单位分开算
        now = QH.now_ms()
        H = 'r.example.com'
        rows = [{'ts': now - 8 * 86400_000, 'host': H, 'remaining': 100.0, 'unit': 'USD'},
                {'ts': now - 3 * 86400_000, 'host': H, 'remaining': 90.0, 'unit': 'USD'},
                {'ts': now - 2 * 86400_000, 'host': H, 'remaining': 140.0, 'unit': 'USD'},
                {'ts': now - 3600_000, 'host': H, 'remaining': 135.5, 'unit': 'USD'},
                {'ts': now - 1800_000, 'host': 'other', 'remaining': 1.0, 'unit': 'USD'},
                {'ts': now - 600_000, 'host': H, 'remaining': 99, 'unit': 'CNY'}]
        check(QH.spent_since(rows, now - 86400_000, H, 'USD') == 4.5, '近 24 小时：只算这段时间里的下降')
        check(QH.spent_since(rows, now - 7 * 86400_000, H, 'USD') == 14.5, '近 7 天：下降之和，充值不算，别的服务和单位不算')
        with open(blog, 'w', encoding='utf-8') as f:
            f.writelines(json.dumps(r) + '\n' for r in rows)
        sp = QH.balance_spent(H, 'USD')
        check(sp['since'] == rows[0]['ts'] and sp['day'] == 4.5 and sp['week'] == 14.5, 'balance_spent：起始时间、24 小时、7 天')
        check(QH.balance_spent('new.example.com', 'USD') == {'since': None}, '没有记录：只有 since')

        # prices_p.openai_key 思考档位后缀剥离（且不误配未定价型号）
        check(PP.openai_key('gpt-6.1-sol-high') == 'gpt-6.1-sol' and PP.openai_key('gpt-5-codex') == '',
              'prices_p.openai_key：剥离思考档位后缀且不误配未定价型号')
    finally:
        urllib.request.urlopen = orig_urlopen
        QH.balance_log_path = old_blog_path
        QH.NS.clear()
        QH.NS.update(old_ns)
        if old_cwb_ch is None:
            os.environ.pop('CWB_CODEX_HOME', None)
        else:
            os.environ['CWB_CODEX_HOME'] = old_cwb_ch
        if old_ch is None:
            os.environ.pop('CODEX_HOME', None)
        else:
            os.environ['CODEX_HOME'] = old_ch
        for d in tmp_dirs:
            shutil.rmtree(d, ignore_errors=True)
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
