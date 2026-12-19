"""Графики и отчёт из сохранённых данных, без повторной нагрузки (раздел 6.5).

    python loadtest/plot_report.py reports/load/<дата>-<commit>
"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Категориальные слоты эталонной палитры в фиксированном порядке (светлая поверхность).
SERIES_COLOR = {"A": "#257de0", "B": "#f47230", "C": "#00b894", "D": "#f2a600", "E": "#ee7fac"}
SERIES_NAME = {"A": "A · комнаты и чат", "B": "B · звонок", "C": "C · звонок и лицо", "D": "D · полная консультация",
               "E": "E · нестабильная сеть"}
PLACEMENT_NAME = {"server": "Серверный стенд", "user": "Пользовательский стенд"}
INK, INK2, GRID, CRIT = "#191919", "#666666", "#e6e6e6", "#d03b3b"


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load(d: Path):
    summary = list(csv.DictReader(open(d / "summary.csv", encoding="utf-8"))) if (d / "summary.csv").exists() else []
    samples = list(csv.DictReader(open(d / "samples.csv", encoding="utf-8"))) if (d / "samples.csv").exists() else []
    verdict = json.loads((d / "verdict.json").read_text(encoding="utf-8")) if (d / "verdict.json").exists() else {}
    profile = json.loads((d / "profile.json").read_text(encoding="utf-8")) if (d / "profile.json").exists() else {}
    env = json.loads((d / "environment.json").read_text(encoding="utf-8")) if (d / "environment.json").exists() else {}
    return summary, samples, verdict, profile, env


def style(ax, xlabel, ylabel):
    ax.set_xlabel(xlabel, color=INK2)
    ax.set_ylabel(ylabel, color=INK2)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#bbbbbb")
    ax.tick_params(colors=INK2)
    from matplotlib.ticker import MaxNLocator
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))


def empty(ax):
    ax.cla()
    ax.set_xticks([])
    ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_visible(False)
    ax.text(0.5, 0.5, "нет измерений в этой серии", transform=ax.transAxes, ha="center", color=INK2)


def group_steps(summary):
    """(размещение, серия) -> {N: [строки повторов]}"""
    g = defaultdict(lambda: defaultdict(list))
    for r in summary:
        n = int(float(r["target_n"]))
        g[(r["placement"], r["series"])][n].append(r)
    return g


def capacity_plot(summary, verdict, out: Path):
    g = group_steps(summary)
    placements = [p for p in ("server", "user") if any(k[0] == p for k in g)] or ["server"]
    fig, axes = plt.subplots(1, len(placements), figsize=(6.4 * len(placements), 5.0), squeeze=False)
    for ax, pl in zip(axes[0], placements):
        maxn = 1
        for ser in ("A", "B", "C", "D", "E"):
            steps = g.get((pl, ser))
            if not steps:
                continue
            ns = sorted(steps)
            med, lo, hi = [], [], []
            for n in ns:
                ys = [int(float(r["actual_ok_n"] or 0)) for r in steps[n]]
                med.append(statistics.median(ys))
                lo.append(min(ys))
                hi.append(max(ys))
            maxn = max(maxn, max(ns))
            c = SERIES_COLOR[ser]
            ax.fill_between(ns, lo, hi, color=c, alpha=0.15, linewidth=0)
            ax.plot(ns, med, color=c, linewidth=2, marker="o", markersize=8, markeredgecolor="white",
                    markeredgewidth=2, label=SERIES_NAME[ser], zorder=3)
            # первая неуспешная ступень (по всем повторам)
            failed = [n for n in ns if not all(r["passed"] in ("True", "true", "1") for r in steps[n])]
            if failed:
                fn = failed[0]
                y = statistics.median([int(float(r["actual_ok_n"] or 0)) for r in steps[fn]])
                ax.plot([fn], [y], marker="X", markersize=11, color=CRIT, markeredgecolor="white", zorder=4)
                ax.annotate(f"✕ провал {ser}: N={fn}", (fn, y), xytext=(6, -14), textcoords="offset points",
                            fontsize=8.5, color=INK)
            ax.annotate(ser, (ns[-1], med[-1]), xytext=(6, 2), textcoords="offset points", fontsize=9, color=INK)
        ax.plot([0, maxn], [0, maxn], linestyle="--", color="#9a9a9a", linewidth=1, label="Y = X (все пары в норме)")
        v = (verdict.get(pl) or {}).get("D") or {}
        if v.get("n_full"):
            ax.axhline(v["n_full"], color=INK2, linewidth=1, linestyle=":")
            ax.annotate(f"N_full = {v['n_full']}{' (нижняя граница)' if v.get('lower_bound') else ''}",
                        (0.02, v["n_full"]), xycoords=("axes fraction", "data"), xytext=(0, 4),
                        textcoords="offset points", fontsize=9, color=INK)
        style(ax, "Запрошено одновременных комнат", "Удержано пар в пределах требований")
        ax.set_title(PLACEMENT_NAME.get(pl, pl), color=INK, fontsize=11, loc="left")
        ax.set_xlim(0, maxn * 1.08 + 0.5)
        ax.set_ylim(0, maxn * 1.08 + 0.5)
        ax.legend(frameon=False, fontsize=8.5, loc="upper left")
    fig.suptitle("Ёмкость: медиана и диапазон min–max повторов", color=INK, fontsize=12, x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(out / "capacity.png", dpi=150)
    fig.savefig(out / "capacity.svg")
    plt.close(fig)


def latency_plot(summary, profile, out: Path):
    th = profile.get("thresholds", {})
    panels = [("rtt_p95_ms", "Медиа RTT p95, мс", th.get("rtt_p95_ms")),
              ("chat_p95_ms", "Чат p95, мс", th.get("chat_p95_ms")),
              ("face_latency_p95_ms", "Рамка лица p95, мс", th.get("face_latency_p95_ms")),
              ("transcript_p95_s", "Транскрипт p95, с", th.get("transcript_p95_s"))]
    g = group_steps(summary)
    fig, axes = plt.subplots(2, 2, figsize=(11, 7.5))
    for ax, (key, title, limit) in zip(axes.flat, panels):
        any_data = False
        for (pl, ser), steps in sorted(g.items()):
            ns = sorted(steps)
            ys = [statistics.median([v for v in (fnum(r.get(key)) for r in steps[n]) if v is not None] or [float("nan")]) for n in ns]
            if all(y != y for y in ys):
                continue
            any_data = True
            ax.plot(ns, ys, color=SERIES_COLOR[ser], linewidth=2, marker="o", markersize=8, markeredgecolor="white",
                    markeredgewidth=2, linestyle="-" if pl == "server" else "--",
                    label=f"{ser} · {'сервер' if pl == 'server' else 'пользоват.'}")
        if limit is not None and any_data:
            ax.axhline(limit, color=CRIT, linewidth=1, linestyle="--")
            ax.annotate(f"порог {limit:g}", (1.0, limit), xycoords=("axes fraction", "data"), xytext=(-4, 4),
                        textcoords="offset points", ha="right", fontsize=8.5, color=INK)
        style(ax, "Комнаты", "")
        if any_data:
            ax.legend(frameon=False, fontsize=8)
        else:
            empty(ax)
        ax.set_title(title, loc="left", fontsize=10, color=INK)
    fig.tight_layout()
    fig.savefig(out / "latency.png", dpi=150)
    plt.close(fig)


def resources_plot(samples, out: Path):
    metrics = [("cpu_pct", "CPU, %"), ("mem_used_gb", "Память, ГиБ"), ("net_tx_mbps", "Сеть: отправка, Мбит/с"),
               ("loss_video", "Потери RTP видео, доля"), ("fps_in", "Кадров/с у получателя"), ("queue_age_s", "Возраст очереди речи, с")]
    by = defaultdict(lambda: defaultdict(list))
    for s in samples:
        v = fnum(s["value"])
        if v is None:
            continue
        by[(s["series"], s["metric"])][int(float(s["target_n"] or 0))].append(v)
    fig, axes = plt.subplots(2, 3, figsize=(13, 7))
    for ax, (m, title) in zip(axes.flat, metrics):
        drew = False
        for ser in ("A", "B", "C", "D", "E"):
            d = by.get((ser, m))
            if not d:
                continue
            ns = sorted(d)
            ax.plot(ns, [statistics.median(d[n]) for n in ns], color=SERIES_COLOR[ser], linewidth=2, marker="o",
                    markersize=8, markeredgecolor="white", markeredgewidth=2, label=ser)
            drew = True
        style(ax, "Комнаты", "")
        if drew:
            ax.legend(frameon=False, fontsize=8)
        else:
            empty(ax)
        ax.set_title(title + " (медиана за интервал)", loc="left", fontsize=10, color=INK)
    fig.tight_layout()
    fig.savefig(out / "resources.png", dpi=150)
    plt.close(fig)


def report_md(d: Path, summary, verdict, profile, env):
    lines = ["# Отчёт о нагрузочных испытаниях «Связь»", ""]
    if env.get("note"):
        lines += [f"> {env['note']}", ""]
    lines += ["## Стенд", "", "| Параметр | Значение |", "| --- | --- |"]
    for k, v in env.items():
        if k != "note":
            lines.append(f"| {k} | {v} |")
    lines += ["", "## Главный график", "", "![capacity](capacity.png)", "", "![latency](latency.png)", "",
              "![resources](resources.png)", "", "## Итог по сериям", "",
              "| Серия и размещение | Подтверждено пар | Проверено участников | Первая неуспешная ступень | Причина | Подтверждение 30 мин |",
              "| --- | ---: | ---: | ---: | --- | --- |"]
    for pl in ("server", "user"):
        for ser in ("A", "B", "C", "D", "E"):
            v = (verdict.get(pl) or {}).get(ser)
            if not v:
                continue
            n = v.get("n_full")
            n_txt = "—" if n is None else (f"не менее {n}" if v.get("lower_bound") else str(n))
            part = "—" if n is None else str(2 * n)
            lines.append(f"| {ser} · {'сервер' if pl == 'server' else 'пользовательский стенд'} | {n_txt} | {part} | "
                         f"{v.get('first_fail') or '—'} | {v.get('reason') or '—'} | {v.get('confirm') or '—'} |")
    lines += ["", "Знак «—» означает отсутствие измерения.", "", "## Сводка по ступеням", "",
              "| Серия | Размещение | Повтор | N | В норме | Итог | Нарушено |", "| --- | --- | ---: | ---: | ---: | --- | --- |"]
    for r in summary:
        lines.append(f"| {r['series']} | {r['placement']} | {r['repeat']} | {r['target_n']} | {r['actual_ok_n']} | "
                     f"{'пройдена' if r['passed'] in ('True', 'true', '1') else 'провал'} | {r['violated'] or ''} |")
    for pl, vs in verdict.items():
        for ser, v in vs.items():
            if v.get("ops"):
                lines.append(f"\nОриентир эксплуатации {ser} ({pl}): {v['ops']}")
    lines += ["", "## Воспроизведение", "", "```", f"python loadtest/plot_report.py {d.as_posix()}", "```", "",
              "Графики строятся только из сохранённых данных; точки за пределами измеренной нагрузки не экстраполируются."]
    (d / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(path: str) -> int:
    d = Path(path)
    summary, samples, verdict, profile, env = load(d)
    if not summary:
        print("Нет summary.csv: нечего строить")
        return 1
    capacity_plot(summary, verdict, d)
    latency_plot(summary, profile, d)
    resources_plot(samples, d)
    report_md(d, summary, verdict, profile, env)
    print("Готово:", ", ".join(p.name for p in sorted(d.glob("*.png"))) + ", report.md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
