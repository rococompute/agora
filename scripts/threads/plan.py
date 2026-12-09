"""Canonical checkbox Markdown with stable item numbers."""

import re


def line(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("expected one nonempty line")
    return value.strip()


def lifecycle_heading(text, status):
    heading, separator, body = text.partition("\n")
    if heading not in ("# Plan", "# Done"):
        raise ValueError("expected a Plan or Done heading")
    return ("# Done" if status == "finished" else "# Plan") + separator + body


def parse(text):
    lines = text.splitlines()
    if (
        len(lines) < 3
        or lines[0] not in ("# Plan", "# Done")
        or lines[1] != ""
        or not lines[2].startswith("Goal: ")
    ):
        raise ValueError("expected # Plan or # Done, a blank line, then Goal: ...")
    goal = line(lines[2][6:])
    items = {}
    for value in lines[3:]:
        if not value:
            continue
        match = re.fullmatch(r"- \[([ x])\] ([1-9][0-9]*)\. (.+)", value)
        if match:
            mark, raw, title = match.groups()
            number = int(raw)
            if number in items:
                raise ValueError(f"duplicate plan item {number}")
            items[number] = [mark, line(title), []]
        elif value.startswith("  ") and items:
            items[next(reversed(items))][2].append(line(value[2:]))
        else:
            raise ValueError(f"invalid plan line: {value!r}")
    return goal, items


def render(goal, items):
    lines = ["# Plan", "", "Goal: " + goal, ""]
    for number, (mark, title, notes) in items.items():
        lines.append(f"- [{mark}] {number}. {title}")
        lines.extend("  " + note for note in notes)
    return "\n".join(lines) + "\n"


def change(text, args, next_id):
    goal, items = parse(text)

    def after(number, target):
        target = int(target)
        if target not in items or target == number:
            raise ValueError("invalid --after item")
        value = items.pop(number)
        tail = list(items)[list(items).index(target) + 1 :]
        items[number] = value
        for n in tail:
            items[n] = items.pop(n)

    match args:
        case ["add", title] | ["add", "--after", _, title]:
            items[next_id] = [" ", line(title), []]
            if len(args) == 4:
                after(next_id, args[2])
        case [op, raw, *rest]:
            number = int(raw)
            if number not in items:
                raise ValueError("unknown plan item")
            item = items[number]
            match [op, *rest]:
                case ["done"]:
                    item[0] = "x"
                case ["undo"]:
                    item[0] = " "
                case ["note", message]:
                    item[2].append(line(message))
                case ["drop", why]:
                    item[:2] = ["x", "~~" + item[1] + "~~"]
                    item[2].append("Dropped: " + line(why))
                case ["move", "--after", target]:
                    after(number, target)
                case _:
                    raise ValueError("invalid plan command")
        case _:
            raise ValueError("invalid plan command")
    return render(goal, items)
