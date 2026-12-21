"""Targeted summary of a long log: keep what explains a failure, drop the noise."""
from __future__ import annotations

import re

ERROR = re.compile(r'\b(error|errors|fail|failed|failure|failures|exception|traceback|assert\w*|fatal|panic|'
                   r'denied|timeout|timed out|cannot|not found|undefined|expected|received|expect\(|mismatch)\b|^E\s|^FAILED|^ERROR|^\s+at .*:\d+:\d+', re.IGNORECASE)
SUMMARY = re.compile(r'(?i:\b\d+ (passed|failed|errors?|skipped)\b|^Ran \d+ tests?|=+ .*(passed|failed).* =+)|'
                     r'^(OK|FAILED)\b|^# (tests|pass|fail)\b|^Tests?( Suites?)?:')
FRAME = re.compile(r'^\s*File "[^"]+", line \d+')
TEST_NAME = re.compile(r'^(FAILED|ERROR)\b|^(FAIL|ERROR): \w+|::\w+ (FAILED|ERROR)|^not ok\b|^\s*[●✕✖×]\s|^FAIL\s')


def summarize(text: str, max_chars: int = 3000, first_errors: int = 5, tail_frames: int = 2) -> str:
    """Keep failing test names, error lines (first ones in full, repeats counted), the last frames of
    each traceback and the final summary line; say how much was left out."""
    lines = text.splitlines()
    if len(text) <= max_chars:
        return text
    keep: dict[int, str] = {}
    counts: dict[str, int] = {}
    errors_seen = 0
    for number, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if FRAME.match(line):
            continue   # handled with the traceback below
        if TEST_NAME.search(line) or SUMMARY.search(line):
            keep[number] = line.rstrip()
        elif ERROR.search(line):
            key = re.sub(r'\d+', '#', stripped)
            counts[key] = counts.get(key, 0) + 1
            if counts[key] == 1 and errors_seen < 40:
                errors_seen += 1
                keep[number] = line.rstrip()
    for number, line in enumerate(lines):   # the last frames of every traceback, with the line they lead to
        if line.startswith('Traceback') or 'Traceback (most recent call last)' in line:
            end = number + 1
            while end < len(lines) and (lines[end].startswith((' ', '\t')) or not lines[end].strip()):
                end += 1
            block = [n for n in range(number + 1, end) if FRAME.match(lines[n])]
            for frame in block[-tail_frames:]:
                for n in (frame, frame + 1):
                    if n < end:
                        keep[n] = lines[n].rstrip()
            if end < len(lines):
                keep[end] = lines[end].rstrip()
            keep[number] = line.rstrip()
    if not keep:   # nothing recognisable (another tool's format): the plain tail is the safest summary
        return text[-max_chars:]
    for number in range(len(lines) - 1, -1, -1):   # the last line is usually the verdict
        if lines[number].strip():
            keep.setdefault(number, lines[number].rstrip())
            break
    order = sorted(keep)
    out, last = [], -1
    for number in order:
        if number > last + 1:
            out.append(f'[… {number - last - 1} lines omitted]')
        line = keep[number]
        repeats = counts.get(re.sub(r'\d+', '#', line.strip()), 1)
        out.append(line[:300] + (f'  (x{repeats})' if repeats > 1 else ''))
        last = number
    if last < len(lines) - 1:
        out.append(f'[… {len(lines) - last - 1} lines omitted]')
    result = '\n'.join(out)
    if len(result) > max_chars:   # still too long: keep the first error lines and the end
        head = result[: max_chars // 2].rsplit('\n', 1)[0]
        tail = result[-max_chars // 2:].split('\n', 1)[-1]
        result = head + '\n[… summary shortened …]\n' + tail
    return result
