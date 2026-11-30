"""The run timeline chart: one row per step or action, bars for durations, markers for events
and decisions. Failures are red, escalations orange, retries amber; every marker is labelled."""
import plotly.graph_objects as go

COLORS = {"done": "#2a78d6", "failed": "#e34948", "rejected": "#e34948", "escalated": "#eb6834",
          "retried": "#eda100", "duplicate": "#6250d6", "pending": "#898781",
          "processing": "#898781"}
KIND_LABEL = {"step": "Step", "llm": "LLM", "kev": "Kev", "event": "Event",
              "transition": "State", "approval": "Approval", "outbox": "Outbox",
              "decision": "Decision", "restart": "Restart"}


def figure(entries, title: str = "") -> go.Figure:
    fig = go.Figure()
    rows = []
    for e in entries:
        label = f"{KIND_LABEL.get(e.kind, e.kind)}: {e.name}"[:60]
        rows.append(label)
        color = COLORS.get(e.status, "#2a78d6")
        hover = f"{label}<br>{e.status}<br>{e.detail}"[:400]
        if e.end is not None and e.duration and e.duration > 0:
            fig.add_trace(go.Bar(
                x=[e.duration * 1000], base=[e.start.isoformat()], y=[label], orientation="h",
                marker_color=color, width=0.6, showlegend=False,
                hovertemplate=hover + f"<br>{e.duration:.2f} s<extra></extra>"))
        else:
            symbol = "x" if e.status in ("failed", "rejected") else (
                "diamond" if e.kind in ("decision", "approval", "transition") else "circle")
            fig.add_trace(go.Scatter(
                x=[e.start.isoformat()], y=[label], mode="markers+text", showlegend=False,
                marker=dict(size=11, color=color, symbol=symbol, line=dict(width=1, color="white")),
                text=[e.status if e.status != "done" else ""], textposition="middle right",
                hovertemplate=hover + "<extra></extra>"))
    order = list(dict.fromkeys(rows))
    fig.update_yaxes(categoryorder="array", categoryarray=order[::-1], showgrid=False)
    fig.update_xaxes(type="date", title="Time (UTC)", showgrid=True)
    fig.update_layout(title=title, height=max(320, 26 * len(order) + 120),
                      margin=dict(l=10, r=40, t=50 if title else 20, b=10), barmode="overlay")
    return fig
