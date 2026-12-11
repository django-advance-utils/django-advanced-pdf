"""Sections: named runs of a report's top-level elements that a layout can move and report on.

A template wraps what it prints in ``<section key="totals" label="Totals">...</section>``. Printed with no
layout, a section is exactly its children. A layout, keyed by section, can start a section on a new page,
take away the page break the template gives it, put space above it, or print it larger or smaller; and after
the build the report says the page each section starts and ends on, and how far down the page it starts.
"""
from reportlab.lib.units import mm
from reportlab.platypus import ActionFlowable, PageBreak, Spacer
from reportlab.platypus.flowables import Flowable

# Space above a section is limited so a hand-edited layout can't push a section off every page.
MAX_SPACE_ABOVE_MM = 100
# How much larger or smaller a section may print.
MIN_SCALE = 0.5
MAX_SCALE = 2.0

SECTION_KEY = '_section_key'
SECTION_LEAD = '_section_lead'


def is_true(value):
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on') if value is not None else False


def section_choice(choice):
    """A section's layout, checked: ``page_break`` True, False or None (the template's own), ``space_above`` in mm,
    0 to MAX_SPACE_ABOVE_MM, and ``scale``, MIN_SCALE to MAX_SCALE (1 is as the template draws it). Anything else
    is ignored, so a bad layout still prints."""
    choice = choice if isinstance(choice, dict) else {}
    page_break = choice.get('page_break')
    if not isinstance(page_break, bool):
        page_break = None
    space = choice.get('space_above')
    if isinstance(space, bool) or not isinstance(space, (int, float)) or space != space:  # bools and NaN out
        space = 0
    space = min(max(float(space), 0.0), MAX_SPACE_ABOVE_MM)
    scale = choice.get('scale')
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale != scale:
        scale = 1.0
    scale = min(max(float(scale), MIN_SCALE), MAX_SCALE)
    return {'page_break': page_break, 'space_above': space, 'scale': scale}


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


class ScaledFlowable(Flowable):
    """A flowable printed ``scale`` times its size: it is laid out in the space available divided by ``scale`` and
    drawn scaled up, so a section built for a width narrower by the same factor still fills the frame. Its text,
    lines and pictures all grow or shrink together, and it splits across pages as the flowable it holds does."""

    def __init__(self, flowable, scale):
        super().__init__()
        self.flowable = flowable
        self.scale = scale

    def __repr__(self):
        return f'ScaledFlowable({self.flowable!r}, {self.scale})'

    def wrap(self, availWidth, availHeight):
        canv = getattr(self, 'canv', None)
        width, height = self.flowable.wrapOn(canv, availWidth / self.scale, availHeight / self.scale)
        self.width, self.height = width * self.scale, height * self.scale
        return self.width, self.height

    def split(self, availWidth, availHeight):
        canv = getattr(self, 'canv', None)
        parts = self.flowable.splitOn(canv, availWidth / self.scale, availHeight / self.scale)
        return [ScaledFlowable(part, self.scale) for part in parts]

    def getSpaceBefore(self):
        return self.flowable.getSpaceBefore() * self.scale

    def getSpaceAfter(self):
        return self.flowable.getSpaceAfter() * self.scale

    def getKeepWithNext(self):
        return self.flowable.getKeepWithNext()

    def draw(self):
        self.canv.saveState()
        self.canv.scale(self.scale, self.scale)
        self.flowable.drawOn(self.canv, 0, 0)
        self.canv.restoreState()


def scaled(flowable, scale):
    """``flowable`` printed at ``scale``; a break, or anything else the doc template acts on rather than draws,
    is left as it is."""
    if scale == 1 or isinstance(flowable, (ActionFlowable, PageBreak)):
        return flowable
    return ScaledFlowable(flowable, scale)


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
