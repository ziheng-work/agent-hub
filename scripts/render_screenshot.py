"""跑一遍 scripts/demo.sh，把真实终端输出渲染成 docs/demo.png。

只给 README 生成截图用，需要额外装 Pillow：.venv/bin/pip install pillow
字体用 macOS 自带的 Menlo（英文）和 PingFang（中文）。
"""
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
MONO = "/System/Library/Fonts/Menlo.ttc"
CJK = "/System/Library/Fonts/PingFang.ttc"
SIZE, LINE, PAD, MAX_W = 15, 23, 28, 1180
BG, FG = (30, 32, 38), (220, 223, 228)
STYLE = {"1;36": (102, 217, 239), "2": (128, 134, 145)}   # 标题青色、命令灰色
ANSI = re.compile(r"\x1b\[([\d;]*)m")


def segments(line):
    """把一行带 ANSI 颜色码的文本拆成 (文本, 颜色)。"""
    color, pos = FG, 0
    for m in ANSI.finditer(line):
        if m.start() > pos:
            yield line[pos:m.start()], color
        color = STYLE.get(m.group(1), FG)
        pos = m.end()
    if pos < len(line):
        yield line[pos:], color


def main():
    out = subprocess.run(["sh", "scripts/demo.sh"], cwd=ROOT, capture_output=True,
                         text=True).stdout
    # 账本行太长，截图里截断显示
    lines = [ln if len(ln) < 122 else ln[:118] + " …}" for ln in out.splitlines()]
    mono, cjk = ImageFont.truetype(MONO, SIZE), ImageFont.truetype(CJK, SIZE)

    img = Image.new("RGB", (MAX_W, PAD * 2 + 34 + LINE * len(lines)), BG)
    d = ImageDraw.Draw(img)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):   # 窗口按钮
        d.ellipse((PAD + i * 22, 14, PAD + i * 22 + 12, 26), fill=c)
    d.text((MAX_W // 2, 20), "agent-hub — sh scripts/demo.sh", font=mono,
           fill=STYLE["2"], anchor="mm")
    y = PAD + 22
    for line in lines:
        x = PAD
        for text, color in segments(line):
            for ch in text:
                f = mono if ord(ch) < 0x2000 else cjk
                d.text((x, y), ch, font=f, fill=color)
                x += f.getlength(ch)
        y += LINE
    dest = ROOT / "docs" / "demo.png"
    dest.parent.mkdir(exist_ok=True)
    img.save(dest, optimize=True)
    print(f"已生成 {dest.relative_to(ROOT)}（{len(lines)} 行）")


if __name__ == "__main__":
    main()
