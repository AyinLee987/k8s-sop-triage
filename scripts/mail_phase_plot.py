"""R295. Four timing columns and two sensitivity outcomes on one fixed sample."""

from statistics import median

from scripts import mail_phase_audit as audit

FILE = audit.DOC.with_suffix(".svg")
LABELS = {
    "N": "未加等待",
    "C": "清车",
    "E": "邮件接收前",
    "R": "邮件返回时",
    "CE": "清车 ＋ 邮件接收前",
    "CR": "清车 ＋ 邮件返回时",
}
INK, NOTE = "#102d42", "#435f71"


def render():
    raw = audit.check()
    rows = audit.rows(raw["entries"])
    low, high = (raw["summary"]["thresholds"][t] for t in ("50", "100"))
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1096 608" role="img" aria-labelledby="title desc">',
        '<title id="title">同样约 190 毫秒，两种等待位置</title>',
        '<desc id="desc">六种条件各十二单。清车和邮件接收前等待时，两组收件到确认都不到两毫秒。加同单计时以后两组都可以区分。阈值从五十升至一百毫秒，两处等待的二十四单不再能完整定位。</desc>',
        '<rect width="1096" height="608" rx="16" fill="#f7fafc"/>',
        '<g font-family="Segoe UI,Microsoft YaHei,sans-serif" style="font-variant-numeric:tabular-nums">',
    ]

    def text(x, y, t, size=16, color=INK, bold=False, anchor="start"):
        w = 700 if bold else 400
        lines.append(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{w}" text-anchor="{anchor}">{t}</text>'
        )

    def block(x, y, width, height, fill, r=5):
        lines.append(
            f'<rect x="{x}" y="{y}" width="{width:.2f}" height="{height}" rx="{r}" fill="{fill}"/>'
        )

    text(32, 43, "两种等待位置，付款到确认都约 190 毫秒", 27, bold=True)
    text(
        32,
        75,
        "隔离集群  ·  每组 12 笔  ·  四列均为同组中位数，单位毫秒  ·  各列同尺度，条长上限 200 毫秒",
        16,
        NOTE,
    )
    block(24, 99, 192, 60, "#e8eff3")
    text(40, 136, "额外等待放在哪里", 17, bold=True)
    for x, heading, fill in (
        (224, "原有日志差值", "#e3edf8"),
        (551, "补采的转发耗时", "#d8f2ea"),
        (878, "补采后完整定位", "#ebe7fa"),
    ):
        block(x, 99, 319 if x != 878 else 194, 60, fill)
        text(
            x + (159 if x != 878 else 97), 122, heading, 16, bold=True, anchor="middle"
        )
    centers = [304, 463, 631, 790, 927, 1023]
    for x, label in zip(
        centers,
        ("付款到确认", "收件至确认", "清车", "发信", "50 ms", "100 ms"),
        strict=True,
    ):
        text(x, 147, label, 15, NOTE, anchor="middle")
    for j, (arm, label) in enumerate(LABELS.items()):
        y = 167 + 56 * j
        emph = arm in ("C", "E")
        block(24, y, 1048, 52, "#ffffff" if not emph else "#fff2dc")
        if emph:
            block(24, y, 5, 52, "#c5750e", 2)
        text(40, y + 32, label, 16, bold=emph)
        group = [v for v in rows if v["arm"] == arm]
        for i, key in enumerate(audit.score.TIMES):
            v = median(x[key] for x in group) / 1e6
            x = centers[i]
            text(x, y + 23, f"{v:.2f}", 17, bold=emph, anchor="middle")
            block(x - 64, y + 32, 128, 7, "#e1e9ee", 3)
            block(
                x - 64, y + 32, 128 * v / 200, 7, "#30699b" if i < 2 else "#077b6b", 2
            )
        for x, r in zip(centers[4:], (low, high), strict=True):
            n = r["arms"][arm]["B"]["exact"]
            text(
                x,
                y + 32,
                f"{n} / 12",
                16,
                "#1d665e" if n == 12 else "#98460a",
                True,
                "middle",
            )
    text(
        32,
        538,
        "把收到后很快当成整个邮件调用都快，会把邮件接收前的 12 笔等待全部错派给购物车。",
        17,
        bold=True,
    )
    text(
        32,
        568,
        "双处各加 92、93 毫秒。升到 100 毫秒门槛后，24 笔双处等待均未定。",
        16,
        NOTE,
    )
    text(
        32,
        591,
        "保留 1 笔墙钟回拨，所有方法均记未定。这里比较规则的定位结果，未计入 Agent 分数。",
        15,
        NOTE,
    )
    return "\n".join([*lines, "</g>", "</svg>", ""])


if __name__ == "__main__":
    audit.need(render() == FILE.read_text(encoding="utf8"))
