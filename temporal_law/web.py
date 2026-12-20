"""The time web ("pavučinka"): the graph behind one answer, drawn on a time axis.

For each provision the answer used, one lane:
  - the provision on the left, with a thread to each of its versions,
  - each version as a bar from valid_from to valid_to,
  - each amendment as a diamond above the day its version starts, tied to that version,
  - the version in force on the question's date filled in berry; the others pale.
A dashed line marks the question's date, and a hatched zone marks the time before our data starts
(the knowledge horizon): the graph knows nothing there, and the drawing says so.

Pure functions, no Streamlit and no database: lanes come in as plain dicts, SVG goes out.
"""

from datetime import date, timedelta

W = 440                     # drawing width
X0, X1 = 92, W - 16         # time axis spans this
LANE_H = 74
TOP = 46

BERRY, DARK, PALE, INK, MUTED, GRID = "#b5577c", "#7a3b4a", "#f3d9d5", "#141414", "#8a6670", "#e7c3c9"


def _d(x) -> date:
    if hasattr(x, "to_native"):
        return x.to_native()
    return x if isinstance(x, date) else date.fromisoformat(str(x))


def _sk(d: date) -> str:
    return f"{d.day}. {d.month}. {d.year}"


def _esc(t) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def pick_lanes(lanes: list[dict], limit: int = 3) -> list[dict]:
    """Provisions that actually changed are the interesting ones; keep the search order otherwise."""
    ranked = sorted(enumerate(lanes), key=lambda il: (len(il[1]["versions"]) < 2, il[0]))
    return [lane for _, lane in ranked[:limit]]


def web_svg(lanes: list[dict], asked: date, horizon: date | None, today: date) -> str:
    """lanes: [{"id": "§1:2", "versions": [{"from": date, "to": date|None, "baseline": bool,
                                           "amendments": [str]}]}]"""
    asked, today = _d(asked), _d(today)
    starts = [_d(v["from"]) for lane in lanes for v in lane["versions"]]
    lo = min([asked, today] + ([horizon] if horizon else []) + starts) - timedelta(days=45)
    hi = max([asked, today] + starts) + timedelta(days=75)
    span = (hi - lo).days or 1

    def x(d) -> float:
        return X0 + (_d(d) - lo).days / span * (X1 - X0)

    h = TOP + LANE_H * max(len(lanes), 1) + 40
    out = [f"<svg viewBox='0 0 {W} {h}' width='100%' xmlns='http://www.w3.org/2000/svg' "
           f"font-family='Source Sans Pro, sans-serif' role='img' aria-label='Časová pavučinka'>",
           "<defs><pattern id='hatch' width='6' height='6' patternUnits='userSpaceOnUse' patternTransform='rotate(45)'>"
           f"<line x1='0' y1='0' x2='0' y2='6' stroke='{GRID}' stroke-width='2'/></pattern></defs>"]

    bottom = h - 26
    # knowledge horizon: everything left of it is unknown to the graph
    if horizon:
        out.append(f"<rect x='{X0}' y='{TOP - 14}' width='{max(x(horizon) - X0, 0):.1f}' "
                   f"height='{bottom - TOP + 14}' fill='url(#hatch)'/>")
        hx = max(x(horizon) - 4, X0 + 50)
        out.append(f"<text x='{hx:.1f}' y='{bottom - 6}' font-size='12' font-weight='700' text-anchor='end' fill='{MUTED}'>bez údajov</text>")
        out.append(f"<line x1='{x(horizon):.1f}' x2='{x(horizon):.1f}' y1='{TOP - 14}' y2='{bottom}' "
                   f"stroke='{MUTED}' stroke-width='1'/>")

    # time axis with year ticks
    out.append(f"<line x1='{X0}' x2='{X1}' y1='{bottom}' y2='{bottom}' stroke='{MUTED}' stroke-width='1'/>")
    for year in range(lo.year, hi.year + 2):
        for month in ((1, 7) if span < 3 * 365 else (1,)):
            t = date(year, month, 1)
            if lo <= t <= hi:
                label = str(year) if month == 1 else "VII"
                out.append(f"<line x1='{x(t):.1f}' x2='{x(t):.1f}' y1='{bottom}' y2='{bottom + 4}' stroke='{MUTED}'/>"
                           f"<text x='{x(t):.1f}' y='{bottom + 17}' font-size='12' font-weight='700' text-anchor='middle' "
                           f"fill='{MUTED}'>{label}</text>")

    for i, lane in enumerate(lanes):
        y_mid = TOP + i * LANE_H + 40          # version bars
        y_am = TOP + i * LANE_H + 12           # amendment diamonds
        node_x, node_y = 40, y_mid
        out.append(f"<line x1='{X0 - 6}' x2='{X1}' y1='{y_mid}' y2='{y_mid}' stroke='{GRID}' stroke-dasharray='2 3'/>")
        for v in sorted(lane["versions"], key=lambda v: _d(v["from"])):
            a, b = _d(v["from"]), _d(v["to"]) if v["to"] else hi
            in_force = a <= asked and (v["to"] is None or asked < _d(v["to"]))
            bx, bw = x(a), max(x(b) - x(a) - 2, 4)
            # thread from the provision to its version: the "web"
            out.append(f"<path d='M{node_x + 30} {node_y} C {node_x + 60} {node_y}, {bx - 20} {y_mid}, {bx} {y_mid}' "
                       f"fill='none' stroke='{BERRY if in_force else GRID}' stroke-width='{1.6 if in_force else 1}'/>")
            fill, stroke = (BERRY, DARK) if in_force else ("#fff", BERRY)
            out.append(f"<rect x='{bx:.1f}' y='{y_mid - 8}' width='{bw:.1f}' height='16' rx='8' fill='{fill}' "
                       f"stroke='{stroke}' stroke-width='1.2'><title>{_esc(lane['id'])}: od {_sk(a)}"
                       f"{'' if v['to'] is None else ' do ' + _sk(_d(v['to']) - timedelta(days=1))}</title></rect>")
            amendments = [m for m in v["amendments"] if m != "baseline"]
            if amendments and not v["baseline"]:
                # the amendment that created this version, tied to the version's first day
                out.append(f"<line x1='{bx:.1f}' x2='{bx:.1f}' y1='{y_am + 6}' y2='{y_mid - 8}' stroke='{DARK}' stroke-width='1'/>")
                out.append(f"<path d='M{bx:.1f} {y_am - 6} l6 6 l-6 6 l-6 -6 z' fill='{DARK}'/>")
                out.append(f"<text x='{bx + 9:.1f}' y='{y_am + 4}' font-size='12' font-weight='700' fill='{DARK}'>"
                           f"{_esc(', '.join(amendments))}</text>")
        # the provision node
        out.append(f"<rect x='{node_x - 34}' y='{node_y - 11}' width='68' height='22' rx='11' fill='#fff' "
                   f"stroke='{DARK}' stroke-width='1.4'/>")
        out.append(f"<text x='{node_x}' y='{node_y + 4}' font-size='13' font-weight='800' text-anchor='middle' "
                   f"fill='{INK}'>{_esc(lane['id'])}</text>")

    if not lanes:
        out.append(f"<text x='{(X0 + X1) / 2}' y='{TOP + 30}' font-size='13' font-weight='700' text-anchor='middle' fill='{MUTED}'>"
                   "do grafu som nešla: dátum je pred začiatkom údajov</text>")

    # the question's date, drawn last so it sits on top
    qx = x(asked)
    out.append(f"<line x1='{qx:.1f}' x2='{qx:.1f}' y1='{TOP - 24}' y2='{bottom}' stroke='{INK}' "
               f"stroke-width='1.2' stroke-dasharray='4 3'/>")
    anchor = "end" if qx > W * 0.7 else "start"
    out.append(f"<text x='{qx + (-4 if anchor == 'end' else 4):.1f}' y='{TOP - 26}' font-size='12.5' font-weight='800' "
               f"text-anchor='{anchor}' fill='{INK}'>otázka: {_sk(asked)}</text>")
    out.append("</svg>")
    return "".join(out)
