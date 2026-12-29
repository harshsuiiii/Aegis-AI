from html import escape

from .contracts import Report


def render(report: Report, format: str) -> str:
    if format == "json":
        return report.model_dump_json(indent=2)
    title = f"Aegis release · {report.status}"

    def ids(values: list[str]) -> str:
        return ", ".join(values) or "none"

    details = [
        f"Check {report.id} · {report.contract} · {report.created_at.isoformat()}",
        f"Baseline {report.baseline} · {report.baseline_model} · prompt v{report.baseline_prompt_version}",
        f"Candidate {report.candidate} · {report.candidate_model} · prompt v{report.candidate_prompt_version}",
        f"Snapshot {report.version_id} · dataset v{report.dataset_version} · exact decision v{report.evaluator_version}",
        f"{report.passes} passed of {report.valid} valid candidate cases · {report.paired} paired of {report.scheduled} scheduled",
        "Regressions · " + ids(report.regressions),
        "Missing evidence · " + ids(report.missing),
    ]
    header = ["Rule", "Observed", "Required", "Status", "Case IDs"]
    rows = [
        [
            r.name,
            str(r.observed) if r.observed is not None else "unknown",
            f"{r.operator} {r.threshold}",
            r.status,
            ids(r.case_ids),
        ]
        for r in report.rules
    ]
    if format == "html":

        def cells(row: list[str], tag: str) -> str:
            return (
                "<tr>" + "".join(f"<{tag}>{escape(c)}</{tag}>" for c in row) + "</tr>"
            )

        return (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>'
            + escape(title)
            + "</title><style>body{font:16px system-ui;margin:4%;color:#172339}table{border-collapse:collapse}td,th{padding:.6em;border:1px solid #cad4e1;text-align:left}th{background:#eff4fa}</style><h1>"
            + escape(title)
            + "</h1>"
            + "".join("<p>" + escape(d) + "</p>" for d in details)
            + "<table><thead>"
            + cells(header, "th")
            + "</thead><tbody>"
            + "".join(cells(row, "td") for row in rows)
            + "</tbody></table></html>"
        )
    return (
        "\n\n".join(["## " + title, *map(escape, details)])
        + "\n\n"
        + "\n".join(
            "| " + " | ".join(escape(c).replace("|", "&#124;") for c in row) + " |"
            for row in [header, ["---"] * 5, *rows]
        )
    )
