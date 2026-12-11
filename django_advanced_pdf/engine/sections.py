"""Sections: named runs of a report's top-level elements that a layout can move and report on.

A template wraps what it prints in ``<section key="totals" label="Totals">...</section>``. Printed with no
layout, a section is exactly its children. A layout, keyed by section, can start a section on a new page,
take away the page break the template gives it, put space above it, or print its text larger or smaller; and after
the build the report says the page each section starts and ends on, and how far down the page it starts.
"""
import copy

from reportlab.lib.units import mm
from reportlab.platypus import ActionFlowable, KeepInFrame, PageBreak, Paragraph, Spacer, Table
from reportlab.platypus.flowables import _listWrapOn

# Space above a section is limited so a hand-edited layout can't push a section off every page.
MAX_SPACE_ABOVE_MM = 100
# How much larger or smaller a section's text may print.
MIN_FONT_SCALE = 0.5
MAX_FONT_SCALE = 2.0
# How small a section kept on its page may be shrunk to fit it.
MIN_FIT_SCALE = 0.85

SECTION_KEY = '_section_key'
SECTION_LEAD = '_section_lead'


def is_true(value):
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on') if value is not None else False


def section_choice(choice):
    """A section's layout, checked: ``page_break`` True, False or None (the template's own), ``space_above`` in mm,
    0 to MAX_SPACE_ABOVE_MM, and ``font_scale``, MIN_FONT_SCALE to MAX_FONT_SCALE (1 is the template's own size).
    ``keep``, True, keeps the section on the page it starts on where it can be (KeepOnPage). Anything else is
    ignored, so a bad layout still prints."""
    choice = choice if isinstance(choice, dict) else {}
    page_break = choice.get('page_break')
    if not isinstance(page_break, bool):
        page_break = None
    space = choice.get('space_above')
    if isinstance(space, bool) or not isinstance(space, (int, float)) or space != space:  # bools and NaN out
        space = 0
    space = min(max(float(space), 0.0), MAX_SPACE_ABOVE_MM)
    scale = choice.get('font_scale')
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale != scale:
        scale = 1.0
    scale = min(max(float(scale), MIN_FONT_SCALE), MAX_FONT_SCALE)
    return {'page_break': page_break, 'space_above': space, 'font_scale': scale,
            'keep': choice.get('keep') is True}


def mark_flowable(flowable, key, lead=False):
    """Tag a flowable as part of a section. ``lead`` is for the break and space put before the section's own
    content, which do not count as where the section starts."""
    try:
        setattr(flowable, SECTION_KEY, key)
        setattr(flowable, SECTION_LEAD, lead)
    except AttributeError:  # a flowable with __slots__: it simply goes unreported
        pass


class SectionSpacer(Spacer):
    """Space above a section. At the foot of a page it is used up there, rather than carried to the top of the
    next page, so a section that moves on starts the new page flush."""

    def split(self, availWidth, availHeight):
        return [Spacer(0, 0)]


def scale_text(flowables, scale):
    """Print the text in ``flowables`` ``scale`` times its size, in place: every font size and line spacing in their
    paragraphs and table cells, and in a table's continuation headers and footers. Nothing else changes -- column
    widths, pictures, lines, padding and space stay as they were -- so the text wraps afresh in the same room."""
    if scale != 1:
        _scale(flowables, scale, set())


def _scale(thing, scale, seen):
    if thing is None or isinstance(thing, (str, bytes, int, float)) or id(thing) in seen:
        return
    seen.add(id(thing))
    if isinstance(thing, (list, tuple)):
        for part in thing:
            _scale(part, scale, seen)
    elif isinstance(thing, Paragraph):
        _scale_paragraph(thing, scale)
    elif isinstance(thing, Table):
        thing.split_tall_rows = True
        for row in getattr(thing, '_cellStyles', None) or []:
            for cell_style in row:
                if id(cell_style) not in seen:
                    seen.add(id(cell_style))
                    cell_style.leading = (cell_style.leading or 1.2 * cell_style.fontsize) * scale
                    cell_style.fontsize *= scale
        _scale(getattr(thing, '_cellvalues', None), scale, seen)
        for extra in (getattr(thing, 'headers', None) or []) + (getattr(thing, 'footers', None) or []):
            if id(extra) not in seen:
                seen.add(id(extra))
                _scale(getattr(extra, 'row_data', None), scale, seen)
                extra.commands = [_scale_command(command, scale) for command in getattr(extra, 'commands', [])]
    elif isinstance(getattr(thing, '_content', None), list):  # KeepTogether and the like
        _scale(thing._content, scale, seen)


def _scale_paragraph(paragraph, scale):
    style = copy.copy(paragraph.style)  # a style can be shared with paragraphs outside the section
    style.fontSize *= scale
    style.leading *= scale
    if getattr(style, 'bulletFontSize', None):
        style.bulletFontSize *= scale
    paragraph.style = style
    for frag in getattr(paragraph, 'frags', None) or []:
        if getattr(frag, 'fontSize', None):
            frag.fontSize *= scale
        if getattr(frag, 'rise', None):
            frag.rise *= scale


def _scale_command(command, scale):
    if isinstance(command, tuple) and len(command) >= 4 and command[0] in ('FONTSIZE', 'SIZE', 'LEADING') \
            and isinstance(command[3], (int, float)):
        return command[:3] + (command[3] * scale,) + command[4:]
    if isinstance(command, tuple) and len(command) >= 5 and command[0] in ('FONT', 'FACE') \
            and isinstance(command[4], (int, float)):  # ('FONT', start, end, name, size[, leading])
        return command[:4] + tuple(v * scale if isinstance(v, (int, float)) else v for v in command[4:])
    return command


class KeepOnPage(KeepInFrame):
    """A section kept on the page it starts on: printed as it is if it fits the room left, shrunk to fit if that
    takes it no smaller than MIN_FIT_SCALE, and otherwise handed back to flow on as if it had not been kept, so
    nothing is ever lost. ``outcome`` says which: ``{'fit': scale}`` or ``{'short_mm': how much too tall}``."""

    def __init__(self, content, outcome):
        super().__init__(0, 0, content, mode='shrink', fakeWidth=False)
        self.outcome = outcome

    def wrap(self, availWidth, availHeight):
        _, needed = _listWrapOn(self._content, availWidth, self.canv, fakeWidth=False)
        self.outcome.clear()
        if needed * MIN_FIT_SCALE > availHeight:
            self.outcome['short_mm'] = round((needed * MIN_FIT_SCALE - availHeight) / mm, 1)
            return availWidth, needed  # too tall: the frame asks split()
        size = super().wrap(availWidth, availHeight)
        self.outcome['fit'] = round(1 / getattr(self, '_scale', 1.0), 3)
        return size

    def split(self, availWidth, availHeight):
        # The first part handed back has to fit where it is, or be a break.
        first, rest = self._content[0], list(self._content[1:])
        if first.wrapOn(self.canv, availWidth, availHeight)[1] <= availHeight:
            return [first] + rest
        parts = first.splitOn(self.canv, availWidth, availHeight)
        return list(parts) + rest if parts else [ActionFlowable('frameEnd'), first] + rest


class SectionRecorder:
    """Mixed into a doc template: notes the page and position each section's first content is drawn at.

    It watches the flowable at the front of the list as it goes in, rather than adding marker flowables to the
    story, so the layout is never changed by being recorded. A section that is split carries its key on to the
    parts put back on the list, so its last page is known too.
    """

    def init_section_recorder(self):
        self.section_marks = {}
        self._incoming_section = None
        self._incoming_y = None
        self._incoming_page = None

    def handle_flowable(self, flowables):
        if not hasattr(self, 'section_marks'):
            self.init_section_recorder()
        first = flowables[0] if flowables else None
        key = getattr(first, SECTION_KEY, None)
        lead = getattr(first, SECTION_LEAD, False)
        frame = getattr(self, 'frame', None)
        self._incoming_section = None if lead else key
        self._incoming_y = getattr(frame, '_y', None)
        self._incoming_page = self.page
        count = len(flowables)
        try:
            super().handle_flowable(flowables)
        finally:
            self._incoming_section = None
        if key is not None:
            # Whatever was put back at the front (the rest of a split, or the flowable itself, postponed)
            # still belongs to the section.
            for part in flowables[:max(len(flowables) - count + 1, 0)]:
                if part is not None and getattr(part, SECTION_KEY, None) is None:
                    mark_flowable(part, key, lead=lead)

    def afterFlowable(self, flowable):
        super().afterFlowable(flowable)
        key = getattr(self, '_incoming_section', None)
        if key is None or isinstance(flowable, (PageBreak, ActionFlowable)):
            return
        mark = self.section_marks.get(key)
        if mark is None:
            top_mm = None
            if self._incoming_y is not None and self._incoming_page == self.page:
                top_mm = round((self.pagesize[1] - self._incoming_y) / mm, 1)
            mark = self.section_marks[key] = {'page': self.page, 'top_mm': top_mm}
        mark['end_page'] = self.page

    def section_report(self, sections):
        """Where each section landed, in print order, and how many pages there are."""
        marks = getattr(self, 'section_marks', {})
        return {'pages': self.page,
                'sections': [{**section, **marks.get(section['key'], {'page': None, 'top_mm': None,
                                                                     'end_page': None})}
                             for section in sections]}
