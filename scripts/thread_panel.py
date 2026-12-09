"""Operator terminal for an Agora thread. All mutations go through the host CLI."""

import curses
import json
from pathlib import Path
import re
import subprocess
import sys
import textwrap
import time


AGORA = Path(__file__).resolve().parents[1] / "agora"
CHECKBOX = re.compile(r"^- \[([ xX])\] \d+\. (.+)$", re.MULTILINE)


def printable(value):
    """Keep layout newlines, displaying other control bytes as visible glyphs."""
    return "".join(c if c == "\n" or c.isprintable() else "�" for c in str(value).expandtabs(4))


def command(action, thread, *args):
    result = subprocess.run([AGORA, "thread", action, thread, *args], stdin=subprocess.DEVNULL,
                            capture_output=True, encoding="utf-8", errors="replace", timeout=20)
    if result.returncode:
        raise ValueError(printable(result.stderr or result.stdout).strip() or f"{action} failed")
    return result.stdout


def content(plan, pending, selected, expanded, width):
    items = [mark for mark, title in CHECKBOX.findall(plan) if not title.startswith("~~")]
    progress = f"{sum(mark.lower() == 'x' for mark in items)} of {len(items)} complete"
    lines = [progress, "", *printable(plan).rstrip().split("\n")]
    selection_row = None
    if pending:
        lines.extend(["", "Pending landings"])
    wrapped = []
    for line in lines:
        wrapped.extend(textwrap.wrap(line, width, replace_whitespace=False) or [""])
    for item in pending:
        current = item["id"] == selected
        if current:
            selection_row = len(wrapped)
        title = printable(item["title"]).replace("\n", " ")
        label = f"{'>' if current else ' '} {item['id']}. {title}"
        wrapped.extend(textwrap.wrap(label, width))
        if current and expanded:
            for line in printable(item["note"] + "\n" + item["diff"]).split("\n"):
                wrapped.extend(textwrap.wrap(line, width, replace_whitespace=False, drop_whitespace=False) or [""])
    return wrapped, selection_row


def draw_line(screen, row, text, style=0):
    height, width = screen.getmaxyx()
    if 0 <= row < height and width > 1:
        try:
            screen.addnstr(row, 0, printable(text).replace("\n", " "), width - 1, style)
        except curses.error:  # wide glyphs at an edge, or a resize while drawing
            pass


def prompt(screen, label):
    value = ""
    screen.timeout(-1)
    try:
        while True:
            screen.move(screen.getmaxyx()[0] - 1, 0)
            screen.clrtoeol()
            draw_line(screen, screen.getmaxyx()[0] - 1, label + value, curses.A_REVERSE)
            key = screen.get_wch()
            if key in ("\n", "\r", curses.KEY_ENTER):
                return value.strip()
            if key == "\x1b":
                return ""
            if key in ("\x08", "\x7f", curses.KEY_BACKSPACE):
                value = value[:-1]
            elif isinstance(key, str) and key.isprintable():
                value += key
    finally:
        screen.timeout(500)


def panel(screen, thread_dir):
    thread = thread_dir.name
    screen.timeout(500)
    screen.keypad(True)
    curses.mousemask(curses.BUTTON1_CLICKED)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    plan, pending, selected = "", [], None
    expanded, jump = False, False
    offset, next_refresh = 0, 0
    status = ""
    while thread_dir.is_dir():
        if time.monotonic() >= next_refresh:
            try:
                plan = command("plan", thread)
                pending = json.loads(command("pending", thread, "--json"))
                if selected not in [item["id"] for item in pending]:
                    selected = pending[0]["id"] if pending else None
                    expanded = False
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                status, pending, selected = str(error), [], None
            next_refresh = time.monotonic() + 3

        height, width = screen.getmaxyx()
        lines, selection_row = content(plan, pending, selected, expanded, max(1, width - 1))
        buttons = [("e", "[E]dit plan")]
        if selected is not None:
            buttons += [("\t", "[Tab] next"), ("d", "[D]iff"), ("m", "[M]erge"), ("r", "[R]eject")]
        # Wrap the controls as complete buttons so narrow panes retain their actions.
        controls, targets, row, x = [""], {}, 0, 0
        for shortcut, label in buttons:
            if x and x + len(label) >= width:
                row, x = row + 1, 0
                controls.append("")
            controls[row] += label + " "
            for col in range(x, x + len(label)):
                targets[row, col] = shortcut
            x += len(label) + 1
        body = max(0, height - len(controls) - 1)
        if jump and selection_row is not None:
            offset = selection_row
        jump = False
        offset = max(0, min(offset, len(lines) - body))
        screen.erase()
        for i, line in enumerate(lines[offset:offset + body]):
            draw_line(screen, i, line, curses.A_BOLD if i + offset == selection_row else 0)
        draw_line(screen, body, status or "↑↓ scroll   q close", curses.A_DIM)
        for i, line in enumerate(controls):
            draw_line(screen, body + 1 + i, line, curses.A_REVERSE)
        screen.refresh()
        key = screen.getch()
        if key == curses.KEY_MOUSE:
            try:
                _, x, y, _, _ = curses.getmouse()
            except curses.error:
                continue
            choice = targets.get((y - body - 1, x))
            if not choice:
                continue
            key = ord(choice)
        if key in (ord("q"), 27):
            return
        if key in (curses.KEY_DOWN, ord("j"), curses.KEY_NPAGE):
            offset += body if key == curses.KEY_NPAGE else 1
        if key in (curses.KEY_UP, ord("k"), curses.KEY_PPAGE):
            offset -= body if key == curses.KEY_PPAGE else 1
        if key == ord("e"):
            curses.def_prog_mode()
            curses.endwin()
            try:
                result = subprocess.run([AGORA, "thread", "plan", thread, "--edit"])
                status = "Plan saved" if result.returncode == 0 else "Plan edit failed"
            finally:
                curses.reset_prog_mode()
                screen.clear()
            next_refresh = 0
        if selected is None:
            continue
        if key == ord("\t"):
            ids = [item["id"] for item in pending]
            selected = ids[(ids.index(selected) + 1) % len(ids)]
            jump = True
        if key == ord("d"):
            expanded, jump = not expanded, True
        if key in (ord("m"), ord("r")):
            args = ["merge", thread, str(selected)]
            if key == ord("r"):
                reason = prompt(screen, f"Reject #{selected}, reason (Esc cancels): ")
                if not reason:
                    continue
                args = ["reject", thread, str(selected), reason]
            try:
                status = command(*args).strip() or f"Updated landing #{selected}"
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                status = str(error)
            next_refresh = 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: thread_panel.py THREAD_DIR")
    try:
        curses.wrapper(panel, Path(sys.argv[1]))
    except KeyboardInterrupt:
        pass
