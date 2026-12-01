"""Render a GitHub-friendly personal forecast record from a SportsPredict export."""

from __future__ import annotations

import argparse
import html
import json
import math
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
MISSING = "—"


def _text(value: str | None) -> str:
    """Keep source text readable inside a Markdown table or heading."""
    if not value:
        return MISSING
    value = " ".join(value.split())
    return re.sub(r"([\\|*_\[\]\x60#~])", r"\\\1", html.escape(value, quote=False))


def _number(value: object, *, field: str, percentage: bool = False) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    if percentage and not 0 <= value <= 100:
        raise ValueError(f"{field} must be between 0 and 100")
    return value


def _count(value: object, *, field: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer")
    return value


def _percentage(value: object, *, field: str) -> str:
    number = _number(value, field=field, percentage=True)
    return MISSING if number is None else f"{number:g}%"


def _rbp(value: object, *, field: str) -> str:
    number = _number(value, field=field)
    if number is None:
        return MISSING
    return f"{number:+,.2f}" if number else "0.00"


def _link(label: str, value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} URL must be text")
    address = urlsplit(value)
    if address.scheme != "https" or address.hostname not in {"sportspredict.com", "www.sportspredict.com", "play.sportspredict.com"}:
        raise ValueError(f"{label} URL must use HTTPS on SportsPredict")
    return f"[{label}]({quote(value, safe=':/?=&%#-+._~')})"


def _overview(ranking: dict) -> list[tuple[str, str]]:
    metrics = []
    place = _count(ranking.get("place"), field="ranking.place")
    entrants = _count(ranking.get("entrants"), field="ranking.entrants")
    if place is not None:
        finish = f"{place:,} of {entrants:,}" if entrants is not None else f"{place:,}"
        metrics.append(("Global finish", finish))
    points = _number(ranking.get("rbp"), field="ranking.rbp")
    if points is not None:
        metrics.append(("Relative Brier Points", f"{points:,.2f}"))
    settled = _count(ranking.get("settled_forecasts"), field="ranking.settled_forecasts")
    if settled is not None:
        metrics.append(("Settled forecasts on SportsPredict", f"{settled:,}"))
    played = _count(ranking.get("matches_played"), field="ranking.matches_played")
    if played is not None:
        metrics.append(("Matches played on SportsPredict", f"{played:,}"))
    if ranking.get("avg_rbp_gap") is not None:
        gap = _rbp(ranking["avg_rbp_gap"], field="ranking.avg_rbp_gap")
        metrics.append(("Average RBP gap against the crowd", f"{gap} per forecast"))
    if ranking.get("gap_percentile") is not None:
        gap_pct = _percentage(ranking["gap_percentile"], field="ranking.gap_percentile")
        metrics.append(("Forecasters below my average gap", gap_pct))
    return metrics


def _match_title(match: dict, match_number: int) -> str:
    home, away, label = match.get("home"), match.get("away"), match.get("label")
    if not all(isinstance(team, str) and team.strip() for team in (home, away)):
        raise ValueError(f"match {match_number} requires home and away team names")
    if label is not None and not isinstance(label, str):
        raise ValueError(f"match {match_number} label must be text")
    title = f"{_text(home)} vs. {_text(away)}"
    return f"{title} · {_text(label)}" if label else title


def _forecast_row(row: dict, field: str) -> str:
    if not isinstance(row, dict):
        raise ValueError(f"{field} must be an object")
    question = row.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError(f"{field} requires question text")
    if row.get("probability") is None:
        raise ValueError(f"{field} requires my forecast probability")
    mine = _percentage(row["probability"], field=f"{field}.probability")
    crowd = _percentage(row.get("crowd"), field=f"{field}.crowd")
    outcome = row.get("outcome")
    if outcome is not None and not isinstance(outcome, str):
        raise ValueError(f"{field}.outcome must be text")
    score = _rbp(row.get("rbp"), field=f"{field}.rbp")
    return f"| {_text(question)} | {mine} | {crowd} | {_text(outcome)} | {score} |"


def render_results(data: dict) -> str:
    """Return the Markdown page without guessing missing values or totals."""
    if not isinstance(data, dict):
        raise ValueError("expected a results object")
    event = data.get("event", "2026 Jump Trading Probability Cup")
    ranking = data.get("ranking", {})
    matches = data.get("matches")
    if not isinstance(event, str) or not event.strip():
        raise ValueError("event must be nonempty text")
    if not isinstance(ranking, dict) or not isinstance(matches, list):
        raise ValueError("ranking must be an object and matches must be a list")

    source = _link("SportsPredict forecast history", data.get("source"))
    opening = "The probabilities on this page are mine from the Cup."
    if source:
        opening += f" {source}"
    lines = [f"# My {_text(event)} results", "", opening, ""]
    metrics = _overview(ranking)
    if metrics:
        lines.extend(("| Result | Value |", "| --- | ---: |", *(f"| {label} | {value} |" for label, value in metrics), ""))

    index = ["## Match index", "", "| Date | Match | Forecasts shown | Match RBP |", "| --- | --- | ---: | ---: |"]
    details = ["## Forecasts by match", ""]
    forecast_count = 0
    for match_number, match in enumerate(matches, start=1):
        if not isinstance(match, dict) or not isinstance(match.get("forecasts"), list):
            raise ValueError(f"match {match_number} requires a forecasts list")
        match_title = _match_title(match, match_number)
        date = match.get("date")
        if date is not None and not isinstance(date, str):
            raise ValueError(f"match {match_number} date must be text")
        date = _text(date)
        score = _rbp(match.get("rbp"), field=f"match {match_number}.rbp")
        rows = match["forecasts"]
        forecast_count += len(rows)
        settled = _count(match.get("settled_forecasts"), field=f"match {match_number}.settled_forecasts")
        shown = f"{len(rows):,}" if settled is None or settled == len(rows) else f"{len(rows):,} of {settled:,}"
        match_link = _link("Match on SportsPredict", match.get("url"))
        anchor = f"match-{match_number:03}"
        index.append(f"| {date} | [{match_title}](#{anchor}) | {shown} | {score} |")
        details.extend((f'<a name="{anchor}"></a>', "", f"### {match_title}", ""))
        context = [f"{shown} forecasts shown"]
        if date != MISSING:
            context.insert(0, date)
        if score != MISSING:
            context.append(f"{score} match RBP")
        if match_link:
            context.append(match_link)
        details.extend((" · ".join(context), ""))
        if rows:
            details.extend((
                f"<details><summary>View {len(rows):,} forecast{'s' if len(rows) != 1 else ''}</summary>",
                "",
                "| Question | Mine | Crowd | Result | RBP |",
                "| --- | ---: | ---: | --- | ---: |",
                *(_forecast_row(row, f"match {match_number} forecast {i}") for i, row in enumerate(rows, start=1)),
                "",
                "</details>",
                "",
            ))
        else:
            details.extend(("Question-level forecasts were unavailable for this match.", ""))
        details.extend(("[Back to match index](#match-index)", ""))

    coverage = f"This page contains **{forecast_count:,} forecasts** across **{len(matches):,} match records**."
    settled = ranking.get("settled_forecasts")
    if settled is not None and forecast_count != settled:
        coverage += f" SportsPredict reports {settled:,} settled forecasts for the entry."
    lines.extend((
        coverage,
        "",
        "RBP is shown at SportsPredict’s displayed precision. Adding rounded rows can give a slightly different total.",
        "",
    ))
    if MISSING in "\n".join(index + details):
        lines.extend((f"{MISSING} indicates an unavailable value.", ""))
    if matches:
        lines.extend((*index, "", *details))
    else:
        lines.extend(("No match records were available.", ""))
    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "docs/results-data.json")
    parser.add_argument("--out", type=Path, default=ROOT / "docs/results.md")
    args = parser.parse_args()
    pending = None
    try:
        page = render_results(json.loads(args.input.read_text(encoding="utf-8")))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=args.out.parent, mode="w", encoding="utf-8", delete=False
        ) as temporary:
            pending = Path(temporary.name)
            temporary.write(page)
        pending.replace(args.out)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
