"""Regenerate the demo figures.

Run from anywhere:
    python examples/demo/make_figures.py

The script adds the repository root to sys.path so it works without installing
the package. On Linux, install a CJK font first (for example fonts-noto-cjk).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from labreport.diagrams import PALETTE, Canvas  # noqa: E402

OUT = Path(__file__).resolve().parent / "figures"


def architecture() -> None:
    c = Canvas(1600, 820)
    c.box(
        250,
        40,
        1000,
        140,
        "界面显示  |  指令下发  |  阈值报警",
        title="上位机（PC）：Qt 5",
        fill=PALETTE["qt"],
        title_size=34,
        text_size=24,
    )
    c.arrow(
        [(750, 180), (750, 300)],
        label="UDP：指令 7788 / 状态回传 6666",
        label_size=22,
        label_pos=(750, 240),
    )
    c.box(
        250,
        300,
        1000,
        160,
        "UDP 收发  |  UART 收发  |  OLED 显示  |  WiFi + lwIP",
        title="Hi3861V100 主控（LiteOS-M）",
        fill=PALETTE["hi"],
        title_size=34,
        text_size=23,
    )
    c.box(
        1300,
        300,
        270,
        160,
        "SSD1306 OLED\nSHT20 / AP3216C\nAW2013 / PCF8574\nNFC",
        fill=PALETTE["periph"],
        text_size=21,
    )
    c.arrow(
        [(1250, 380), (1300, 380)],
        label="I2C0",
        label_size=20,
        label_pos=(1275, 345),
    )
    c.arrow(
        [(750, 460), (750, 590)],
        label="UART2：115200，JSON",
        label_size=22,
        label_pos=(750, 525),
    )
    c.box(
        250,
        590,
        1000,
        160,
        "电机 PWM（TIM16/17）  |  编码器测速  |  INA219 电压  |  超声波测距",
        title="STM32G030 驱动板",
        fill=PALETTE["stm"],
        title_size=34,
        text_size=22,
    )
    c.save(OUT / "fig_architecture.png")


def flow() -> None:
    c = Canvas(1050, 880)
    c.box(375, 20, 300, 70, "开始", fill=PALETTE["qt"], text_size=26)
    c.box(250, 120, 550, 80, "初始化 OLED / SHT20 / UART2", text_size=23)
    c.box(250, 230, 550, 80, "连接 2.4 GHz WiFi 热点", text_size=23)
    c.arrow([(525, 90), (525, 120)])
    c.arrow([(525, 200), (525, 230)])
    c.arrow([(525, 310), (525, 330)])
    c.diamond(525, 410, 240, 80, "连接成功？", text_size=24)
    # no branch
    c.box(40, 350, 200, 120, "OLED 显示 wifi no.\n延时 1 s 重连", fill=PALETTE["periph"], text_size=20)
    c.arrow(
        [(285, 410), (240, 410)],
        label="否",
        label_size=22,
        label_pos=(262, 380),
    )
    c.arrow([(140, 350), (140, 270), (250, 270)])
    # yes branch
    c.arrow(
        [(525, 490), (525, 540)],
        label="是",
        label_size=22,
        label_pos=(552, 515),
    )
    c.box(250, 540, 550, 80, "OLED 显示 wifi yes.，获取本机 IP", text_size=22)
    c.arrow([(525, 620), (525, 650)])
    c.box(250, 650, 550, 80, "创建 UDP socket 与 4 个任务", text_size=22)
    c.arrow([(525, 730), (525, 770)])
    c.box(375, 770, 300, 70, "任务持续运行", fill=PALETTE["qt"], text_size=23)
    c.save(OUT / "fig_flow.png")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    architecture()
    flow()
    print(f"已生成：{OUT / 'fig_architecture.png'}")
    print(f"已生成：{OUT / 'fig_flow.png'}")


if __name__ == "__main__":
    main()
