# 绘图辅助：`labreport.diagrams`

这是一个很薄的 Pillow 封装，目标不是替代 draw.io 或 Graphviz，而是让「架构图 / 流程图跟着报告一起用代码生成」。坐标由调用者指定，适合结构稳定、需要反复重生成的图。

```python
from labreport.diagrams import Canvas, PALETTE

c = Canvas(1600, 820)

c.box(
    250, 40, 1000, 140,
    "界面显示  |  指令下发  |  阈值报警",
    title="上位机（PC）：Qt 5",
    fill=PALETTE["qt"],
)
c.arrow([(750, 180), (750, 300)], label="UDP 7788 / 6666")

c.box(
    250, 300, 1000, 160,
    "UDP 收发 | UART 收发 | OLED 显示",
    title="Hi3861V100 主控",
    fill=PALETTE["hi"],
)
c.diamond(750, 600, 260, 80, "连接成功？")
c.save("figures/architecture.png")
```

## 字体

`Canvas` 会自动寻找中文字体：Windows 的 `simhei.ttf` / `msyh.ttc`，macOS 的 `PingFang.ttc`，Linux 的 `NotoSansCJK` / `wqy-*`。找不到时会抛 `FileNotFoundError`；可以：

```powershell
# 指定任意支持中文的 TTF/OTF/TTC
$env:LABREPORT_FONT = "C:\Windows\Fonts\simhei.ttf"
```

Linux 上可安装 `fonts-noto-cjk`。

## API

### `Canvas(width, height, *, font_path=None, background=(255, 255, 255))`

创建画布并返回 `Canvas`。常用属性：`image`（PIL Image）、`draw`（ImageDraw）、`font_path`。

值既可以是 RGB 三元组，也可以是 `PALETTE` 中的颜色或 `#RRGGBB` 字符串（Pillow 接受）。`save()` 支持 PNG / JPEG；建议 PNG。

### `box(x, y, w, h, text=None, *, title=None, fill=PALETTE["process"], outline=PALETTE["outline"], radius=18, width=3, title_size=32, text_size=24, text_gap=22, title_color=None, text_color=None)`

圆角矩形。`title` 显示在框顶部（距顶 36px），`text` 显示在框中央；两者都支持 `\n` 多行。没有 `title` 时 `text` 居中。

### `diamond(cx, cy, half_width, half_height, text, *, fill=PALETTE["decision"], outline=PALETTE["decision_outline"], text_size=24, width=3)`

菱形判断框，以中心点和半宽 / 半高定位。

### `arrow(points, *, label=None, color=PALETTE["line"], width=4, bidirectional=False, head_size=16, label_size=20, label_pos=None, label_bg=(255, 255, 255), text_color=None)`

折线箭头。`points` 是点序列，例如 `[(750, 180), (750, 300)]` 或折线路径。可选 `label` 默认放在末段中点，`label_pos` 可手动指定；标签自带白色背景，避免压在线上。

- `bidirectional=True`：两端都画箭头。
- 箭头大小 `head_size`、线宽 `width` 可调。

### `line(points, *, color=PALETTE["line"], width=4)`

不带箭头的折线。

### `text(x, y, text, *, size=24, anchor="mm", align="center", fill=None, spacing=8)`

直接写字。`anchor` / `align` 沿用 Pillow 的 `multiline_text` 语义（默认以给定坐标为中心）。

### `save(path) -> Path`

保存图片，自动创建父目录，返回 `Path`。

## 颜色

`PALETTE` 预置了柔和配色：

| 键 | 用途 |
|---|---|
| `qt` / `hi` / `stm` / `periph` | 上位机、鸿蒙主控、STM32、外设的底色 |
| `process` / `decision` | 普通流程框 / 判断框 |
| `outline` / `decision_outline` | 边框 |
| `text` / `line` / `background` | 文本 / 箭头 / 背景 |

## 示例

完整生成脚本见 [examples/demo/make_figures.py](../examples/demo/make_figures.py)，生成结果在 `examples/demo/figures/`。

注意：Canvas 不做自动排版、文本断行、避让或箭头路由，这些需要调用者自己计算坐标。这是它保持简单、可预测的代价；对固定结构图通常足够。
