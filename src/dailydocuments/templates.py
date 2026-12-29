"""Starting points for new files (FR-D05). Docs are simple Markdown (headings, bullets); sheets are rows. {title} and {date} are filled in."""
DOCS = {
    "blank": "",
    "proposal": """# {title}
{date}
## Summary
- What we propose, in two sentences.
## The problem
## What we will do
- Step 1
- Step 2
## Timeline and cost
## Next steps""",
    "agenda": """# {title}
{date}
## Attendees
## Goals
## Topics
- Topic 1
- Topic 2
## Decisions needed""",
    "minutes": """# {title}
{date}
## Attendees
## Decisions
## Action items
- Who, what, by when
## Notes""",
    "status": """# {title}
Week of {date}
## Done
## In progress
## Blocked
## Next week""",
}
SHEETS = {
    "blank": [],
    "budget": [["Month", "Item", "Category", "Planned", "Actual", "Difference"], ["", "", "", "", "", "=E2-D2"]],
    "tracker": [["Task", "Owner", "Due", "Status", "Notes"]],
}


def fill(kind: str, template: str, title: str, date: str):
    if kind == "doc":
        if template not in DOCS:
            raise ValueError(f"doc templates: {', '.join(DOCS)}")
        return DOCS[template].format(title=title, date=date)
    if template not in SHEETS:
        raise ValueError(f"sheet templates: {', '.join(SHEETS)}")
    return [list(r) for r in SHEETS[template]]
