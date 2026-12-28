"""Display the Golden Image checklist and open/resume its prepared VM."""

import sys
from pathlib import Path
from textwrap import wrap

from .config import GoldenConfig, REPO_ROOT
from .golden import open_manual_golden

CHECKLIST = REPO_ROOT / "doc/golden-manual-checklist.md"


def read_checklist(path: Path) -> list[tuple[bool, str]]:
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("- [ ] "):
            entries.append((True, line[6:]))
        elif line.startswith(("# ", "## ")):
            entries.append((False, line.split(" ", 1)[1]))
    if not any(checkable for checkable, _ in entries):
        raise ValueError(f"No checklist items found in {path}")
    return entries


def _show(screen, entries, curses) -> None:
    items = [index for index, (checkable, _) in enumerate(entries) if checkable]
    selected = 0
    checked = set()
    top = 0
    screen.keypad(True)
    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        if height >= 3 and width >= 12:
            rows = []
            for index, (checkable, label) in enumerate(entries):
                prefix = ("[x] " if index in checked else "[ ] ") if checkable else ""
                for line in wrap(prefix + label, width - 1,
                                 subsequent_indent="    " if checkable else ""):
                    rows.append((index, line))
            first = next(i for i, (index, _) in enumerate(rows) if index == items[selected])
            last = max(i for i, (index, _) in enumerate(rows) if index == items[selected])
            visible = height - 1
            if first < top:
                top = first
            elif last >= top + visible:
                top = min(first, last - visible + 1)
            top = min(top, max(0, len(rows) - visible))
            for y, (index, line) in enumerate(rows[top:top + visible]):
                attr = curses.A_REVERSE if index == items[selected] else curses.A_NORMAL
                if not entries[index][0]:
                    attr = curses.A_BOLD
                screen.addnstr(y, 0, line, width - 1, attr)
            screen.addnstr(height - 1, 0,
                           f"{len(checked)}/{len(items)} | Up/Down: move | Space: toggle | q: quit",
                           width - 1)
        elif height > 0 and width > 1:
            screen.addnstr(0, 0, "Resize terminal", width - 1)
        screen.refresh()
        key = screen.getch()
        if key == ord("q"):
            return
        if key == curses.KEY_UP:
            selected = max(0, selected - 1)
        elif key == curses.KEY_DOWN:
            selected = min(len(items) - 1, selected + 1)
        elif key == ord(" "):
            index = items[selected]
            if index in checked:
                checked.remove(index)
            else:
                checked.add(index)


def manual_golden(cfg: GoldenConfig) -> int:
    entries = read_checklist(CHECKLIST)
    if cfg.run.dry_run:
        print(f"Dry run: would display {CHECKLIST}")
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("manual-golden requires an interactive terminal")
    # Windows rollout imports the CLI too; curses is only needed on the build host.
    import curses

    open_manual_golden(cfg)
    curses.wrapper(_show, entries, curses)
    return 0
