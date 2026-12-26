#!/usr/bin/env python3
"""Fetch real GitHub activity for abdalla-3077 and render animated SIGNAL.HUD SVGs (dark + light).

Uses only Python stdlib. Designed to run daily inside GitHub Actions with the built-in GITHUB_TOKEN.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

USERNAME = os.environ.get("GH_USERNAME", "abdalla-3077")
OUT_DIR = Path(__file__).resolve().parent.parent / "assets"
OUT_DIR.mkdir(parents=True, exist_ok=True)

THEMES = {
    "dark": {
        "bg": "#0b0d10",
        "rail": "#07080a",
        "surface": "#13161b",
        "elevated": "#181c23",
        "primary": "#ff6b2c",
        "primary_ink": "#190903",
        "emerald": "#34d399",
        "ink": "#f2f3f5",
        "ink_soft": "#c8cdd6",
        "muted": "#9ba1ad",
        "border": "#262a33",
        "border_strong": "#3a404d",
        "grid": "#171b22",
        "tick": "#2a303a",
        "heat": ["#1c2128", "#4d2211", "#8a3412", "#d9521b", "#ff6b2c"],
    },
    "light": {
        "bg": "#f6f6f3",
        "rail": "#e9e9e3",
        "surface": "#ffffff",
        "elevated": "#ecece6",
        "primary": "#e25319",
        "primary_ink": "#ffffff",
        "emerald": "#059669",
        "ink": "#111317",
        "ink_soft": "#343840",
        "muted": "#52555e",
        "border": "#d8d8d0",
        "border_strong": "#b8b8ae",
        "grid": "#e8e8e1",
        "tick": "#c8c8be",
        "heat": ["#ecece6", "#f7d5c6", "#f0a281", "#e87243", "#e25319"],
    },
}

FONT_MONO = "'JetBrains Mono', 'Fira Code', ui-monospace, 'SFMono-Regular', Menlo, Consolas, monospace"

GRAPHQL_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    repositories(ownerAffiliations: OWNER, first: 100, orderBy: {field: PUSHED_AT, direction: DESC}) {
      totalCount
      nodes {
        nameWithOwner
        pushedAt
      }
    }
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            contributionLevel
          }
        }
      }
      commitContributionsByRepository(maxRepositories: 100) {
        repository {
          nameWithOwner
        }
        contributions(first: 100) {
          nodes {
            occurredAt
            commitCount
          }
        }
      }
    }
  }
}
"""

LEVEL_MAP = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def week_bucket(date_obj: dt.date) -> dt.date:
    """Return the Monday date for ISO-like weekly grouping."""
    return date_obj - dt.timedelta(days=date_obj.weekday())


def http_json(url: str, *, headers: dict[str, str], payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_via_graphql(token: str) -> dict:
    today = dt.datetime.now(dt.timezone.utc)
    from_dt = today - dt.timedelta(days=365)
    payload = {
        "query": GRAPHQL_QUERY,
        "variables": {
            "login": USERNAME,
            "from": from_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": today.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "abdalla-3077-signal-hud",
    }
    res = http_json("https://api.github.com/graphql", headers=headers, payload=payload)
    if "errors" in res:
        raise RuntimeError(f"GraphQL error: {res['errors']}")

    user = res["data"]["user"]
    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]
    total_repos = user["repositories"]["totalCount"]

    # Last 26 weeks for the heatmap (7 rows x 26 cols)
    all_weeks = cal["weeks"][-26:]
    heatmap_cols: list[list[int]] = []
    daily_counts: dict[dt.date, int] = {}
    for w in all_weeks:
        col = []
        for d in w["contributionDays"]:
            level = LEVEL_MAP.get(d["contributionLevel"], 0)
            col.append(level)
            day_dt = dt.date.fromisoformat(d["date"])
            daily_counts[day_dt] = d["contributionCount"]
        while len(col) < 7:
            col.append(0)
        heatmap_cols.append(col[:7])

    # Last 12 Monday-aligned weeks for the dual-metric chart
    current_monday = week_bucket(today.date())
    week_starts = [current_monday - dt.timedelta(weeks=i) for i in range(11, -1, -1)]
    weekly_commits: dict[dt.date, int] = defaultdict(int)
    for d, cnt in daily_counts.items():
        wb = week_bucket(d)
        if wb in week_starts:
            weekly_commits[wb] += cnt

    weekly_repos: dict[dt.date, set[str]] = defaultdict(set)
    touched_repos_12w: set[str] = set()
    for entry in cc["commitContributionsByRepository"]:
        repo_name = entry["repository"]["nameWithOwner"]
        for node in entry["contributions"]["nodes"]:
            node_dt = dt.date.fromisoformat(node["occurredAt"][:10])
            wb = week_bucket(node_dt)
            if wb in week_starts:
                weekly_repos[wb].add(repo_name)
                touched_repos_12w.add(repo_name)

    # Also include repos pushed to within the 12-week window (count only, no names exposed)
    for repo_node in user["repositories"].get("nodes", []):
        pushed_at = repo_node.get("pushedAt")
        if not pushed_at:
            continue
        p_dt = dt.date.fromisoformat(pushed_at[:10])
        wb = week_bucket(p_dt)
        if wb in week_starts:
            weekly_repos[wb].add(repo_node["nameWithOwner"])
            touched_repos_12w.add(repo_node["nameWithOwner"])

    weeks_data = [
        {
            "label": ws.strftime("%m/%d"),
            "commits": weekly_commits[ws],
            "projects": len(weekly_repos[ws]),
        }
        for ws in week_starts
    ]

    return {
        "source": "GITHUB GRAPHQL API",
        "total_contributions": cal["totalContributions"],
        "total_repos": total_repos,
        "active_projects_12w": len(touched_repos_12w),
        "heatmap_cols": heatmap_cols,
        "weeks": weeks_data,
        "updated_at": today.strftime("%Y-%m-%d %H:%M UTC"),
    }


def fetch_via_rest_fallback() -> dict:
    """Best-effort public REST fallback when no GITHUB_TOKEN is set locally."""
    headers = {"User-Agent": "abdalla-3077-signal-hud", "Accept": "application/vnd.github+json"}
    user = http_json(f"https://api.github.com/users/{USERNAME}", headers=headers)
    total_repos = int(user.get("public_repos", 0))

    # Paginate public events (GitHub exposes up to ~300 events / 90 days)
    events: list[dict] = []
    for page in range(1, 4):
        try:
            batch = http_json(
                f"https://api.github.com/users/{USERNAME}/events/public?per_page=100&page={page}",
                headers=headers,
            )
            if not batch:
                break
            events.extend(batch)
        except urllib.error.HTTPError:
            break

    today = dt.datetime.now(dt.timezone.utc).date()
    current_monday = week_bucket(today)
    week_starts = [current_monday - dt.timedelta(weeks=i) for i in range(11, -1, -1)]
    daily_counts: dict[dt.date, int] = defaultdict(int)
    weekly_commits: dict[dt.date, int] = defaultdict(int)
    weekly_repos: dict[dt.date, set[str]] = defaultdict(set)
    touched_12w: set[str] = set()

    for ev in events:
        created = dt.date.fromisoformat(ev["created_at"][:10])
        ev_type = ev.get("type", "")
        repo_name = ev.get("repo", {}).get("name", "")
        count = 1
        if ev_type == "PushEvent":
            count = max(1, len(ev.get("payload", {}).get("commits", [])) or int(ev.get("payload", {}).get("size", 1)))
        daily_counts[created] += count
        wb = week_bucket(created)
        if wb in week_starts:
            weekly_commits[wb] += count
            if repo_name:
                weekly_repos[wb].add(repo_name)
                touched_12w.add(repo_name)

    # Build 26-week x 7-day heatmap from available event dates
    start_day = today - dt.timedelta(days=26 * 7 - 1)
    max_day = max(daily_counts.values(), default=1)
    heatmap_cols: list[list[int]] = []
    for w_idx in range(26):
        col = []
        for d_idx in range(7):
            d = start_day + dt.timedelta(days=w_idx * 7 + d_idx)
            c = daily_counts.get(d, 0)
            if c == 0:
                lvl = 0
            else:
                ratio = c / max_day
                lvl = 4 if ratio >= 0.75 else 3 if ratio >= 0.45 else 2 if ratio >= 0.2 else 1
            col.append(lvl)
        heatmap_cols.append(col)

    weeks_data = [
        {
            "label": ws.strftime("%m/%d"),
            "commits": weekly_commits[ws],
            "projects": len(weekly_repos[ws]),
        }
        for ws in week_starts
    ]

    return {
        "source": "GITHUB PUBLIC API",
        "total_contributions": sum(daily_counts.values()),
        "total_repos": total_repos,
        "active_projects_12w": len(touched_12w),
        "heatmap_cols": heatmap_cols,
        "weeks": weeks_data,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }


def ruler_ticks(x: int, y_start: int, y_end: int, step: int, color: str, side: str = "left") -> str:
    lines = []
    for i, y in enumerate(range(y_start, y_end + 1, step)):
        length = 8 if i % 5 == 0 else 4
        x1 = x if side == "left" else x - length
        x2 = x + length if side == "left" else x
        lines.append(f'<line x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" stroke="{color}" stroke-width="1"/>')
    return "\n    ".join(lines)


def corner_reticles(x: int, y: int, w: int, h: int, size: int, color: str) -> str:
    return f"""
    <path d="M{x},{y+size} L{x},{y} L{x+size},{y}" fill="none" stroke="{color}" stroke-width="1.5"/>
    <path d="M{x+w-size},{y} L{x+w},{y} L{x+w},{y+size}" fill="none" stroke="{color}" stroke-width="1.5"/>
    <path d="M{x},{y+h-size} L{x},{y+h} L{x+size},{y+h}" fill="none" stroke="{color}" stroke-width="1.5"/>
    <path d="M{x+w-size},{y+h} L{x+w},{y+h} L{x+w},{y+h-size}" fill="none" stroke="{color}" stroke-width="1.5"/>
    """


def smooth_path(points: list[tuple[float, float]]) -> str:
    if not points:
        return ""
    if len(points) == 1:
        return f"M{points[0][0]:.1f},{points[0][1]:.1f}"
    parts = [f"M{points[0][0]:.1f},{points[0][1]:.1f}"]
    for i in range(1, len(points)):
        x0, y0 = points[i - 1]
        x1, y1 = points[i]
        mx = (x0 + x1) / 2.0
        parts.append(f"C{mx:.1f},{y0:.1f} {mx:.1f},{y1:.1f} {x1:.1f},{y1:.1f}")
    return " ".join(parts)


def render_hud(mode: str, data: dict) -> str:
    t = THEMES[mode]
    W, H = 1200, 232

    # --- LEFT PANEL: 26-week x 7-day real contribution heatmap ---
    cell = 11
    gap = 4
    ox, oy = 48, 56
    heat_rects: list[str] = []
    cols = data["heatmap_cols"]
    for c_idx, col in enumerate(cols):
        for r_idx, lvl in enumerate(col):
            x = ox + c_idx * (cell + gap)
            y = oy + r_idx * (cell + gap)
            color = t["heat"][min(max(lvl, 0), 4)]
            anim = ""
            if lvl >= 3:
                dur = f"{2.6 + ((r_idx * 7 + c_idx * 3) % 5) * 0.45:.2f}s"
                begin = f"{((r_idx * 5 + c_idx * 2) % 9) * 0.35:.2f}s"
                anim = f'<animate attributeName="opacity" values="1;0.48;1" dur="{dur}" begin="{begin}" repeatCount="indefinite"/>'
            heat_rects.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" fill="{color}">{anim}</rect>')

    # --- RIGHT PANEL: Real 12-week Commits (orange line + area) & Projects Touched (emerald bars) ---
    weeks = data["weeks"]
    chart_x, chart_y, chart_w, chart_h = 496, 62, 650, 96
    max_commits = max((w["commits"] for w in weeks), default=0)
    max_commits_scale = max(1, max_commits)
    max_projects = max((w["projects"] for w in weeks), default=0)
    max_projects_scale = max(1, max_projects)

    step = chart_w / max(1, len(weeks) - 1)
    commit_pts: list[tuple[float, float]] = []
    project_bars: list[str] = []
    week_labels: list[str] = []
    commit_dots: list[str] = []

    for i, w in enumerate(weeks):
        px = chart_x + i * step
        cy = chart_y + chart_h - (w["commits"] / max_commits_scale) * (chart_h - 14)
        commit_pts.append((px, cy))

        # Emerald project count bar rising from baseline
        bh = (w["projects"] / max_projects_scale) * (chart_h * 0.58) if w["projects"] > 0 else 2
        by = chart_y + chart_h - bh
        delay = f"{i * 0.08:.2f}s"
        project_bars.append(
            f'<rect x="{px - 8:.1f}" y="{by:.1f}" width="16" height="{bh:.1f}" fill="{t["emerald"]}" opacity="0.28">'
            f'<animate attributeName="opacity" values="0.18;0.42;0.18" dur="3.6s" begin="{delay}" repeatCount="indefinite"/>'
            f'</rect>'
            f'<line x1="{px - 8:.1f}" y1="{by:.1f}" x2="{px + 8:.1f}" y2="{by:.1f}" stroke="{t["emerald"]}" stroke-width="1.5" opacity="0.9"/>'
        )

        # Data dot on commit curve
        is_last = i == len(weeks) - 1
        dot_r = 4 if is_last else 2.5
        dot_pulse = (
            '<animate attributeName="r" values="4;6.2;4" dur="1.8s" repeatCount="indefinite"/>'
            if is_last
            else ""
        )
        commit_dots.append(
            f'<circle cx="{px:.1f}" cy="{cy:.1f}" r="{dot_r}" fill="{t["primary"]}" stroke="{t["bg"]}" stroke-width="1.2">{dot_pulse}</circle>'
        )

        # Show every other week label + NOW
        if i == len(weeks) - 1:
            week_labels.append(
                f'<text x="{px:.1f}" y="{chart_y + chart_h + 15}" text-anchor="end" class="mono" font-size="8.5" font-weight="700" fill="{t["primary"]}">NOW</text>'
            )
        elif i % 2 == 0:
            week_labels.append(
                f'<text x="{px:.1f}" y="{chart_y + chart_h + 15}" text-anchor="middle" class="mono" font-size="8.5" fill="{t["muted"]}">{esc(w["label"])}</text>'
            )

    commit_line = smooth_path(commit_pts)
    area_path = (
        f"{commit_line} L{commit_pts[-1][0]:.1f},{chart_y + chart_h:.1f} "
        f"L{commit_pts[0][0]:.1f},{chart_y + chart_h:.1f} Z"
    )
    total_12w_commits = sum(w["commits"] for w in weeks)
    latest_week = weeks[-1] if weeks else {"commits": 0, "projects": 0}
    c_word = "COMMIT" if latest_week["commits"] == 1 else "COMMITS"
    p_word = "PROJECT" if latest_week["projects"] == 1 else "PROJECTS"
    total_fmt = f"{data['total_contributions']:,}"
    is_live_gql = data["source"] == "GITHUB GRAPHQL API"
    contrib_label = "CONTRIBUTIONS" if is_live_gql else "PUBLIC EVENTS (90D)"

    # Animated equalizer bars in bottom status strip
    eq_bars = []
    for i in range(10):
        bx = 1044 + i * 10
        h_min = 4
        h_max = 10 + (i * 5) % 9
        dur = f"{0.6 + (i % 4) * 0.22:.2f}s"
        bar_col = t["primary"] if i % 3 != 0 else t["emerald"]
        eq_bars.append(
            f'<rect x="{bx}" y="204" width="5" height="{h_min}" fill="{bar_col}">'
            f'<animate attributeName="height" values="{h_min};{h_max};{h_min}" dur="{dur}" repeatCount="indefinite"/>'
            f'<animate attributeName="y" values="{216 - h_min};{216 - h_max};{216 - h_min}" dur="{dur}" repeatCount="indefinite"/>'
            f'</rect>'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="Live GitHub Signal HUD for {esc(USERNAME)}">
  <defs>
    <pattern id="hgrid-{mode}" width="24" height="24" patternUnits="userSpaceOnUse">
      <path d="M 24 0 L 0 0 0 24" fill="none" stroke="{t['grid']}" stroke-width="1"/>
    </pattern>
    <linearGradient id="areaGrad-{mode}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{t['primary']}" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="{t['primary']}" stop-opacity="0.01"/>
    </linearGradient>
    <linearGradient id="hbeam-{mode}" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="{t['primary']}" stop-opacity="0"/>
      <stop offset="50%" stop-color="{t['primary']}" stop-opacity="1"/>
      <stop offset="100%" stop-color="{t['primary']}" stop-opacity="0"/>
    </linearGradient>
    <clipPath id="hbclip-{mode}">
      <rect x="24" y="0" width="{W - 48}" height="{H}"/>
    </clipPath>
    <style>
      .mono {{ font-family: {FONT_MONO}; }}
      @keyframes pulseHud {{
        0%, 100% {{ opacity: 1; }}
        50% {{ opacity: 0.25; }}
      }}
      .pulse {{ animation: pulseHud 1.8s ease-in-out infinite; }}
    </style>
  </defs>

  <rect width="{W}" height="{H}" fill="{t['rail']}"/>
  <rect x="24" y="1" width="{W - 48}" height="{H - 2}" fill="{t['surface']}" stroke="{t['border']}" stroke-width="1"/>
  <rect x="25" y="2" width="{W - 50}" height="{H - 40}" fill="url(#hgrid-{mode})" opacity="0.5"/>
  <g>
    {ruler_ticks(0, 10, H - 10, 12, t['tick'], "left")}
    {ruler_ticks(W, 10, H - 10, 12, t['tick'], "right")}
  </g>

  <!-- Header Strip -->
  <rect x="24" y="1" width="{W - 48}" height="32" fill="{t['elevated']}"/>
  <line x1="24" y1="33" x2="{W - 24}" y2="33" stroke="{t['border']}" stroke-width="1"/>
  <rect x="46" y="14" width="6" height="6" fill="{t['emerald']}" class="pulse"/>
  <text x="60" y="21" class="mono" font-size="10.5" font-weight="600" letter-spacing="1.3" fill="{t['ink_soft']}">SIGNAL.HUD // REAL GITHUB ACTIVITY</text>
  <text x="1148" y="21" text-anchor="end" class="mono" font-size="9.5" letter-spacing="1.2" fill="{t['primary']}">{total_fmt} {contrib_label} · {data['total_repos']} REPOS</text>

  <!-- LEFT PANEL: 26-Week Contribution Heatmap -->
  <text x="48" y="48" class="mono" font-size="8.5" letter-spacing="1.2" fill="{t['muted']}">26W CONTRIBUTION HEATMAP</text>
  <text x="434" y="48" text-anchor="end" class="mono" font-size="8.5" letter-spacing="1.1" fill="{t['emerald']}">@{esc(USERNAME.upper())}</text>
  {"".join(heat_rects)}
  <text x="48" y="177" class="mono" font-size="8.5" letter-spacing="1.2" fill="{t['muted']}">LESS</text>
  <rect x="78" y="169" width="8" height="8" fill="{t['heat'][0]}"/>
  <rect x="89" y="169" width="8" height="8" fill="{t['heat'][1]}"/>
  <rect x="100" y="169" width="8" height="8" fill="{t['heat'][2]}"/>
  <rect x="111" y="169" width="8" height="8" fill="{t['heat'][3]}"/>
  <rect x="122" y="169" width="8" height="8" fill="{t['heat'][4]}"/>
  <text x="136" y="177" class="mono" font-size="8.5" letter-spacing="1.2" fill="{t['muted']}">MORE</text>
  <text x="434" y="177" text-anchor="end" class="mono" font-size="8.5" letter-spacing="1.1" fill="{t['muted']}">UPDATED {esc(data['updated_at'])}</text>

  <!-- Vertical Divider -->
  <line x1="464" y1="33" x2="464" y2="194" stroke="{t['border']}" stroke-width="1"/>

  <!-- RIGHT PANEL: Weekly Commits vs Active Projects (Repos) -->
  <text x="496" y="48" class="mono" font-size="8.5" letter-spacing="1.2" fill="{t['primary']}">■ WEEKLY COMMITS ({total_12w_commits} / 12W)</text>
  <text x="748" y="48" class="mono" font-size="8.5" letter-spacing="1.2" fill="{t['emerald']}">■ PROJECTS WORKED ON ({data['active_projects_12w']} UNIQUE)</text>
  <text x="1146" y="48" text-anchor="end" class="mono" font-size="8.5" letter-spacing="1.1" fill="{t['muted']}">PEAK: {max_commits}C / {max_projects}P</text>

  <!-- Chart Horizontal Gridlines -->
  <line x1="{chart_x}" y1="{chart_y}" x2="{chart_x + chart_w}" y2="{chart_y}" stroke="{t['grid']}" stroke-width="1"/>
  <line x1="{chart_x}" y1="{chart_y + chart_h / 2:.1f}" x2="{chart_x + chart_w}" y2="{chart_y + chart_h / 2:.1f}" stroke="{t['grid']}" stroke-width="1" stroke-dasharray="4 4"/>
  <line x1="{chart_x}" y1="{chart_y + chart_h}" x2="{chart_x + chart_w}" y2="{chart_y + chart_h}" stroke="{t['border_strong']}" stroke-width="1"/>

  <!-- Emerald Project Bars -->
  {"".join(project_bars)}

  <!-- Orange Commit Area + Ghost + Animated Line -->
  <path d="{area_path}" fill="url(#areaGrad-{mode})"/>
  <path d="{commit_line}" fill="none" stroke="{t['primary']}" stroke-width="1.4" opacity="0.28"/>
  <path d="{commit_line}" fill="none" stroke="{t['primary']}" stroke-width="2.4" stroke-dasharray="900" stroke-dashoffset="900">
    <animate attributeName="stroke-dashoffset" values="900;0;0;-900" dur="5.6s" repeatCount="indefinite"/>
  </path>

  <!-- Scanline Sweep Across Chart -->
  <line x1="{chart_x}" y1="{chart_y}" x2="{chart_x}" y2="{chart_y + chart_h}" stroke="{t['primary']}" stroke-width="1" opacity="0.32">
    <animate attributeName="x1" from="{chart_x}" to="{chart_x + chart_w}" dur="4.2s" repeatCount="indefinite"/>
    <animate attributeName="x2" from="{chart_x}" to="{chart_x + chart_w}" dur="4.2s" repeatCount="indefinite"/>
  </line>

  <!-- Commit Dots & Week Labels -->
  {"".join(commit_dots)}
  {"".join(week_labels)}

  <!-- Bottom Status Strip -->
  <line x1="24" y1="194" x2="{W - 24}" y2="194" stroke="{t['border']}" stroke-width="1"/>
  <rect x="24" y="194" width="{W - 48}" height="37" fill="{t['bg']}"/>
  <g clip-path="url(#hbclip-{mode})">
    <rect x="-200" y="194" width="200" height="1.5" fill="url(#hbeam-{mode})">
      <animate attributeName="x" from="-200" to="1220" dur="4.5s" repeatCount="indefinite"/>
    </rect>
  </g>
  <text x="48" y="216" class="mono" font-size="9.5" letter-spacing="1.2" fill="{t['muted']}">THIS WEEK: {latest_week['commits']} {c_word} · {latest_week['projects']} {p_word}  |  SRC: {esc(data['source'])}</text>
  <text x="1032" y="216" text-anchor="end" class="mono" font-size="9.5" letter-spacing="1.3" fill="{t['emerald']}">AUTO-SYNC DAILY</text>
  {"".join(eq_bars)}

  {corner_reticles(24, 1, W - 48, H - 2, 10, t['primary'])}
</svg>
"""


def main() -> None:
    token = os.environ.get("GITHUB_TOKEN") or ""
    if token:
        try:
            data = fetch_via_graphql(token)
        except Exception as exc:
            print(f"GraphQL fetch failed ({exc}), falling back to public REST API...")
            data = fetch_via_rest_fallback()
    else:
        data = fetch_via_rest_fallback()

    for mode in ("dark", "light"):
        out_path = OUT_DIR / f"activity-hud-{mode}.svg"
        out_path.write_text(render_hud(mode, data), encoding="utf-8")
        print(f"Wrote {out_path}")

    print(
        f"Source={data['source']} total={data['total_contributions']} "
        f"repos={data['total_repos']} active_12w={data['active_projects_12w']}"
    )


if __name__ == "__main__":
    main()
