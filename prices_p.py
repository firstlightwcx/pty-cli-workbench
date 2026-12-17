"""11-30：Codex、Antigravity 按官方 API 价估算费用（用户要侧栏“今天 N 次请求 · $X”合计三家，Antigravity、Codex 都按官方定价预估）。

只放官方价格页上写明的标准档单价（美元 / 百万 token），2026-11-30 核对原文：
  OpenAI  https://developers.openai.com/api/docs/pricing（.md 版）：Standard、Fast、Ultrafast 三档；
          每档分短上下文（输入 ≤272K）和长上下文（>272K，整次请求都按长档价）；缓存写按“30m write”价。
          Codex 的 service_tier=priority 就是 Fast（页面原文：Priority processing was renamed Fast mode on July 30, 2026）。
  Google  https://aistudio.google.com/docs/pricing（ai.google.dev 跳转过来）：Standard 付费档；输出价含思考 token；
          缓存价只有缓存读（隐式缓存，没有写入费）；有的模型按日期调价，按记录的本机日期切换。
没写在官方页上的模型（例如 antigravity-model-1535）不估价，界面上记为未定价，不拿相近型号凑数。
Antigravity 里跑的 Claude 模型用 usage.py 的 Anthropic 官方价（和 Claude 一栏同一张表）。
"""
import re
import time

M = 1e6

# ---------------------------------------------------------------- OpenAI（Codex）
# 每项 (输入, 输出, 缓存读, 缓存写)；缓存写官方写“-”的用 None（按输入价算，同 T3 usagePricing 的回退）
# 结构：模型 → 速度档 → [(生效日期 'YYYY-MM-DD'（'' 表示一直）, 短上下文价, 长上下文价或 None)]
OPENAI_LONG = 272_000
OPENAI = {
    'gpt-6.2-astra': {
        'standard': [('', (8, 40, 0.40, 10), (16, 60, 0.80, 20))],
        'fast': [('', (16, 80, 0.80, 20), (32, 120, 1.60, 40))],
        # 原文：GPT-6.2 的 Ultrafast 到 2027-02-28 是标准价 3 倍，2027-03-01 起 6 倍
        'ultrafast': [('', (24, 120, 1.20, 30), (48, 180, 2.40, 60)), ('2027-03-01', (48, 240, 2.40, 60), (96, 360, 4.80, 120))],
    },
    'gpt-6.2-sol': {
        'standard': [('', (2, 10, 0.10, 2.5), (4, 15, 0.20, 5))],
        'fast': [('', (4, 20, 0.20, 5), (8, 30, 0.40, 10))],
        'ultrafast': [('', (6, 30, 0.30, 7.5), (12, 45, 0.60, 15)), ('2027-03-01', (12, 60, 0.60, 15), (24, 90, 1.20, 30))],
    },
    'gpt-6-astra': {
        'standard': [('', (10, 50, 1.00, 12.5), (20, 75, 2.00, 25))],
        'fast': [('', (20, 100, 2.00, 25), (40, 150, 4.00, 50))],
        'ultrafast': [('', (60, 300, 6.00, 75), (120, 450, 12.00, 150))],
    },
    'gpt-6.1-sol': {
        'standard': [('', (2, 10, 0.10, 2.5), (4, 15, 0.20, 5))],
        'fast': [('', (4, 20, 0.20, 5), (8, 30, 0.40, 10))],
        'ultrafast': [('', (12, 60, 0.60, 15), (24, 90, 1.20, 30))],
    },
    'gpt-6.1-terra': {
        'standard': [('', (1, 5, 0.05, 1.25), (2, 7.5, 0.10, 2.5))],
        'fast': [('', (2, 10, 0.10, 2.5), (4, 15, 0.20, 5))],
    },
    'gpt-6-luna': {
        'standard': [('', (0.10, 0.50, 0.01, 0.125), (0.20, 0.75, 0.02, 0.25))],
        'fast': [('', (0.20, 1.00, 0.02, 0.25), (0.40, 1.50, 0.04, 0.5))],
    },
    'gpt-6-sol': {
        'standard': [('', (2, 10, 0.20, 2.5), (4, 15, 0.40, 5))],
        'fast': [('', (4, 20, 0.40, 5), (8, 30, 0.80, 10))],
    },
    'gpt-5.6-sol': {  # 原文：GPT-5.6 Sol 的促销价到 2026-11-30；之后的价格页上没写，按页面现价
        'standard': [('', (4, 20, 0.40, 5), (8, 30, 0.80, 10))],
        'fast': [('', (8, 40, 0.80, 10), (16, 60, 1.60, 20))],
    },
    'gpt-5.6-terra': {
        'standard': [('', (2, 12, 0.20, 2.5), (4, 18, 0.40, 5))],
        'fast': [('', (4, 24, 0.40, 5), (8, 36, 0.80, 10))],
    },
    'gpt-5.6-luna': {
        'standard': [('', (0.20, 1.20, 0.02, 0.25), (0.40, 1.80, 0.04, 0.5))],
        'fast': [('', (0.40, 2.40, 0.04, 0.5), (0.80, 3.60, 0.08, 1))],
    },
    'gpt-5.5': {
        'standard': [('', (5, 30, 0.50, None), (10, 45, 1.00, None))],
        'fast': [('', (12.5, 75, 1.25, None), None)],
    },
    'gpt-5.4': {
        'standard': [('', (2.5, 15, 0.25, None), (5, 22.5, 0.50, None))],
        'fast': [('', (5, 30, 0.50, None), None)],
    },
    'gpt-5.4-mini': {'standard': [('', (0.75, 4.50, 0.075, None), None)], 'fast': [('', (1.50, 9.00, 0.15, None), None)]},
    'gpt-5.4-nano': {'standard': [('', (0.20, 1.25, 0.02, None), None)]},
    'gpt-5.2': {'standard': [('', (1.75, 14, 0.175, None), None)], 'fast': [('', (3.50, 28, 0.35, None), None)]},
    'gpt-5.1': {'standard': [('', (1.25, 10, 0.125, None), None)], 'fast': [('', (2.50, 20, 0.25, None), None)]},
    'gpt-5': {'standard': [('', (1.25, 10, 0.125, None), None)], 'fast': [('', (2.50, 20, 0.25, None), None)]},
    'gpt-5-mini': {'standard': [('', (0.25, 2.00, 0.025, None), None)], 'fast': [('', (0.45, 3.60, 0.045, None), None)]},
    'gpt-5-nano': {'standard': [('', (0.05, 0.40, 0.005, None), None)]},
}

# ---------------------------------------------------------------- Google（Antigravity）
# 每项 (输入, 输出, 缓存读)；结构：模型 → [(生效日期, 价, 长提示价或 None)]；长提示门槛只有 3.1 Pro Preview（>200K）
GEMINI_LONG = 200_000
GEMINI = {
    'gemini-4-neon': [('', (3.00, 15.00, 0.15), None)],
    'gemini-4-hydrogen': [('', (1.50, 7.50, 0.075), None)],
    # 原文：到 2026-11-30 为 $2/$10/$0.10，2026-12-01 起 $4/$20/$0.20
    'gemini-4-carbon': [('', (2.00, 10.00, 0.10), None), ('2026-12-01', (4.00, 20.00, 0.20), None)],
    'gemini-4-argon': [('', (2.00, 10.00, 0.10), None), ('2026-12-01', (4.00, 20.00, 0.20), None)],
    # 原文：到 2026-12-31 为 $0.75/$3.75/$0.075，2027-01-01 起翻倍
    'gemini-3.8-flash': [('', (0.75, 3.75, 0.075), None), ('2027-01-01', (1.50, 7.50, 0.15), None)],
    'gemini-3.6-flash': [('', (0.75, 3.75, 0.075), None), ('2027-01-01', (1.50, 7.50, 0.15), None)],
    'gemini-3.5-flash-lite': [('', (0.30, 2.50, 0.03), None)],
    'gemini-3.1-flash-lite': [('', (0.25, 1.50, 0.025), None)],
    'gemini-3-flash-preview': [('', (0.50, 3.00, 0.05), None)],
    'gemini-3.1-pro-preview': [('', (2.00, 12.00, 0.20), (4.00, 18.00, 0.40))],
}
# Antigravity 里的显示名去掉思考档、路由后缀后对不上官方 ID 的，按官方 ID 记
GEMINI_ALIAS = {'gemini-3.1-pro': 'gemini-3.1-pro-preview', 'gemini-3-flash': 'gemini-3-flash-preview'}
# T3 antigravityRateModel：思考档、路由的变体和基础模型同价。偏离 T3：后缀可能叠两层（gemini-4-hydrogen-tiered-high），T3 只去一层
_AGY_SUFFIX = re.compile(r'-(?:extra-low|low|medium|high|tiered|control|thinking|agent)$')


def _pick(periods, day):
    """按生效日期取当天的那一档（periods 按日期升序）。"""
    cur = None
    for since, *rates in periods:
        if not since or day >= since:
            cur = rates
    return cur


def _day(ts_ms):
    return time.strftime('%Y-%m-%d', time.localtime(ts_ms / 1000))


def gemini_key(model):
    m = (model or '').strip().lower()
    while m not in GEMINI and m not in GEMINI_ALIAS:
        s = _AGY_SUFFIX.sub('', m)
        if s == m:
            break
        m = s
    return GEMINI_ALIAS.get(m, m) if (m in GEMINI or m in GEMINI_ALIAS) else ''


_OPENAI_EFFORT = re.compile(r'-(?:minimal|low|medium|high|xhigh)$')


def openai_key(model):
    m = (model or '').strip().lower()
    if m in OPENAI:
        return m
    s = _OPENAI_EFFORT.sub('', m)
    return s if s in OPENAI else ''


def openai_cost(model, ts_ms, u, c, cw, o, speed='standard'):
    """Codex 一次请求的 API 价。u 未缓存输入、c 缓存读、cw 缓存写、o 输出（含思考）。
    T3 ratesAt：提示（u+c+cw）超过 272K 整次按长档；该速度档没写长档价时用这一档的短档；没有这个速度档时按标准档。"""
    k = openai_key(model)
    if not k:
        return None
    tiers = OPENAI[k]
    short, long_ = _pick(tiers.get(speed) or tiers['standard'], _day(ts_ms))
    pin, pout, pcr, pcw = long_ if (long_ is not None and u + c + cw > OPENAI_LONG) else short
    return (u * pin + c * pcr + cw * (pcw if pcw is not None else pin) + o * pout) / M


def gemini_cost(model, ts_ms, u, c, cw, o):
    """Antigravity 一次请求（Gemini）的 API 价：隐式缓存没有写入费，万一有缓存写 token 按输入价。"""
    k = gemini_key(model)
    if not k:
        return None
    base, long_ = _pick(GEMINI[k], _day(ts_ms))
    pin, pout, pcr = long_ if (long_ is not None and u + c + cw > GEMINI_LONG) else base
    return (u * pin + c * pcr + cw * pin + o * pout) / M


def list_cost(model, ts_ms, u, c, cw, o, speed='standard'):
    """按模型名认官方价表：gpt-* → OpenAI，gemini-* → Google，claude-* → usage.py（Anthropic）；认不出返回 None（未定价）。"""
    m = (model or '').strip().lower()
    if m.startswith('gpt-'):
        return openai_cost(m, ts_ms, u, c, cw, o, speed)
    if m.startswith('gemini-'):
        return gemini_cost(m, ts_ms, u, c, cw, o)
    if m.startswith('claude-'):
        import usage as US
        if not US.price_key(m):
            return None
        return US.cost_of(m, u, o, c, cw, fast=(speed == 'fast'))
    return None
