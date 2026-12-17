"""单元测试：电脑睡眠的时段（sleeps.py）——用时扣掉睡着的部分。
运行：.venv/bin/python -I tests/test_sleeps.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sleeps as SL  # noqa: E402

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


LOG = """\
2026-12-03 17:35:43 +0800 Assertions          \tPID 0(kernel_task) Released Idle Sleep Preventer "IODisplayWrangler"
2026-12-03 17:35:58 +0800 Sleep               \tEntering Sleep state due to 'Clamshell Sleep':TCPKeepAlive=active Using Batt (Charge:95%) 2201 secs
2026-12-03 17:35:59 +0800 Wake Requests       \t[process=dasd request=SleepService deltaSecs=14465 wakeAt=2026-12-03 21:37:05]
2026-12-03 18:12:39 +0800 DarkWake            \tDarkWake from Normal Sleep [CDNP] : due to EC.RTC/Maintenance Using BATT (Charge:95%) 34 secs
2026-12-03 18:13:13 +0800 Sleep               \tEntering Sleep state due to 'Maintenance Sleep':TCPKeepAlive=active Using Batt (Charge:95%) 5013 secs
2026-12-03 18:13:14 +0800 Wake Requests       \t[process=dasd request=SleepService deltaSecs=12185 wakeAt=2026-12-03 21:36:20]
2026-12-03 21:59:40 +0800 Wake                \tWake from Normal Sleep [CDNP] : due to UserActivity Clamshell Open/UserActivity Using BATT (Charge:88%) 5 secs
"""


def main():
    sp = SL.parse_pmset(LOG)
    check(len(sp) == 2, f'电源日志配出两段睡眠，“Wake Requests”不算醒来（实际 {len(sp)} 段）')
    if len(sp) == 2:
        check(round(sp[0][1] - sp[0][0]) == 36 * 60 + 41, '第一段：合盖 17:35:58 到后台维护醒来 18:12:39')
        check(round(sp[1][1] - sp[1][0]) == 3 * 3600 + 46 * 60 + 27, '第二段：18:13:13 到开盖 21:59:40')

    SL.SPANS.clear()
    for a, b in sp:
        SL.add(a, b)  # PATH 没设：不写盘
    t0, t1 = sp[0][0] - (11 * 60 + 48), sp[1][1] + (4 * 60 + 9)
    awake = t1 - t0 - SL.slept(t0, t1)
    check(abs(awake - (11 * 60 + 48 + 34 + 4 * 60 + 9)) < 2, f'这一轮醒着的时间＝合盖前＋后台维护醒着的 34 秒＋开盖后（实际 {awake:.0f} 秒）')
    check(SL.slept(t0, sp[0][0]) == 0, '睡之前的一段：不扣')
    mid = sp[1][0] + 600
    check(abs(SL.slept(mid, sp[1][1] + 60) - (sp[1][1] - mid)) < 1e-6, '从睡眠中间开始：只扣重叠的部分')

    now = sp[1][1] + 249
    since = SL.eff_since(t0, now)
    check(abs((now - since) - awake) < 2, f'eff_since：界面按“现在 − 开始”算出来就是醒着的时间（{now - since:.0f} 秒）')
    check(SL.eff_since(0, now) == 0, 'eff_since：不在一轮里（0）保持 0')

    SL.SPANS.clear()
    b = int(time.time()) - 3600
    SL.add(b + 100, b + 200)
    SL.add(b + 150, b + 260)
    SL.add(b + 300, b + 400)
    SL.add(b + 400, b + 450)
    got = [[int(x) - b, int(y) - b] for x, y in SL.SPANS]
    check(got == [[100, 260], [300, 450]], f'重叠、相邻的时段合并（实际 {got}）')
    SL.SPANS.clear()
    old = time.time() - SL.KEEP - 100
    SL.add(old, old + 50)
    check(SL.SPANS == [], '超过 14 天的不留')


if __name__ == '__main__':
    main()
    print(f'\n失败 {len(FAIL)} 项' + ('：' + '；'.join(FAIL) if FAIL else ''))
    sys.exit(1 if FAIL else 0)
