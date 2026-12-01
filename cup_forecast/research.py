"""Prepare the same research brief for independent reviewers."""

import json

from .engine import FixtureCard


def make_brief(card: FixtureCard) -> str:
    fixture = card.fixture
    lines = [
        f"# Forecast review · {fixture['home']} vs. {fixture['away']}",
        "",
        f"Use information available at or before {card.cutoff.isoformat()}.",
        "Answer each proposition as written and state the event definition you used.",
        "Look for a market that prices the exact proposition, gather every side of that market, "
        "and remove its margin. For derived estimates, name the inputs and assumptions.",
        "Check reported lineups, expected minutes, and the relevant official match statistics.",
        "Flag gaps in evidence. Compare your estimate with the market after forming an independent view.",
        "",
        "## Questions",
        "",
    ]
    lines.extend(f"- {row.question_id} · {row.question}" for row in card.forecasts)
    if not card.forecasts:
        lines.append("The fixture has no question board yet.")
    schema = {
        "question_id": card.forecasts[0].question_id if card.forecasts else "question-id",
        "reviewer": "reviewer-name",
        "as_of": card.cutoff.isoformat(),
        "probability": 0.55,
        "rationale": "Explain the estimate and identify the most important assumption.",
        "reference": "Cite a source the forecaster can check.",
        "verified": False,
    }
    lines.extend([
        "", "## Return format", "",
        "Return one object per question. Leave verification to the forecaster.",
        "Probabilities use a 0–1 scale. Omit a numerical estimate when the event or evidence is unclear.",
        "",
        "~~~json",
        json.dumps([schema], indent=2, ensure_ascii=False),
        "~~~",
        "",
    ])
    return "\n".join(lines)
