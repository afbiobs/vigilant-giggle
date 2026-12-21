#!/usr/bin/env python3
"""Parse devotional DOCX files into per-day JSON outputs."""

import argparse
import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from docx import Document


@dataclass
class ParseDiagnostic:
    """Tracks why a paragraph was classified a certain way."""

    paragraph_index: int
    raw_text: str
    classification: str
    reason: str
    matched_pattern: Optional[str] = None


@dataclass
class EntryValidation:
    """Validation result for a single day's entry."""

    day: int
    title: str
    missing_sections: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    diagnostics: List[ParseDiagnostic] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        return len(self.missing_sections) == 0


class RobustThoughtProcessor:
    """A tolerant parser for devotional content with detailed diagnostics."""

    def __init__(self):
        self.url_regex = r'(https?://[^\s<>"]+?)(?=[.,;!?]?(\s|$))'

        self.day_patterns = [
            (re.compile(r'^Day\s+(\d+)', re.IGNORECASE), "Day N"),
            (re.compile(r'^(\d+)\s*[-–—:]\s*Day', re.IGNORECASE), "N - Day"),
            (re.compile(r'^#?\s*(\d+)\s*$'), "Standalone number"),
        ]

        self.study_text_patterns = [
            (re.compile(r'study\s*text', re.IGNORECASE), "study text"),
            (re.compile(r'scripture\s*ref', re.IGNORECASE), "scripture ref"),
            # Anchored to line start: unanchored, these matched prose such as
            # "The context of the passage:-" or "Context: ..." mid-devotional.
            (re.compile(r'^\s*text\s*:\s*', re.IGNORECASE), "text:"),
            (re.compile(r'^\s*reading\s*:\s*', re.IGNORECASE), "reading:"),
            (re.compile(r'^\s*verse\s*:\s*', re.IGNORECASE), "verse:"),
            (re.compile(r'^\s*passage\s*:\s*', re.IGNORECASE), "passage:"),
        ]

        self.prayer_patterns = [
            (re.compile(r'^prayer\s*[:\-–—]+', re.IGNORECASE), "Prayer:-"),
            (re.compile(r'^prayer\s*$', re.IGNORECASE), "Prayer (standalone)"),
            # A label, not prose: "Prayer, Father..." / "Prayer Father..." match,
            # "Prayer is one of the most difficult things..." does not.
            (re.compile(r'^\*?\*?prayer\*?\*?\s*(?:[,.;:\-–—]|$|(?=(?:father|lord|god|jesus|dear|heavenly|abba)\b))', re.IGNORECASE), "**Prayer**"),
            (re.compile(r'^let\s+us\s+pray', re.IGNORECASE), "Let us pray"),
        ]

        self.bible_reading_patterns = [
            (re.compile(r'bible\s+(in|on)\s+a?\s*year', re.IGNORECASE), "Bible in a year"),
            (re.compile(r'bible\s+reading\s*plan', re.IGNORECASE), "Bible reading plan"),
            (re.compile(r'daily\s+reading', re.IGNORECASE), "Daily reading"),
            (re.compile(r'today.?s?\s+reading', re.IGNORECASE), "Today's reading"),
            (re.compile(r'further\s+reading', re.IGNORECASE), "Further reading"),
            (re.compile(r'read\s+also', re.IGNORECASE), "Read also"),
            (re.compile(r'additional\s+reading', re.IGNORECASE), "Additional reading"),
        ]

        self.label_strip_patterns = [
            re.compile(r'^prayer\s*[:\-–—]+\s*', re.IGNORECASE),
            re.compile(r'^bible\s+(in|on)\s+a?\s*year\s*(?:reading\s*(?:plan)?)?\s*[:\-–—]*\s*', re.IGNORECASE),
            re.compile(r'^bible\s+reading\s*(?:plan)?\s*[:\-–—]*\s*', re.IGNORECASE),
            re.compile(r'^(daily|today.?s?|further|additional)\s+reading\s*[:\-–—]*\s*', re.IGNORECASE),
            re.compile(r'^read\s+also\s*[:\-–—]*\s*', re.IGNORECASE),
            re.compile(r'^study\s*text\s*[:\-–—]*\s*', re.IGNORECASE),
        ]

        self.study_text_inline_pattern = re.compile(
            r'^(?:study\s*text|scripture\s*ref(?:erence)?|text|reading|verse|passage)\s*[:.,\-–—]*\s*(.+)$',
            re.IGNORECASE,
        )
        self.scripture_ref_from_header_pattern = re.compile(
            r'^'
            r'(?P<ref>'
            r'(?:[1-3]\s+)?[A-Za-z]+(?:\s+[A-Za-z]+)*\s+'             # Book name
            r'\d+'                                                      # Chapter
            r'(?:'                                                      # Optional verse part
            r'\s*[:\sv]\s*\d+(?:[a-z])?'                              # :verse / v verse / space-separated
            r'(?:\s*[-–—]\s*\d+(?:\s*[:v]\s*\d+)?(?:[a-z])?)*'         # Ranges incl. cross-chapter (e.g. -17:1 then -13)
            r'(?:\s*,\s*\d+(?:[a-z])?(?:\s*[-–—]\s*\d+(?:[a-z])?)?)*'  # Extra verse parts (e.g. ,21,31-34)
            r')?'                                                       # verse part is optional (chapter-only allowed)
            r')'
            r'\s*(?P<title>.*)$',
            re.IGNORECASE,
        )

    def _match_any_pattern(self, text: str, patterns: list):
        for pattern, desc in patterns:
            match = pattern.search(text)
            if match:
                return True, desc, match
        return False, None, None

    def _strip_label(self, text: str) -> str:
        result = text
        for pattern in self.label_strip_patterns:
            result = pattern.sub('', result).strip()
        return result

    def _normalize_prayer_text(self, text: str) -> str:
        """Remove duplicated prayer labels from prayer content text."""
        normalized = self._strip_label(text)
        normalized = re.sub(r'^\*?\*?\s*prayer\*?\*?\s*[,:\-–—]?\s*', '', normalized, count=1, flags=re.IGNORECASE)
        return normalized.strip()

    BIBLE_BOOKS_PATTERN = r'\b(Genesis|Exodus|Leviticus|Numbers|Deuteronomy|Joshua|Judges|Ruth|Samuel|Kings|Chronicles|Ezra|Nehemiah|Esther|Job|Psalms?|Proverbs|Ecclesiastes|Song|Isaiah|Jeremiah|Lamentations|Ezekiel|Daniel|Hosea|Joel|Amos|Obadiah|Jonah|Micah|Nahum|Habakkuk|Zephaniah|Haggai|Zechariah|Malachi|Matthew|Mark|Luke|John|Acts|Romans|Corinthians|Galatians|Ephesians|Philippians|Colossians|Thessalonians|Timothy|Titus|Philemon|Hebrews|James|Peter|Jude|Revelation)\b'

    def _looks_like_scripture_reference(self, text: str) -> bool:
        scripture_patterns = [
            r'\d+\s*:\s*\d+',
            r'\d+\s*v\s*\d+',
            self.BIBLE_BOOKS_PATTERN,
        ]
        return any(re.search(pat, text, re.IGNORECASE) for pat in scripture_patterns)

    def _ref_contains_known_book(self, ref: str) -> bool:
        """True only when the words before the chapter number are a Bible book.

        A plain search let titles that merely contain a book name through, e.g.
        'Jesus catches Peter Part 1' was taken as a reference to "Peter 1".
        """
        name_match = re.match(r'^\s*((?:[1-3]\s*)?[A-Za-z]+(?:\s+[A-Za-z]+)*?)\s*\d', ref)
        if not name_match:
            return False
        name = re.sub(r'^(?:and|also|see)\s+', '', name_match.group(1), flags=re.IGNORECASE)
        return bool(re.fullmatch(
            r'(?:[1-3]\s*)?' + self.BIBLE_BOOKS_PATTERN + r'(?:\s+of\s+[A-Za-z]+)?',
            name,
            re.IGNORECASE,
        ))

    def _extract_all_scripture_references(self, text: str) -> tuple[Optional[str], Optional[str]]:
        """Extract one or more scripture references from text, returning (combined_refs, trailing_title).

        Handles lines like 'Matthew 18v1-9. Mark 9v33-37. The disciples argue part 2'
        by iteratively extracting references separated by periods.
        """
        if not text:
            return None, None

        refs = []
        remaining = text.strip()

        while remaining:
            match = self.scripture_ref_from_header_pattern.match(remaining)
            if not match:
                break

            candidate_ref = match.group("ref").strip()
            trailing = match.group("title").strip()

            # Reject matches whose "book" isn't actually a known Bible book;
            # otherwise greedy matching consumes titles like "The triumphant entry part 2".
            if not self._ref_contains_known_book(candidate_ref):
                break

            refs.append(candidate_ref)

            # Check if trailing text starts with a period-separated next reference
            next_text = trailing.lstrip(" .,-–—").strip()
            if next_text and self.scripture_ref_from_header_pattern.match(next_text):
                remaining = next_text
            else:
                remaining = trailing
                break

        if not refs:
            return None, None

        combined_ref = ". ".join(refs)
        trailing_title = remaining.strip(" .,-–—") or None
        return combined_ref, trailing_title

    def _parse_study_text_header(self, text: str) -> tuple[Optional[str], Optional[str]]:
        """Extract inline scripture reference and optional title from a Study Text line."""
        match = self.study_text_inline_pattern.match(text.strip())
        if not match:
            return None, None

        remainder = match.group(1).strip()
        if not remainder:
            return None, None

        return self._extract_all_scripture_references(remainder)

    def _extract_leading_scripture_reference(self, text: str) -> tuple[Optional[str], Optional[str]]:
        """Extract a leading scripture reference and return (ref, trailing_text)."""
        return self._extract_all_scripture_references(text)

    def _friendly_url_label(self, url: str) -> str:
        """Return a short, human-friendly label for a URL (domain name only).

        Long, percent-encoded URLs (e.g. goodreads "copy link to highlight"
        links) render as unreadable strings that break the layout, so we show
        just the domain while keeping the full URL in the href.
        """
        match = re.match(r'https?://([^/\s]+)', url)
        if not match:
            return url
        domain = match.group(1)
        if domain.lower().startswith('www.'):
            domain = domain[4:]
        return domain or url

    def apply_formatting(self, text: str, run, entry_meta: dict) -> str:
        if not text:
            return ""
        formatted = html.escape(text)

        def link_repl(match):
            entry_meta['has_links'] = True
            url = match.group(1)
            label = html.escape(self._friendly_url_label(html.unescape(url)))
            return f'<a href="{url}" target="_blank">{label}</a>'

        formatted = re.sub(self.url_regex, link_repl, formatted)

        if run.font.color and run.font.color.rgb and str(run.font.color.rgb) == "FF0000":
            formatted = f'<span class="red-text" style="color:red;">{formatted}</span>'
            entry_meta['has_highlights'] = True

        if run.bold:
            formatted = f'<b>{formatted}</b>'
        if run.italic:
            formatted = f'<i>{formatted}</i>'
        return formatted

    def get_paragraph_content(self, paragraph, entry_meta: dict) -> str:
        parts = self.split_paragraph_by_newlines(paragraph, entry_meta)
        return "".join(part["html"] for part in parts)

    def split_paragraph_by_newlines(self, paragraph, entry_meta: dict):
        """Split a paragraph into logical sub-paragraphs on embedded newlines.

        Returns a list of {"text": str, "html": str} dicts (with text stripped).
        Empty segments are filtered out.
        """
        from docx.text.run import Run

        rel_ns = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
        wml_ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

        segments_text = [""]
        segments_html = [""]

        for child in paragraph._element.getchildren():
            if child.tag.endswith('hyperlink'):
                r_id = child.get(rel_ns + 'id')
                if r_id and r_id in paragraph.part.rels:
                    url = paragraph.part.rels[r_id].target_ref
                    link_text = "".join([
                        node.text for node in child.findall(f'.//{wml_ns}t') if node.text
                    ])
                    display_text = link_text
                    if re.match(r'^\s*https?://', link_text):
                        display_text = self._friendly_url_label(link_text.strip())
                    segments_html[-1] += f'<a href="{url}" target="_blank">{html.escape(display_text)}</a>'
                    segments_text[-1] += link_text
                    entry_meta['has_links'] = True
            elif child.tag.endswith('r'):
                run_obj = Run(child, paragraph)
                run_text = run_obj.text or ""
                if '\n' in run_text:
                    pieces = run_text.split('\n')
                    for i, piece in enumerate(pieces):
                        if i > 0:
                            segments_text.append("")
                            segments_html.append("")
                        if piece:
                            segments_html[-1] += self.apply_formatting(piece, run_obj, entry_meta)
                            segments_text[-1] += piece
                else:
                    segments_html[-1] += self.apply_formatting(run_text, run_obj, entry_meta)
                    segments_text[-1] += run_text

        return [
            {"text": t.strip(), "html": h}
            for t, h in zip(segments_text, segments_html)
            if t.strip()
        ]

    def classify_paragraph(self, raw_text: str, para_index: int, state: dict):
        for pattern, desc in self.day_patterns:
            match = pattern.match(raw_text)
            if match:
                return "DAY_MARKER", ParseDiagnostic(para_index, raw_text, "DAY_MARKER", f"Matched day pattern: {desc}", matched_pattern=desc)

        matched, desc, _ = self._match_any_pattern(raw_text, self.study_text_patterns)
        if matched:
            return "STUDY_TEXT_HEADER", ParseDiagnostic(para_index, raw_text, "STUDY_TEXT_HEADER", f"Matched study text pattern: {desc}", matched_pattern=desc)

        matched, desc, _ = self._match_any_pattern(raw_text, self.prayer_patterns)
        if matched:
            return "PRAYER", ParseDiagnostic(para_index, raw_text, "PRAYER", f"Matched prayer pattern: {desc}", matched_pattern=desc)

        matched, desc, _ = self._match_any_pattern(raw_text, self.bible_reading_patterns)
        if matched:
            return "BIBLE_READING", ParseDiagnostic(para_index, raw_text, "BIBLE_READING", f"Matched Bible reading pattern: {desc}", matched_pattern=desc)

        if state.get('awaiting_title'):
            return "TITLE", ParseDiagnostic(para_index, raw_text, "TITLE", "First non-day paragraph after Day marker, interpreted as title")

        if state.get('awaiting_scripture_ref'):
            if self._looks_like_scripture_reference(raw_text):
                return "SCRIPTURE_REF", ParseDiagnostic(para_index, raw_text, "SCRIPTURE_REF", "Looks like a scripture reference (contains book name or chapter:verse pattern)")
            if state.get('in_study_topic_mode'):
                # In STUDY TOPIC mode, non-scripture lines before the ref are intro content
                return "DEVOTIONAL", ParseDiagnostic(para_index, raw_text, "DEVOTIONAL", "STUDY TOPIC mode: intro line before scripture reference, treated as devotional content")
            return "SCRIPTURE_REF", ParseDiagnostic(para_index, raw_text, "SCRIPTURE_REF", "Expected scripture reference position (after Study Text header), but text doesn't look like typical reference - please verify")

        if state.get('awaiting_scripture_text'):
            return "SCRIPTURE_TEXT", ParseDiagnostic(para_index, raw_text, "SCRIPTURE_TEXT", "First paragraph after scripture reference, interpreted as scripture text/quote")

        return "DEVOTIONAL", ParseDiagnostic(para_index, raw_text, "DEVOTIONAL", "No special markers found, classified as devotional content")

    def process(self, docx_path: str, output_folder: str) -> dict:
        doc = Document(docx_path)
        output_path = Path(output_folder)
        output_path.mkdir(parents=True, exist_ok=True)

        entries = []
        validations = []
        current_entry = None
        current_validation = None

        state = {'awaiting_title': False, 'awaiting_scripture_ref': False, 'awaiting_scripture_text': False, 'in_devotional': False, 'in_study_topic_mode': False}

        def reset_state():
            state['awaiting_title'] = True
            state['awaiting_scripture_ref'] = False
            state['awaiting_scripture_text'] = False
            state['in_devotional'] = False
            state['in_study_topic_mode'] = False

        for para_index, para in enumerate(doc.paragraphs):
            if not para.text.strip():
                continue

            # Collect segments first so we can probe for entry_meta hooks safely;
            # use a placeholder meta for splits that happen before an entry exists
            placeholder_meta = current_entry if current_entry else {"has_links": False, "has_highlights": False}
            segments = self.split_paragraph_by_newlines(para, placeholder_meta)
            if not segments:
                continue

            for segment in segments:
                raw_text = segment["text"]
                p_html = segment["html"]
                if not raw_text:
                    continue

                classification, diagnostic = self.classify_paragraph(raw_text, para_index, state)

                if classification == "DAY_MARKER":
                    if current_entry:
                        entries.append(current_entry)
                    if current_validation:
                        validations.append(current_validation)

                    day_num = None
                    for pattern, _ in self.day_patterns:
                        match = pattern.match(raw_text)
                        if match:
                            day_num = int(match.group(1))
                            break

                    current_entry = {
                        "day": day_num,
                        "title": "",
                        "scripture_ref": "",
                        "scripture_text": "",
                        "devotional": "",
                        "prayer": "",
                        "bible_reading": "",
                        "has_links": False,
                        "has_highlights": False,
                        "temp_devotional_list": [],
                    }
                    current_validation = EntryValidation(day=day_num, title="")
                    current_validation.diagnostics.append(diagnostic)
                    reset_state()
                    continue

                if not current_entry:
                    continue

                current_validation.diagnostics.append(diagnostic)

                if classification == "TITLE" and not current_entry["title"]:
                    if len(raw_text) > 200:
                        # Too long for a title - likely scripture text or devotional content misplaced before the Study Text header
                        current_entry["temp_devotional_list"].append(f"<p>{p_html}</p>")
                        state['awaiting_title'] = True  # keep waiting for a real title
                    else:
                        current_entry["title"] = raw_text
                        current_validation.title = raw_text
                        state['awaiting_title'] = False
                        # "STUDY TOPIC:" entries have no explicit Study Text: header;
                        # activate scripture-awaiting mode so the ref/quote get captured.
                        if re.match(r'^study\s+topic\s*[:\-–—]', raw_text, re.IGNORECASE):
                            state['awaiting_scripture_ref'] = True
                            state['in_study_topic_mode'] = True
                elif classification == "STUDY_TEXT_HEADER":
                    state['awaiting_scripture_ref'] = True
                    state['awaiting_title'] = False
                    scripture_ref, possible_title = self._parse_study_text_header(raw_text)
                    if scripture_ref:
                        current_entry["scripture_ref"] = scripture_ref
                        state['awaiting_scripture_ref'] = False
                        state['awaiting_scripture_text'] = True
                    if possible_title and not current_entry["title"]:
                        current_entry["title"] = possible_title
                        current_validation.title = possible_title
                    if ":" in raw_text:
                        after_colon = raw_text.split(":", 1)[1].strip()
                        parsed_ref, parsed_title = self._extract_leading_scripture_reference(after_colon)
                        if parsed_ref:
                            current_entry["scripture_ref"] = parsed_ref
                            state['awaiting_scripture_ref'] = False
                            state['awaiting_scripture_text'] = True
                            if parsed_title and not current_entry["title"]:
                                current_entry["title"] = parsed_title
                                current_validation.title = parsed_title
                elif classification == "SCRIPTURE_REF" and state.get('awaiting_scripture_ref'):
                    stripped_text = self._strip_label(raw_text)
                    parsed_ref, parsed_title = self._extract_leading_scripture_reference(stripped_text)
                    current_entry["scripture_ref"] = parsed_ref or stripped_text
                    state['awaiting_scripture_ref'] = False
                    state['awaiting_scripture_text'] = True
                    state['in_study_topic_mode'] = False
                    if parsed_title and not current_entry["title"]:
                        current_entry["title"] = parsed_title
                        current_validation.title = parsed_title
                elif classification == "SCRIPTURE_TEXT" and state.get('awaiting_scripture_text'):
                    # Skip short lines that just repeat the scripture reference (e.g. "Matthew 18v1-9.")
                    stripped_raw = raw_text.strip(" .'\"")
                    ref_match = self.scripture_ref_from_header_pattern.match(stripped_raw)
                    if ref_match and len(stripped_raw) < 80 and not ref_match.group("title").strip(" .,-–—"):
                        # This is just a reference label, not actual scripture text - skip it
                        continue
                    current_entry["scripture_text"] = p_html
                    state['awaiting_scripture_text'] = False
                    state['in_devotional'] = True
                elif classification == "PRAYER":
                    current_entry["prayer"] = self._normalize_prayer_text(raw_text)
                    state['in_devotional'] = False
                elif classification == "BIBLE_READING":
                    current_entry["bible_reading"] = self._strip_label(raw_text)
                    state['in_devotional'] = False
                elif classification == "DEVOTIONAL":
                    if not current_entry["title"]:
                        current_entry["title"] = raw_text
                        current_validation.title = raw_text
                        state['awaiting_title'] = False
                    else:
                        current_entry["temp_devotional_list"].append(f"<p>{p_html}</p>")
                        state['in_devotional'] = True
                else:
                    if state.get('awaiting_title') and not current_entry["title"]:
                        current_entry["title"] = raw_text
                        current_validation.title = raw_text
                        state['awaiting_title'] = False
                    else:
                        current_entry["temp_devotional_list"].append(f"<p>{p_html}</p>")

        if current_entry:
            entries.append(current_entry)
        if current_validation:
            validations.append(current_validation)

        master_index = []
        validation_report = []

        for i, entry in enumerate(entries):
            entry["devotional"] = "\n".join(entry["temp_devotional_list"])
            validation = validations[i] if i < len(validations) else None

            missing = []
            warnings = []
            if not entry["title"]:
                missing.append("title")
            if not entry["scripture_ref"]:
                missing.append("scripture_ref")
            if not entry["scripture_text"]:
                missing.append("scripture_text")
            if not entry["devotional"].strip():
                missing.append("devotional")
            elif len(entry["temp_devotional_list"]) < 2:
                warnings.append(f"Devotional seems short (only {len(entry['temp_devotional_list'])} paragraph(s))")
            if not entry["prayer"]:
                missing.append("prayer")
            if not entry["bible_reading"]:
                missing.append("bible_reading")

            if validation:
                validation.missing_sections = missing
                validation.warnings = warnings

            entry["html"] = (
                f"<h2 class='thought-title'>{html.escape(entry['title'])}</h2>"
                f"<div class='scripture-ref'><b>Study Text:</b> {html.escape(entry['scripture_ref'])}</div>"
                f"<div class='scripture-text'>{entry['scripture_text']}</div>"
                f"<div class='devotional'>{entry['devotional']}</div>"
                f"<div class='prayer'><b>Prayer:</b> {html.escape(entry['prayer'])}</div>"
                f"<div class='bible-reading'><b>Bible in a year reading plan:</b> {html.escape(entry['bible_reading'])}</div>"
            )

            del entry["temp_devotional_list"]

            file_name = f"day-{entry['day']:03d}.json"
            with open(output_path / file_name, 'w', encoding='utf-8') as f:
                json.dump(entry, f, indent=2, ensure_ascii=False)

            master_index.append({
                "day": entry["day"],
                "title": entry["title"],
                "file": file_name,
                "has_links": entry["has_links"],
                "has_highlights": entry["has_highlights"],
                "is_complete": len(missing) == 0,
                "missing_sections": missing,
            })

            if missing or warnings:
                validation_report.append({
                    "day": entry["day"],
                    "title": entry["title"][:50] + "..." if len(entry["title"]) > 50 else entry["title"],
                    "missing": missing,
                    "warnings": warnings,
                    "diagnostics": [
                        {
                            "para_index": d.paragraph_index,
                            "text_preview": d.raw_text[:80] + "..." if len(d.raw_text) > 80 else d.raw_text,
                            "classification": d.classification,
                            "reason": d.reason,
                        }
                        for d in (validation.diagnostics if validation else [])
                    ],
                })

        index_path = output_path / "index.json"
        merged_days_by_num = {}
        if index_path.exists():
            try:
                with open(index_path, 'r', encoding='utf-8') as f:
                    existing_index = json.load(f)
                for existing in existing_index.get("days", []):
                    day_num = existing.get("day")
                    if day_num is not None:
                        merged_days_by_num[day_num] = existing
            except (json.JSONDecodeError, OSError):
                pass

        for entry in master_index:
            merged_days_by_num[entry["day"]] = entry

        merged_days = sorted(merged_days_by_num.values(), key=lambda d: d["day"])

        with open(index_path, 'w', encoding='utf-8') as f:
            json.dump({
                "generated": datetime.now().isoformat(),
                "total_days": len(merged_days),
                "complete_days": sum(1 for e in merged_days if e.get("is_complete")),
                "incomplete_days": sum(1 for e in merged_days if not e.get("is_complete")),
                "days": merged_days,
            }, f, indent=2)

        with open(output_path / "validation_report.json", 'w', encoding='utf-8') as f:
            json.dump({
                "generated": datetime.now().isoformat(),
                "summary": {
                    "total_entries": len(entries),
                    "complete": sum(1 for v in validation_report if not v["missing"]),
                    "incomplete": len(validation_report),
                },
                "issues": validation_report,
            }, f, indent=2, ensure_ascii=False)

        report_lines = self._generate_human_report(entries, validation_report)
        report_text = "\n".join(report_lines)
        with open(output_path / "validation_report.txt", 'w', encoding='utf-8') as f:
            f.write(report_text)

        return {
            "success": True,
            "total_entries": len(entries),
            "complete": len(entries) - len(validation_report),
            "incomplete": len(validation_report),
            "report": report_text,
            "output_path": str(output_path),
        }

    def _generate_human_report(self, entries: list, validation_report: list) -> list:
        lines = [
            "=" * 70,
            "THOUGHT PROCESSOR - VALIDATION REPORT",
            "=" * 70,
            f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Total entries processed: {len(entries)}",
            f"Complete entries: {len(entries) - len(validation_report)}",
            f"Entries with issues: {len(validation_report)}",
            "=" * 70,
            "",
        ]

        if not validation_report:
            lines.append("✅ All entries are complete! No issues found.")
            return lines

        lines.append("ENTRIES WITH MISSING SECTIONS OR WARNINGS:")
        lines.append("-" * 70)

        for issue in validation_report:
            lines.append("")
            lines.append(f"📅 DAY {issue['day']}: {issue['title']}")
            lines.append("-" * 40)

            if issue['missing']:
                lines.append(f"  ❌ MISSING SECTIONS: {', '.join(issue['missing'])}")
            if issue['warnings']:
                for warning in issue['warnings']:
                    lines.append(f"  ⚠️  WARNING: {warning}")

            lines.append("")
            lines.append("  PARAGRAPH ANALYSIS (what the parser saw):")
            for diagnostic in issue['diagnostics']:
                emoji = {
                    "DAY_MARKER": "🔢",
                    "TITLE": "📌",
                    "STUDY_TEXT_HEADER": "📖",
                    "SCRIPTURE_REF": "📜",
                    "SCRIPTURE_TEXT": "✝️",
                    "PRAYER": "🙏",
                    "BIBLE_READING": "📚",
                    "DEVOTIONAL": "💭",
                }.get(diagnostic['classification'], "❓")
                lines.append(f"    {emoji} [{diagnostic['classification']}] Para #{diagnostic['para_index']}")
                lines.append(f"       Text: \"{diagnostic['text_preview']}\"")
                lines.append(f"       Why:  {diagnostic['reason']}")

            if issue['missing']:
                lines.append("")
                lines.append("  💡 SUGGESTIONS TO FIX:")
                for missing in issue['missing']:
                    if missing == "scripture_ref":
                        lines.append("     - Add 'Study Text: [Book Chapter:Verse]' line after the title")
                        lines.append("       Example: 'Study Text: John 3:16-18'")
                    elif missing == "scripture_text":
                        lines.append("     - Add the actual scripture quote after the reference line")
                    elif missing == "prayer":
                        lines.append("     - Add 'Prayer:- [prayer text]' or 'Prayer: [prayer text]'")
                    elif missing == "bible_reading":
                        lines.append("     - Add 'Bible in a year: [references]' or 'Bible reading plan: [refs]'")
                    elif missing == "devotional":
                        lines.append("     - Ensure there's body text between scripture and prayer")
                    elif missing == "title":
                        lines.append("     - Ensure there's a title line after 'Day N'")

            lines.append("")

        lines.extend(["=" * 70, "END OF REPORT", "=" * 70])
        return lines


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Process devotional DOCX into JSON files")
    parser.add_argument("input_docx", help="Path to source .docx file")
    parser.add_argument("output_dir", nargs="?", default="data", help="Output directory for generated JSON files (default: data)")
    return parser.parse_args()


def main():
    args = parse_args()
    processor = RobustThoughtProcessor()
    result = processor.process(args.input_docx, args.output_dir)

    print(result["report"])
    print()
    print(f"Output written to: {result['output_path']}")
    print("- Individual day files: day-NNN.json")
    print("- Master index: index.json")
    print("- Validation reports: validation_report.json, validation_report.txt")


if __name__ == "__main__":
    main()
