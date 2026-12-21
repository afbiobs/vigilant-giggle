#!/usr/bin/env python3
"""Flag gross parsing errors in the generated day files.

The parser's own validation only checks that each section is non-empty, so a
day whose Bible passage landed in the title (or whose title landed in the
scripture box) passes as "complete". This script looks at the *shape* of each
field instead and reports days that are very likely mis-parsed.

Usage:
    python3 check_days.py            # check data/, print report
    python3 check_days.py data -o data/sanity_report.txt

Exit status is always 0: this is a report, not a gate.

ERROR  = almost certainly wrong on the page (fix the source .docx).
WARN   = worth a look; may be how the author wrote it.
"""

import argparse
import glob
import html
import json
import re
import sys
from pathlib import Path

BOOK = (
    r'(?:Genesis|Exodus|Leviticus|Numbers|Deuteronomy|Joshua|Judges|Ruth|Samuel|Kings|'
    r'Chronicles|Ezra|Nehemiah|Esther|Job|Psalms?|Proverbs|Ecclesiastes|Song|Isaiah|'
    r'Jeremiah|Lamentations|Ezekiel|Daniel|Hosea|Joel|Amos|Obadiah|Jonah|Micah|Nahum|'
    r'Habakkuk|Zephaniah|Haggai|Zechariah|Malachi|Matthew|Mark|Luke|John|Acts?|Romans|'
    r'Corinthians|Galatians|Ephesians|Philippians|Colossians|Thessalonians|Timothy|Titus|'
    r'Philemon|Hebrews|James|Peter|Jude|Revelation)'
)
BOOK_RE = re.compile(r'(?<![A-Za-z])' + BOOK + r'\b', re.IGNORECASE)
LEADING_REF_RE = re.compile(r'^(?:[1-3]\s*)?' + BOOK + r'\s+\d+\s*[:v]\s*\d+', re.IGNORECASE)
LABEL_RE = re.compile(
    r'^(?:prayer\s*[,.:;\-–—]|bible\s+(?:in|on|reading)\b|study\s+text\b|day\s+\d+\s*$)',
    re.IGNORECASE,
)


def plain(fragment: str) -> str:
    return html.unescape(re.sub(r'<[^>]+>', '', fragment or '')).strip()


def check_day(day: dict) -> list:
    title = day.get('title', '').strip()
    ref = day.get('scripture_ref', '').strip()
    text = plain(day.get('scripture_text', ''))
    paras = [plain(p) for p in day.get('devotional', '').split('\n') if p.strip()]
    first = paras[0] if paras else ''
    prayer = day.get('prayer', '').strip()
    reading = day.get('bible_reading', '').strip()
    out = []

    def err(msg):
        out.append(('ERROR', msg))

    def warn(msg):
        out.append(('WARN', msg))

    # Title
    if not title:
        err('no title')
    elif len(title) > 120:
        err(f'title is {len(title)} chars - probably scripture or devotional text: "{title[:60]}..."')
    elif len(re.findall(r'\b\d{1,3}\s+[A-Z]', title)) >= 2:
        err(f'title contains verse numbers: "{title[:60]}"')
    elif re.fullmatch(r'part\s*\w+\.?', title, re.IGNORECASE):
        warn(f'title is only "{title}" - source has no title before "Part N"')

    # Scripture reference / text
    starts_with_ref = re.match(r'^(?:[1-3]\s*)?' + BOOK + r'\s+\d+', ref, re.IGNORECASE)
    if ref and not starts_with_ref:
        if re.search(r'(?:[1-3]\s*)?' + BOOK + r'\s+\d+', ref, re.IGNORECASE) and len(ref) <= 80:
            warn(f'scripture_ref has extra words before the reference: "{ref[:60]}"')
        else:
            err(f'scripture_ref is not a Bible reference: "{ref[:60]}"')
    elif len(ref) > 80:
        err(f'scripture_ref is {len(ref)} chars: "{ref[:60]}..."')
    if text and (len(text) < 40 or re.search(r'\bpart\s*\d+\s*$', text, re.IGNORECASE)):
        err(f'scripture_text looks like a heading, not a passage: "{text[:60]}"')
    if ref and not text:
        err('scripture_ref present but scripture_text empty')
    if text and not ref:
        warn('scripture_text present but no scripture_ref')
    if not ref and LEADING_REF_RE.match(first):
        err(f'no scripture_ref, but devotional opens with one: "{first[:60]}"')

    # Body / footer
    if len(paras) < 2:
        warn(f'devotional has only {len(paras)} paragraph(s)')
    for p in paras:
        if LABEL_RE.match(p):
            err(f'section label left inside devotional: "{p[:60]}"')
    if not prayer:
        warn('no prayer (source may simply lack one)')
    elif len(prayer) > 400:
        err(f'prayer is {len(prayer)} chars - probably swallowed devotional text')
    if not reading:
        warn('no Bible-in-a-year reading')
    elif not BOOK_RE.search(reading):
        warn(f'reading plan has no recognisable book: "{reading[:60]}"')
    elif len(reading) > 80:
        err(f'reading plan is {len(reading)} chars: "{reading[:60]}..."')
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('data_dir', nargs='?', default='data')
    ap.add_argument('-o', '--output', help='also write the report to this file')
    args = ap.parse_args()

    days = {}
    for path in sorted(glob.glob(str(Path(args.data_dir) / 'day-*.json'))):
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        days[d['day']] = d

    lines = []
    n_err = n_warn = 0
    for num in sorted(days):
        for level, msg in check_day(days[num]):
            lines.append(f'Day {num:3d}  {level:5s}  {msg}')
            n_err += level == 'ERROR'
            n_warn += level == 'WARN'
    if days:
        missing = [n for n in range(1, max(days) + 1) if n not in days]
        if missing:
            lines.insert(0, f'Missing day files: {missing}')

    header = [
        f'Sanity check of {len(days)} day files in {args.data_dir}/: '
        f'{n_err} error(s), {n_warn} warning(s)',
        '',
    ]
    report = '\n'.join(header + (lines or ['No problems found.'])) + '\n'
    sys.stdout.write(report)
    if args.output:
        Path(args.output).write_text(report, encoding='utf-8')


if __name__ == '__main__':
    main()
