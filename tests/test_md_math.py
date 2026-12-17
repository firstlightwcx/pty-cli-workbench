"""12-01：回复正文里的公式（$…$、$$…$$、\\(…\\)、\\[…\\]，KaTeX）和中文标点旁的加粗。用 node 跑 app.js 里的 marked 扩展（tests/md_math.cjs）。"""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


CASES = [
    (r'$$a_{\text{out}} = a_{\text{in}} \cdot K_t(\text{温度})$$ $$P_{\max} = \frac{\sqrt{3}\,U_N}{1000}$$',
     lambda r: r['katex'] == 2 and r['display'] == 2 and not r['error'] and not r['dollar'], '一行两个 $$…$$：各排成独立公式'),
    ('$$\nE = mc^2\n$$\n\n下一段', lambda r: r['katex'] == 1 and r['display'] == 1, '单独成行的 $$ 公式块'),
    (r'- **系数 $K_t$ / 因子 $K_\rho$**：默认均为 1.0', lambda r: r['katex'] == 2 and r['strong'] and r['strong'][0].startswith('系数'),
     '加粗里的行内公式'),
    ('按**标准模式（1.0）**算；乘 `0.92`（**2 项**）', lambda r: r['strong'] == ['标准模式（1.0）', '2 项'] and not r['stars'],
     '中文标点紧挨 ** 时也加粗'),
    ('普通 **加粗** 和 *斜体*', lambda r: r['strong'] == ['加粗'], '普通加粗不受影响'),
    ('价格是 $5 和 $10，变量 `$x$` 不动', lambda r: r['katex'] == 0 and r['dollar'], '金额、行内代码里的 $ 不当公式'),
    ('```\n$a$ 和 $$b$$\n```', lambda r: r['katex'] == 0, '代码块里的 $ 不当公式'),
    (r'行内 \(a^2+b^2\) 与块 \[x=1\]', lambda r: r['katex'] == 2 and r['display'] == 1, r'\(…\) 和 \[…\]'),
    (r'写错的公式 $\frac{1}{$ 后面', lambda r: True, '写错的公式不报错'),
    ('按**`a**b`**算', lambda r: r['code'] == ['a**b'] and r['strong'] == ['<code>a**b</code>'] and not r['stars'],
     '行内代码含 ** 不被撕裂'),
    ('按**（`a**b`）**算', lambda r: r['code'] == ['a**b'] and r['strong'] == ['（<code>a**b</code>）'] and not r['stars'],
     '标点包裹含 ** 的行内代码正常加粗'),
    ('这里有**（未闭合 后面**正常**字', lambda r: r['strong'] == ['正常'],
     '未闭合 ** 不截胡后续紧挨汉字的正常加粗'),
    ('这里有**（未闭合，后面 **正常** 字', lambda r: r['strong'] == ['正常'],
     '未闭合 ** 不截胡后续带空格的正常加粗'),
    ('这里有**（未闭合，后面**正常**字', lambda r: r['strong'] == ['正常'],
     '未闭合开括号 ** 不截胡后续正常加粗'),
]


def main():
    node = shutil.which('node')
    if not node:
        print('没有 node，跳过')
        return
    p = subprocess.run([node, os.path.join(ROOT, 'tests', 'md_math.cjs'), ROOT], input=json.dumps([c[0] for c in CASES]),
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        check(False, 'node 运行失败：' + p.stderr[-500:])
    else:
        for (_, ok, msg), r in zip(CASES, json.loads(p.stdout)):
            check(ok(r), f'{msg}（{r}）')
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
